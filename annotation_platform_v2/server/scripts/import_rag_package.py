"""Validate a RAG bundle, optionally import into an isolated PostgreSQL schema."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rag_package import validate_package


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("package", type=Path)
    parser.add_argument(
        "--import-db", action="store_true", help="写入 rag_demo schema；默认只校验"
    )
    args = parser.parse_args()
    with zipfile.ZipFile(args.package) as bundle:
        if sum(i.file_size for i in bundle.infolist()) > 300 * 1024 * 1024:
            raise ValueError("解压后超过300MB，不接受")
        if len(bundle.namelist()) != len(set(bundle.namelist())):
            raise ValueError("ZIP存在重复文件名")
        manifest = json.loads(bundle.read("manifest.json"))
        if manifest.get("schema_version") != "rag-package-2":
            raise ValueError("请更新平台后重新导出 rag-package-2")
        chunks = [
            json.loads(line)
            for line in bundle.read("chunks.jsonl").decode("utf-8").splitlines()
            if line.strip()
        ]
        rows = json.loads(bundle.read("reactions.json"))
        markdown = bundle.read("source.md").decode("utf-8")
        result = validate_package(manifest, chunks, rows)
        for name, digest in manifest.get("file_sha256", {}).items():
            if hashlib.sha256(bundle.read(name)).hexdigest() != digest:
                raise ValueError(f"文件校验失败：{name}")
        content = dict(
            document_id=manifest["document_id"],
            title=manifest["title"],
            doi=manifest.get("doi"),
            markdown=markdown,
            chunks=chunks,
            reactions=rows,
            excluded_tasks=manifest["excluded_tasks"],
            file_sha256=manifest["file_sha256"],
        )
        digest = hashlib.sha256(
            json.dumps(content, ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()
        if digest != manifest["version"]:
            raise ValueError("内容版本校验失败")
    if args.import_db:
        import psycopg
        from psycopg.types.json import Jsonb

        dsn = os.environ.get("RAG_DATABASE_URL")
        if not dsn:
            raise ValueError("请设置 RAG_DATABASE_URL；使用 postgresql:// 格式")
        with psycopg.connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute("CREATE SCHEMA IF NOT EXISTS rag_demo")
                cur.execute(
                    "CREATE TABLE IF NOT EXISTS rag_demo.documents (document_id text PRIMARY KEY, version text NOT NULL, title text NOT NULL, doi text, markdown text NOT NULL, manifest jsonb NOT NULL)"
                )
                cur.execute(
                    "CREATE TABLE IF NOT EXISTS rag_demo.chunks (chunk_id text PRIMARY KEY, document_id text NOT NULL REFERENCES rag_demo.documents ON DELETE CASCADE, data jsonb NOT NULL)"
                )
                cur.execute(
                    "CREATE TABLE IF NOT EXISTS rag_demo.reactions (reaction_id text PRIMARY KEY, document_id text NOT NULL REFERENCES rag_demo.documents ON DELETE CASCADE, data jsonb NOT NULL)"
                )
                cur.execute(
                    "CREATE TABLE IF NOT EXISTS rag_demo.reaction_chunks (reaction_id text REFERENCES rag_demo.reactions ON DELETE CASCADE, chunk_id text REFERENCES rag_demo.chunks ON DELETE CASCADE, PRIMARY KEY(reaction_id,chunk_id))"
                )
                cur.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s))",
                    (manifest["document_id"],),
                )
                cur.execute(
                    "SELECT version FROM rag_demo.documents WHERE document_id=%s",
                    (manifest["document_id"],),
                )
                old = cur.fetchone()
                if old and old[0] == manifest["version"]:
                    result["database"] = "unchanged"
                else:
                    cur.execute(
                        "INSERT INTO rag_demo.documents VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(document_id) DO UPDATE SET version=excluded.version,title=excluded.title,doi=excluded.doi,markdown=excluded.markdown,manifest=excluded.manifest",
                        (
                            manifest["document_id"],
                            manifest["version"],
                            manifest["title"],
                            manifest.get("doi"),
                            markdown,
                            Jsonb(manifest),
                        ),
                    )
                    cur.execute(
                        "DELETE FROM rag_demo.reactions WHERE document_id=%s",
                        (manifest["document_id"],),
                    )
                    cur.execute(
                        "DELETE FROM rag_demo.chunks WHERE document_id=%s",
                        (manifest["document_id"],),
                    )
                    cur.executemany(
                        "INSERT INTO rag_demo.chunks VALUES (%s,%s,%s)",
                        [(c["chunk_id"], c["document_id"], Jsonb(c)) for c in chunks],
                    )
                    cur.executemany(
                        "INSERT INTO rag_demo.reactions VALUES (%s,%s,%s)",
                        [(r["reaction_id"], r["document_id"], Jsonb(r)) for r in rows],
                    )
                    cur.executemany(
                        "INSERT INTO rag_demo.reaction_chunks VALUES (%s,%s)",
                        [
                            (r["reaction_id"], cid)
                            for r in rows
                            for cid in r["chunk_ids"]
                        ],
                    )
                    result["database"] = "imported"
                cur.execute(
                    "SELECT count(*) FROM rag_demo.chunks WHERE document_id=%s",
                    (manifest["document_id"],),
                )
                result["database_chunks"] = cur.fetchone()[0]
                cur.execute(
                    "SELECT count(*) FROM rag_demo.reactions WHERE document_id=%s",
                    (manifest["document_id"],),
                )
                result["database_reactions"] = cur.fetchone()[0]
    result["rag_indexed"] = False
    report = args.package.with_suffix(".validation.json")
    report.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"校验报告：{report}")


if __name__ == "__main__":
    main()
