"""Platform-side queue; model inference runs only in the DSH worker."""

import json
import hashlib
from pathlib import Path
from sqlalchemy import text

DDL = """CREATE TABLE IF NOT EXISTS rag_demo.vector_jobs (
 document_id text PRIMARY KEY REFERENCES rag_demo.documents(document_id) ON DELETE CASCADE,
 paper text NOT NULL UNIQUE, version text NOT NULL,
 status text NOT NULL CHECK(status IN ('queued','running','ready','failed')),
 vector_count integer NOT NULL DEFAULT 0, error text,
 updated_at timestamptz NOT NULL DEFAULT now())"""


def initialize(db):
    db.session.execute(text(DDL))
    if not db.session.execute(
        text("SELECT to_regclass('rag_search.documents')")
    ).scalar():
        raise RuntimeError("请先配置已有 dsh_postgres_v1 数据库；未创建第二套检索库")
    db.session.execute(text("GRANT USAGE ON SCHEMA rag_demo TO dsh_rag_writer"))
    db.session.execute(
        text(
            "GRANT SELECT ON rag_demo.documents,rag_demo.chunks,rag_demo.reactions TO dsh_rag_writer"
        )
    )
    db.session.execute(
        text("GRANT SELECT,UPDATE ON rag_demo.vector_jobs TO dsh_rag_writer")
    )
    # The platform must invalidate/remove its vectors in the SAME publication transaction.
    # Check authority now, not during a user's publication.
    ok = db.session.execute(
        text(
            "SELECT has_table_privilege(current_user,'rag_search.documents','SELECT,DELETE')"
        )
    ).scalar()
    if not ok:
        raise RuntimeError(
            "平台数据库账号需对 rag_search.documents 具有 SELECT、DELETE 权限；请数据库管理员授予后重试"
        )


def job_lock(db, did):
    db.session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": "platform-vector:" + did},
    )


def enqueue(db, manifest):
    did = manifest["document_id"]
    job_lock(db, did)
    if not db.session.execute(
        text("SELECT to_regclass('rag_demo.vector_jobs')")
    ).scalar():
        raise RuntimeError(
            "请先运行 python scripts/setup_vector_bridge.py，未提交本次发布"
        )
    old = (
        db.session.execute(
            text("SELECT * FROM rag_demo.vector_jobs WHERE document_id=:d FOR UPDATE"),
            {"d": did},
        )
        .mappings()
        .first()
    )
    if (
        old
        and old["version"] == manifest["version"]
        and old["status"] in ("queued", "running", "ready")
    ):
        return
    aliases_path = Path(__file__).with_name("rag_paper_aliases.json")
    aliases = json.loads(aliases_path.read_text()) if aliases_path.exists() else {}
    doi = (manifest.get("doi") or "").strip().lower()
    paper = (
        old["paper"]
        if old
        else aliases.get(
            doi, "PLAT-" + hashlib.sha256((doi or did).encode()).hexdigest()[:12]
        )
    )
    db.session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": "rag_search:" + paper},
    )
    existing = db.session.execute(
        text("SELECT metadata FROM rag_search.documents WHERE paper=:p"), {"p": paper}
    ).scalar()
    if existing and existing.get("platform_document_id") != did:
        raise ValueError("检索编号已被其他来源占用，未覆盖：" + paper)
    # No stale vectors remain visible while the new approved version is being embedded.
    db.session.execute(
        text("DELETE FROM rag_search.documents WHERE paper=:p"), {"p": paper}
    )
    db.session.execute(
        text(
            """INSERT INTO rag_demo.vector_jobs(document_id,paper,version,status)
 VALUES(:d,:p,:v,'queued') ON CONFLICT(document_id) DO UPDATE SET
 version=excluded.version,status='queued',vector_count=0,error=NULL,updated_at=now()"""
        ),
        {"d": did, "p": paper, "v": manifest["version"]},
    )


def remove(db, did):
    job_lock(db, did)
    row = db.session.execute(
        text("SELECT paper FROM rag_demo.vector_jobs WHERE document_id=:d FOR UPDATE"),
        {"d": did},
    ).first()
    if row:
        db.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": "rag_search:" + row.paper},
        )
        db.session.execute(
            text(
                "DELETE FROM rag_search.documents WHERE paper=:p AND metadata->>'platform_document_id'=:d"
            ),
            {"p": row.paper, "d": did},
        )
    # Parent deletion cascades to queue; an in-flight worker cannot resurrect it.


def decorate(db, items):
    if not db.session.execute(
        text("SELECT to_regclass('rag_demo.vector_jobs')")
    ).scalar():
        return
    jobs = {
        r["document_id"]: dict(r)
        for r in db.session.execute(
            text("SELECT * FROM rag_demo.vector_jobs")
        ).mappings()
    }
    for item in items:
        j = jobs.get(item["document_id"])
        item.update(
            vector_status=j["status"] if j else "not_queued",
            rag_indexed=bool(
                j and j["status"] == "ready" and j["version"] == item["version"]
            ),
            paper=j["paper"] if j else None,
            vector_count=j["vector_count"] if j else 0,
            vector_error=j["error"] if j else None,
        )
