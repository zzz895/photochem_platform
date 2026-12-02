"""PostgreSQL adapter retaining the v4 retrieval decision logic. CPU models stay local."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parent
LIBRARY = Path(
    os.environ.get("RETRIEVAL_ROOT", str(ROOT.parent / "dsh_retrieval_pilot_v1"))
).resolve()
sys.path.insert(0, str(ROOT / "baseline"))
# baseline ROOT must be set before its import-time configuration read.
os.environ["RETRIEVAL_ROOT"] = str(LIBRARY)
import library as base


def settings():
    path = Path(os.environ.get("RAG_PG_CONFIG", str(ROOT / "connection.json")))
    data = json.loads(path.read_text())
    if data["port"] < 1 or data["port"] > 65535:
        raise ValueError("无效端口")
    return data


def connect(write=False):
    import psycopg

    config = settings()
    user, password = config["reader_user"], config["reader_password"]
    if write:
        path = Path(os.environ.get("RAG_PG_ADMIN_CONFIG", str(ROOT / "writer.json")))
        writer = json.loads(path.read_text())
        user, password = writer["writer_user"], writer["writer_password"]
    conn = psycopg.connect(
        host=config["host"],
        port=config["port"],
        dbname=config["dbname"],
        user=user,
        password=password,
        connect_timeout=8,
        options="-c search_path=rag_search,public -c statement_timeout=60000",
        application_name="dsh_rag_write" if write else "dsh_rag_read",
    )
    if not write:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    return conn


def as_old_row(row):
    return (
        tuple(
            json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
            for v in row
        )
        if row
        else row
    )


class Cursor:
    def __init__(self, cursor):
        self.cursor = cursor

    def fetchone(self):
        return as_old_row(self.cursor.fetchone())

    def __iter__(self):
        return (as_old_row(row) for row in self.cursor)


class ReadDB:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=()):
        if not sql.lstrip().upper().startswith("SELECT "):
            raise ValueError("检索适配器只允许 SELECT")
        return Cursor(self.conn.execute(sql.replace("?", "%s"), params))


class VectorCollection:
    def __init__(self, conn, paper):
        self.conn, self.paper = conn, paper

    def query(self, query_embeddings, n_results, include=None, where=None):
        vector = query_embeddings[0]
        if len(vector) != 384:
            raise ValueError("本版固定 E5-small 384 维；切换模型需重建索引")
        sql = "SELECT id, embedding <=> %s::vector AS distance FROM evidence WHERE paper=%s"
        params = [json.dumps(vector), self.paper]
        if where:
            sql += " AND payload->>'kind'=%s"
            params.append(where["kind"])
        sql += " ORDER BY distance,id LIMIT %s"
        params.append(n_results)
        rows = self.conn.execute(sql, params).fetchall()
        return {
            "ids": [[r[0] for r in rows]],
            "distances": [[float(r[1]) for r in rows]],
        }


class VectorClient:
    def __init__(self, conn):
        self.conn = conn

    def get_collection(self, name):
        return VectorCollection(self.conn, name)


def catalog(conn):
    return [
        dict(paper=p, metadata=m)
        for p, m in conn.execute("SELECT paper,metadata FROM documents ORDER BY paper")
    ]


def search(args):
    with connect() as conn:
        row = conn.execute(
            "SELECT embedding_spec FROM documents WHERE paper=%s", (args.paper,)
        ).fetchone()
        if not row:
            raise ValueError("该文献未在 PostgreSQL 入库")
        if row[0] != base.CFG["embedding"]:
            raise ValueError("当前 embedding 配置与入库配置不一致，请核对模型与前缀")
        base.client = lambda: VectorClient(conn)
        base.search(args, ReadDB(conn))


def migrate(paper, replace=False):
    # Only this explicit admin command reads Chroma. Search never falls back to it.
    import chromadb

    source = LIBRARY / "outputs/library.sqlite3"
    with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as db:
        db.execute("BEGIN")
        row = db.execute(
            "SELECT collection,fingerprint,metadata FROM documents WHERE paper=?",
            (paper,),
        ).fetchone()
        if not row:
            raise ValueError("旧库中没有该文献，未改动 PostgreSQL")
        collection, fingerprint, raw_metadata = row
        metadata = json.loads(raw_metadata)
        evidence = {
            eid: json.loads(raw)
            for eid, raw in db.execute(
                "SELECT id,payload FROM evidence WHERE paper=?", (paper,)
            )
        }
        if metadata.get("index_version") != base.INDEX_VERSION:
            raise ValueError("旧索引版本不是 v4，请先在旧包重建后迁移")
        doc = next(
            d
            for d in json.loads((LIBRARY / base.CFG["catalog_path"]).read_text())[
                "documents"
            ]
            if d["paper_id"] == paper
        )
        folder = LIBRARY / doc["path"]
        expected = hashlib.sha256(
            (
                (folder / "source.md").read_text()
                + (folder / "review_records.json").read_text()
                + base.dump(doc)
                + base.dump(base.CFG["embedding"])
                + base.INDEX_VERSION
            ).encode()
        ).hexdigest()
        if expected != fingerprint:
            raise ValueError(
                "旧索引与当前来源/embedding配置不一致；未复制，先核对或重建旧索引"
            )
        client = chromadb.PersistentClient(
            path=str(LIBRARY / base.CFG["database_path"])
        )
        data = client.get_collection(collection).get(include=["embeddings"])
        if set(data["ids"]) != set(evidence) or len(data["ids"]) != len(evidence):
            raise ValueError(
                "SQLite 与 Chroma 的证据 ID 不一致；请勿同时对旧库执行入库/删除"
            )
        vectors = data["embeddings"].tolist()
        if not vectors or any(len(v) != 384 for v in vectors):
            raise ValueError("向量缺失或不是384维")
    from psycopg.types.json import Jsonb

    with connect(write=True) as conn:
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))", ("rag_search:" + paper,)
        )
        old = conn.execute(
            "SELECT fingerprint FROM documents WHERE paper=%s", (paper,)
        ).fetchone()
        if old and not replace:
            raise ValueError("该文献已在 PostgreSQL 中；如需替换，明确添加 --replace")
        conn.execute("DELETE FROM documents WHERE paper=%s", (paper,))
        conn.execute(
            "INSERT INTO documents(paper,collection,fingerprint,metadata,embedding_spec) VALUES(%s,%s,%s,%s,%s)",
            (
                paper,
                paper,
                fingerprint,
                Jsonb(dict(metadata, storage_backend="postgresql_pgvector")),
                Jsonb(base.CFG["embedding"]),
            ),
        )
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO evidence(paper,id,payload,embedding) VALUES(%s,%s,%s,%s::vector)",
                [
                    (paper, eid, Jsonb(evidence[eid]), json.dumps(v))
                    for eid, v in zip(data["ids"], vectors)
                ],
            )
        count = conn.execute(
            "SELECT count(*) FROM evidence WHERE paper=%s", (paper,)
        ).fetchone()[0]
        if count != len(evidence):
            raise ValueError("写入数量不一致，事务回滚")
    report = dict(
        status="copied",
        backend="postgresql_pgvector",
        paper=paper,
        vectors=count,
        text_chunks=sum(e["kind"] == "text" for e in evidence.values()),
        reactions=len(
            {e["record_id"] for e in evidence.values() if e["kind"] == "reaction"}
        ),
        old_chroma_preserved=True,
        annotation_data_unchanged=True,
    )
    (ROOT / "result").mkdir(exist_ok=True)
    (ROOT / "result/last_migration.json").write_text(base.dump(report))
    print(base.dump(report))


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    sub.add_parser("list")
    a = sub.add_parser("migrate")
    a.add_argument("--paper", required=True)
    a.add_argument("--replace", action="store_true")
    a = sub.add_parser("remove")
    a.add_argument("--paper", required=True)
    a.add_argument("--confirm", action="store_true")
    a = sub.add_parser("search")
    a.add_argument("--paper", required=True)
    a.add_argument("--question", required=True)
    a.add_argument("--kind", choices=["text", "reaction"])
    a.add_argument("--top-k", type=int, default=5)
    a.add_argument("--candidates", type=int, default=30)
    a.add_argument("--no-rerank", action="store_true")
    a.add_argument("--output", default=str(ROOT / "result/last_search.json"))
    args = p.parse_args()
    if args.command == "migrate":
        migrate(args.paper, args.replace)
    elif args.command == "remove":
        if not args.confirm:
            raise ValueError("需 --confirm；只移除本版 rag_search 索引")
        with connect(write=True) as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                ("rag_search:" + args.paper,),
            )
            count = conn.execute(
                "DELETE FROM documents WHERE paper=%s", (args.paper,)
            ).rowcount
        print(
            base.dump(
                dict(
                    status="removed" if count else "not_indexed",
                    paper=args.paper,
                    annotation_data_unchanged=True,
                    old_chroma_preserved=True,
                )
            )
        )
    elif args.command == "search":
        if args.top_k < 1 or args.candidates < args.top_k:
            raise ValueError("无效 top-k/candidates")
        search(args)
    else:
        with connect() as conn:
            if args.command == "list":
                print(base.dump(catalog(conn)))
            else:
                version = conn.execute(
                    "SELECT extversion FROM pg_extension WHERE extname='vector'"
                ).fetchone()
                print(
                    base.dump(
                        dict(
                            status="connected",
                            backend="postgresql_pgvector",
                            vector_extension=version[0] if version else None,
                            read_only=conn.execute(
                                "SHOW transaction_read_only"
                            ).fetchone()[0],
                            papers=catalog(conn),
                        )
                    )
                )


if __name__ == "__main__":
    main()
