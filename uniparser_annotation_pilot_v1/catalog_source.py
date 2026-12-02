"""Stable catalog identity/content fingerprint, shared by writer and UI."""

import hashlib, json

VERSION = "catalog-e5-v1"


def paper_id(doi):
    return "CAT_" + hashlib.sha256(doi.lower().encode()).hexdigest()[:16]


def digest(md, rows):
    # Classification/display metadata does not change the indexed chemistry.
    rows = [
        {
            k: v
            for k, v in r.items()
            if k not in ("category", "subcategory", "title", "import_bundle")
        }
        for r in rows
    ]
    rows.sort(key=lambda r: str(r.get("reaction_id") or r.get("id")))
    return hashlib.sha256(
        json.dumps(
            [VERSION, md, rows],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def index_state(c, doi, md, rows):
    if not md.strip():
        return False, "缺正文 Markdown", False
    if not rows:
        return False, "缺反应 JSON", False
    paper = paper_id(doi)
    row = c.execute(
        "SELECT metadata FROM rag_search.documents WHERE paper=%s", (paper,)
    ).fetchone()
    if not row:
        return False, "待向量化", False
    meta = row[0]
    if meta.get("catalog_doi") != doi or meta.get("catalog_fingerprint") != digest(
        md, rows
    ):
        return False, "待更新", False
    counts = c.execute(
        "SELECT count(*),count(embedding),count(*) FILTER (WHERE payload->>'kind'='text'),count(DISTINCT payload->>'record_id') FILTER (WHERE payload->>'kind'='reaction') FROM rag_search.evidence WHERE paper=%s",
        (paper,),
    ).fetchone()
    n = meta.get("vector_count", 0)
    if (
        not n
        or counts[0] != n
        or counts[1] != n
        or not counts[2]
        or counts[3] != len(rows)
    ):
        return False, "索引不完整", False
    hit = c.execute(
        "SELECT id FROM rag_search.evidence WHERE paper=%s ORDER BY embedding <=> (SELECT embedding FROM rag_search.evidence WHERE paper=%s LIMIT 1) LIMIT 1",
        (paper, paper),
    ).fetchone()
    return True, "已完成", bool(hit)
