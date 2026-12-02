"""Run in dsh_postgres_v1 using the existing retrieval venv and E5 CPU model."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
import zipfile
import math
import pg_library as pg
from platform_normalize import normalize
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parent


def lock(conn, did):
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s))", ("platform-vector:" + did,)
    )


def claim(paper):
    with pg.connect(write=True) as conn:
        row = conn.execute(
            "SELECT document_id FROM rag_demo.vector_jobs WHERE status='queued' AND (%s::text IS NULL OR paper=%s) ORDER BY updated_at LIMIT 1",
            (paper, paper),
        ).fetchone()
        if not row:
            return None
        did = row[0]
        lock(conn, did)
        job = conn.execute(
            "SELECT paper,version FROM rag_demo.vector_jobs WHERE document_id=%s AND status='queued' FOR UPDATE",
            (did,),
        ).fetchone()
        if not job:
            return None
        doc = conn.execute(
            "SELECT title,doi,manifest,version FROM rag_demo.documents WHERE document_id=%s",
            (did,),
        ).fetchone()
        if not doc or doc[3] != job[1]:
            raise ValueError("队列与已发布版本不一致")
        # Publishers hold vector job lock before committing their changed snapshot.
        chunks = [
            r[0]
            for r in conn.execute(
                "SELECT data FROM rag_demo.chunks WHERE document_id=%s ORDER BY chunk_id",
                (did,),
            )
        ]
        rows = [
            r[0]
            for r in conn.execute(
                "SELECT data FROM rag_demo.reactions WHERE document_id=%s ORDER BY reaction_id",
                (did,),
            )
        ]
        conn.execute(
            "UPDATE rag_demo.vector_jobs SET status='running',error=NULL,updated_at=now() WHERE document_id=%s",
            (did,),
        )
        return dict(
            did=did,
            paper=job[0],
            version=job[1],
            title=doc[0],
            doi=doc[1],
            manifest=doc[2],
            chunks=chunks,
            rows=rows,
        )


def build(job, model):
    evidence = []
    paper = job["paper"]
    did = job["did"]
    chunks = job["chunks"]
    rows = job["rows"]
    ids = {c["chunk_id"] for c in chunks}
    if len(ids) != len(chunks) or not rows:
        raise ValueError("无反应或重复片段 ID")
    labels = [r.get("entry") or str(r["reaction_id"]) for r in rows]
    if len(set(labels)) != len(labels):
        raise ValueError("反应编号重复，请在标注平台修正后重新发布")
    for c in chunks:
        if c.get("document_id") != did:
            raise ValueError("片段跨文献")
        for i, (lo, hi, part) in enumerate(pg.base.split_tokens(c["text"], model)):
            evidence.append(
                dict(
                    id=f"{paper}:md:{c['chunk_id']}:{i}",
                    kind="text",
                    text=part,
                    source={
                        "file": "source.md#"
                        + str(c.get("origin", ""))
                        + ":"
                        + str(c.get("anchor", "")),
                        "anchor": c.get("anchor"),
                        "chunk_id": c["chunk_id"],
                        "char_start": c.get("char_start", 0) + lo,
                        "char_end": c.get("char_start", 0) + hi,
                        "char_start_in_chunk": lo,
                        "char_end_in_chunk": hi,
                        "pdf_page_1based": None,
                    },
                )
            )
    for row in rows:
        if (
            row.get("document_id") != did
            or not row.get("chunk_ids")
            or not set(row["chunk_ids"]) <= ids
        ):
            raise ValueError("反应来源缺失或跨文献")
        record = normalize(row, paper)
        # Full reviewed record is preserved; split only the searchable text, not the record.
        body = (
            pg.base.reaction_text(record)
            + "\n"
            + json.dumps(
                {
                    "components": record["components"],
                    "notes": record["notes"],
                    "er": record["er"],
                    "raw": record["annotation_fields"],
                },
                ensure_ascii=False,
            )
        )
        for i, (_, _, part) in enumerate(pg.base.split_tokens(body, model)):
            evidence.append(
                dict(
                    id=f"{paper}:reaction:{row['reaction_id']}:{i}",
                    kind="reaction",
                    text=part,
                    record_id=record["record_id"],
                    source=record["source"],
                    record=record,
                )
            )
    if not evidence:
        raise ValueError("无可索引证据")
    vectors = []
    for start in range(0, len(evidence), 16):
        batch = evidence[start : start + 16]
        encoded = model.encode(
            [pg.base.CFG["embedding"]["passage_prefix"] + e["text"] for e in batch],
            normalize_embeddings=True,
            batch_size=4,
            show_progress_bar=False,
        ).tolist()
        if any(len(v) != 384 or not all(math.isfinite(x) for x in v) for v in encoded):
            raise ValueError("无效向量")
        vectors.extend(encoded)
        print(f"{paper}: 向量化 {len(vectors)}/{len(evidence)}", flush=True)
    if len(vectors) != len(evidence):
        raise ValueError("向量数量不一致")
    return evidence, vectors


def commit(job, evidence, vectors):
    paper = job["paper"]
    did = job["did"]
    with pg.connect(write=True) as conn:
        lock(conn, did)
        row = conn.execute(
            "SELECT version,status FROM rag_demo.vector_jobs WHERE document_id=%s FOR UPDATE",
            (did,),
        ).fetchone()
        if not row or row != (job["version"], "running"):
            return {
                "status": "discarded",
                "reason": "文献已删除或发布了新版本；未写入旧向量",
                "paper": paper,
            }
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))", ("rag_search:" + paper,)
        )
        old = conn.execute(
            "SELECT metadata FROM rag_search.documents WHERE paper=%s", (paper,)
        ).fetchone()
        if old and old[0].get("platform_document_id") != did:
            raise ValueError("编号与其他来源冲突，未覆盖")
        metadata = dict(
            paper_id=paper,
            title=job["title"],
            doi=job["doi"],
            source_type="annotation_platform",
            platform_document_id=did,
            platform_version=job["version"],
            review_status="approved",
            index_version=pg.base.INDEX_VERSION,
            rag_indexed=True,
            vector_count=len(evidence),
            reaction_count=len(job["rows"]),
            storage_backend="postgresql_pgvector",
            structure_policy="审核通过不代表所有结构完整；空 SMILES 未补写",
            classification_status="not_assigned",
        )
        fingerprint = hashlib.sha256(
            (
                job["version"]
                + pg.base.dump(pg.base.CFG["embedding"])
                + pg.base.INDEX_VERSION
                + "platform-v33"
            ).encode()
        ).hexdigest()
        conn.execute("DELETE FROM rag_search.documents WHERE paper=%s", (paper,))
        conn.execute(
            "INSERT INTO rag_search.documents VALUES(%s,%s,%s,%s,%s)",
            (
                paper,
                paper,
                fingerprint,
                Jsonb(metadata),
                Jsonb(pg.base.CFG["embedding"]),
            ),
        )
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO rag_search.evidence(paper,id,payload,embedding) VALUES(%s,%s,%s,%s::vector)",
                [
                    (paper, e["id"], Jsonb(e), json.dumps(v))
                    for e, v in zip(evidence, vectors)
                ],
            )
        conn.execute(
            "UPDATE rag_demo.vector_jobs SET status='ready',vector_count=%s,error=NULL,updated_at=now() WHERE document_id=%s",
            (len(evidence), did),
        )
    return dict(
        status="ready",
        paper=paper,
        version=job["version"],
        vectors=len(evidence),
        reactions=len(job["rows"]),
    )


def save_report(report):
    folder = ROOT / "result"
    folder.mkdir(exist_ok=True)
    name = "platform_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    data = json.dumps(report, ensure_ascii=False, indent=2)
    (folder / (name + ".json")).write_text(data)
    with zipfile.ZipFile(folder / (name + ".zip"), "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("report.json", data)
    print(data, flush=True)
    print("结果 ZIP：", folder / (name + ".zip"), flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--paper")
    p.add_argument("--watch", action="store_true")
    p.add_argument("--status", action="store_true")
    p.add_argument("--interval", type=int, default=15)
    a = p.parse_args()
    if a.interval < 5:
        raise SystemExit("轮询间隔至少5秒")
    if a.status:
        with pg.connect(write=True) as conn:
            rows = conn.execute(
                "SELECT paper,status,version,vector_count,error FROM rag_demo.vector_jobs ORDER BY paper"
            ).fetchall()
        save_report(
            {
                "jobs": [
                    dict(zip(("paper", "status", "version", "vectors", "error"), r))
                    for r in rows
                ]
            }
        )
        return
    with pg.connect(write=True) as guard:
        guard.autocommit = True
        if not guard.execute("SELECT pg_try_advisory_lock(33002901)").fetchone()[0]:
            raise SystemExit("已有向量 worker 运行，请勿重复启动")
        # Session lock proves the previous worker is gone; recover interrupted jobs.
        guard.execute(
            "UPDATE rag_demo.vector_jobs SET status='queued',updated_at=now() WHERE status='running'"
        )
        model = None
        while True:
            job = claim(a.paper)
            if job:
                try:
                    if model is None:
                        model = pg.base.encoder()
                    evidence, vectors = build(job, model)
                    save_report(commit(job, evidence, vectors))
                except Exception as exc:
                    # No DSN/passwords in exported errors; details stay in the server terminal.
                    message = (
                        type(exc).__name__
                        + ": "
                        + (
                            str(exc)
                            if isinstance(exc, ValueError)
                            else "向量化失败；检查模型路径、权限和数据库连接。SQLSTATE="
                            + str(getattr(exc, "sqlstate", None))
                        )
                        + "；修复后点击更新入库重试。"
                    )
                    with pg.connect(write=True) as conn:
                        lock(conn, job["did"])
                        conn.execute(
                            "UPDATE rag_demo.vector_jobs SET status='failed',error=%s,updated_at=now() WHERE document_id=%s AND version=%s AND status='running'",
                            (message, job["did"], job["version"]),
                        )
                    save_report(
                        {"status": "failed", "paper": job["paper"], "error": message}
                    )
                    if not a.watch:
                        raise SystemExit(1)
            elif not a.watch:
                print("没有待处理任务；请先在平台点击入库或更新入库。")
                break
            if a.watch:
                time.sleep(a.interval)
            elif job:
                break


if __name__ == "__main__":
    main()
