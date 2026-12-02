"""Run on bcb3. Verify migration, privileges, and representative retrieval routes."""

from datetime import datetime
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import zipfile
import pg_library as pg

ROOT = Path(__file__).resolve().parent


def main():
    folder = (
        ROOT / "result" / ("pg_checks_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    )
    folder.mkdir(parents=True)
    summary = {"checks": [], "errors": [], "backend": "postgresql_pgvector"}
    try:
        with pg.connect() as conn:
            rows = conn.execute(
                "SELECT id,payload,embedding::text FROM evidence WHERE paper=%s ORDER BY id",
                ("VIS09",),
            ).fetchall()
            with sqlite3.connect(
                (pg.LIBRARY / "outputs/library.sqlite3").as_uri() + "?mode=ro", uri=True
            ) as old:
                source = {
                    eid: json.loads(raw)
                    for eid, raw in old.execute(
                        "SELECT id,payload FROM evidence WHERE paper=?", ("VIS09",)
                    )
                }
                collection = old.execute(
                    "SELECT collection FROM documents WHERE paper=?", ("VIS09",)
                ).fetchone()[0]
            import chromadb

            data = (
                chromadb.PersistentClient(
                    path=str(pg.LIBRARY / pg.base.CFG["database_path"])
                )
                .get_collection(collection)
                .get(include=["embeddings"])
            )
            vectors = dict(zip(data["ids"], data["embeddings"].tolist()))
            contents = bool(rows) and {r[0]: r[1] for r in rows} == source
            same_vectors = set(vectors) == {r[0] for r in rows} and all(
                len(json.loads(v)) == len(vectors[eid])
                and all(abs(a - b) < 1e-6 for a, b in zip(json.loads(v), vectors[eid]))
                for eid, _, v in rows
            )
            summary["checks"] += [
                dict(name="all_evidence_preserved", passed=contents, count=len(rows)),
                dict(name="all_embeddings_preserved", passed=same_vectors),
                dict(
                    name="reader_has_no_table_write_privilege",
                    passed=not conn.execute(
                        "SELECT has_table_privilege(current_user,'rag_search.documents','INSERT,UPDATE,DELETE') OR has_table_privilege(current_user,'rag_search.evidence','INSERT,UPDATE,DELETE')"
                    ).fetchone()[0],
                ),
            ]
        cases = [
            (
                "entry1",
                "Table 1 entry 1 的催化剂、溶剂、时间和产率是什么？",
                "reaction",
                "VIS09-T1-01",
            ),
            ("absent", "Table 99 entry 999 的产率是什么？", "reaction", "absent"),
            ("no_ni", "没有镍催化剂时，反应产率怎么样？", "reaction", "VIS09-T1-06"),
            ("compare", "比较有无镍催化剂时的产率", "reaction", "pair"),
            (
                "hat",
                "quinuclidine 在氢原子转移和酰基自由基形成中起什么作用？",
                "text",
                None,
            ),
        ]
        for name, q, kind, expected in cases:
            print("测试：" + name, flush=True)
            output = folder / (name + ".json")
            with (folder / (name + ".log")).open("w") as log:
                p = subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "pg_library.py"),
                        "search",
                        "--paper",
                        "VIS09",
                        "--question",
                        q,
                        "--kind",
                        kind,
                        "--output",
                        str(output),
                    ],
                    stdout=log,
                    stderr=log,
                    timeout=650,
                )
            passed = False
            if p.returncode == 0 and output.exists():
                result = json.loads(output.read_text())
                hits = result["hits"]
                if expected == "absent":
                    passed = not hits and result["status"] == "identifier_not_found"
                elif expected == "pair":
                    passed = any(
                        set(x["record_ids"]) == {"VIS09-T1-03", "VIS09-T1-06"}
                        for x in result.get("pairs", [])
                    )
                elif expected:
                    passed = len(hits) == 1 and hits[0].get("record_id") == expected
                else:
                    passed = bool(hits) and result["route"] == "hybrid"
            summary["checks"].append(
                dict(name=name, passed=passed, manual_review_required=name == "hat")
            )
    except Exception as exc:
        summary["errors"].append(type(exc).__name__ + ": " + str(exc))
    summary["passed"] = not summary["errors"] and all(
        c["passed"] for c in summary["checks"]
    )
    summary["note"] = "HAT命中内容仍需人工复核；通过不等于化学事实或LLM回答均正确。"
    (folder / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2)
    )
    target = folder.with_suffix(".zip")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for p in folder.iterdir():
            if p.is_file():
                z.write(p, p.name)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("下载：" + str(target))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
