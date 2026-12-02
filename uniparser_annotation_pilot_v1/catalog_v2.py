"""V2-only catalog. Source annotations are retained; publication deletion is atomic."""

import hashlib, json, os
from urllib.parse import urlsplit

DBNAME = "photochem_annotation_v2"


def normalized_url(value):
    value = value.replace("postgresql+psycopg://", "postgresql://", 1)
    u = urlsplit(value)
    if u.scheme not in ("postgres", "postgresql") or u.path != "/" + DBNAME or u.query:
        raise ValueError(
            "仅允许新版数据库 photochem_annotation_v2，拒绝旧库或附加连接参数"
        )
    return value


def connect():
    import psycopg

    c = psycopg.connect(
        normalized_url(os.environ.get("CATALOG_DATABASE_URL", "")),
        connect_timeout=8,
        options="-c search_path=rag_search,public -c statement_timeout=15000",
    )
    if c.info.dbname != DBNAME:
        c.close()
        raise ValueError("数据库身份不符")
    return c


def state(c, did, version):
    job = c.execute(
        "SELECT paper,version,status,vector_count FROM rag_demo.vector_jobs WHERE document_id=%s",
        (did,),
    ).fetchone()
    if not job:
        return False, False, "待向量化"
    paper, v, status, count = job
    if v != version:
        return False, False, "待更新"
    if status != "ready":
        return (
            False,
            False,
            {"queued": "排队中", "running": "处理中", "failed": "失败"}.get(
                status, status
            ),
        )
    row = c.execute(
        "SELECT metadata FROM rag_search.documents WHERE paper=%s", (paper,)
    ).fetchone()
    if (
        not row
        or row[0].get("platform_document_id") != did
        or row[0].get("platform_version") != version
    ):
        return False, False, "索引版本不符"
    counts = c.execute(
        "SELECT count(*),count(embedding),count(*) FILTER (WHERE payload->>'kind'='text'),count(*) FILTER (WHERE payload->>'kind'='reaction') FROM rag_search.evidence WHERE paper=%s",
        (paper,),
    ).fetchone()
    if (
        not count
        or counts[0] != count
        or counts[1] != count
        or not counts[2]
        or not counts[3]
    ):
        return False, False, "索引不完整"
    hit = c.execute(
        "SELECT id FROM rag_search.evidence WHERE paper=%s ORDER BY embedding <=> (SELECT embedding FROM rag_search.evidence WHERE paper=%s LIMIT 1) LIMIT 1",
        (paper, paper),
    ).fetchone()
    return True, bool(hit), "已完成"


def platform_search_ready(did):
    with connect() as c:
        row = c.execute(
            "SELECT version FROM rag_demo.documents WHERE document_id=%s", (did,)
        ).fetchone()
        if not row:
            return False
        vector, search, _ = state(c, did, row[0])
        return vector and search


def catalog():
    with connect() as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        rows = c.execute(
            "SELECT d.document_id,d.version,d.title,d.doi,d.markdown,d.manifest,COALESCE(m.category,''),COALESCE(m.subcategory,''),(SELECT count(*) FROM rag_demo.reactions r WHERE r.document_id=d.document_id) FROM rag_demo.documents d LEFT JOIN rag_demo.catalog_v2_meta m USING(document_id) ORDER BY d.title"
        ).fetchall()
        items = []
        for did, v, title, doi, md, meta, category, sub, n in rows:
            vector, search, status = state(c, did, v)
            category = category or meta.get("category") or "待分类"
            items.append(
                dict(
                    document_id=did,
                    version=v,
                    doi=doi or "",
                    title=title or doi or did,
                    category=category,
                    subcategory=sub or meta.get("subcategory") or "",
                    reactions=n,
                    markdown=bool(md.strip()),
                    reaction_json=n > 0,
                    vectorized=vector,
                    searchable=search,
                    vector_status=status,
                    complete=bool(md.strip()) and n > 0 and vector and search,
                )
            )
        return dict(
            database=DBNAME,
            papers=len(items),
            reactions=sum(x["reactions"] for x in items),
            ready=sum(x["complete"] for x in items),
            documents=items,
        )


def selection(c, ids, lock=False):
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= 200
        or any(not isinstance(x, str) or len(x) > 100 for x in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("请选择1–200篇不重复的文献")
    result = []
    for did in sorted(ids):
        if lock:
            c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (did,))
            c.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                ("platform-vector:" + did,),
            )
        row = c.execute(
            "SELECT version,title,doi,markdown,manifest FROM rag_demo.documents WHERE document_id=%s"
            + (" FOR UPDATE" if lock else ""),
            (did,),
        ).fetchone()
        if not row:
            raise ValueError("文献已变化或已删除，请刷新列表")
        v, title, doi, md, manifest = row
        n = c.execute(
            "SELECT count(*) FROM rag_demo.reactions WHERE document_id=%s", (did,)
        ).fetchone()[0]
        papers = [
            r[0]
            for r in c.execute(
                "SELECT paper FROM rag_search.documents WHERE metadata->>'platform_document_id'=%s ORDER BY paper",
                (did,),
            )
        ]
        for paper in papers:
            if lock:
                c.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s))",
                    ("rag_search:" + paper,),
                )
        vectors = c.execute(
            "SELECT count(*) FROM rag_search.evidence e JOIN rag_search.documents d USING(paper) WHERE d.metadata->>'platform_document_id'=%s",
            (did,),
        ).fetchone()[0]
        result.append(
            dict(
                document_id=did,
                version=v,
                title=title,
                doi=doi,
                reactions=n,
                vectors=vectors,
            )
        )
    return result


def token(rows):
    # Ignore vector count: a worker may finish between preview and confirmation.
    return hashlib.sha256(
        json.dumps(
            [(x["document_id"], x["version"]) for x in rows], sort_keys=True
        ).encode()
    ).hexdigest()


def preview(ids):
    with connect() as c:
        rows = selection(c, ids)
        return dict(documents=rows, confirmation=token(rows))


def delete(ids, confirmation):
    with connect() as c:
        rows = selection(c, ids, True)
        if token(rows) != confirmation:
            raise ValueError("文献版本已变化，请重新预览")
        for row in rows:
            did = row["document_id"]
            # Tombstone and deletion share the worker's lock. Late commits cannot restore vectors.
            c.execute(
                "INSERT INTO rag_demo.catalog_v2_deleted(document_id,title,doi,version) VALUES(%s,%s,%s,%s) ON CONFLICT(document_id) DO UPDATE SET deleted_at=now(),version=excluded.version",
                (did, row["title"], row["doi"], row["version"]),
            )
            c.execute(
                "DELETE FROM rag_search.documents WHERE metadata->>'platform_document_id'=%s",
                (did,),
            )
            c.execute("DELETE FROM rag_demo.documents WHERE document_id=%s", (did,))
        return dict(deleted=rows, annotation_preserved=True)


def classify(did, category, subcategory):
    if (
        not isinstance(category, str)
        or not category.strip()
        or len(category) > 80
        or not isinstance(subcategory, str)
        or len(subcategory) > 120
    ):
        raise ValueError("分类内容无效")
    with connect() as c:
        if not c.execute(
            "SELECT 1 FROM rag_demo.documents WHERE document_id=%s FOR UPDATE", (did,)
        ).fetchone():
            raise ValueError("文献不存在")
        c.execute(
            "INSERT INTO rag_demo.catalog_v2_meta VALUES(%s,%s,%s) ON CONFLICT(document_id) DO UPDATE SET category=excluded.category,subcategory=excluded.subcategory",
            (did, category.strip(), subcategory.strip()),
        )
