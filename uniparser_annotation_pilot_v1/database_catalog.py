"""Catalogue status is derived from stored sources and the current search index."""

import os, json, argparse, re
from pathlib import Path
from catalog_source import index_state, paper_id


def display_title(value, doi):
    if not isinstance(value, str):
        return ""
    title = " ".join(value.split()).strip()
    normalized = re.sub(
        r"^https?://(?:dx\.)?doi\.org/|^doi\s*:\s*", "", title, flags=re.I
    ).lower()
    if (
        not title
        or normalized == doi.lower()
        or re.fullmatch(r"10\.\d{4,9}/\S+", normalized)
    ):
        return ""
    # Legacy imports used internal codes plus DOI instead of article titles.
    remainder = re.sub(re.escape(doi), "", title, flags=re.I).strip(" ·|—–-:：")
    if re.fullmatch(r"[A-Z][A-Z0-9_-]*\d[A-Z0-9_-]*", remainder):
        return ""
    return title


def markdown_title(markdown, doi):
    # Only use a substantial H1 near the beginning, never captions or body headings.
    for line in (markdown or "").splitlines()[:60]:
        if line.startswith("# "):
            candidate = display_title(line[2:], doi)
            if (
                len(candidate) >= 35
                and len(candidate.split()) >= 5
                and not re.match(
                    r"(?i)^(supporting|supplementary|table|scheme|figure|references|abstract)\b",
                    candidate,
                )
            ):
                return candidate
    return ""


def connect():
    import psycopg

    return psycopg.connect(
        os.environ["CATALOG_DATABASE_URL"],
        connect_timeout=8,
        options="-c statement_timeout=15000",
    )


def ready_index(c, did, version, job):
    if not job:
        return False, "待向量化", None
    if job["status"] != "ready":
        return (
            False,
            {"queued": "排队中", "running": "处理中", "failed": "失败"}.get(
                job["status"], "未就绪"
            ),
            None,
        )
    if job["version"] != version:
        return False, "待更新", None
    row = c.execute(
        "SELECT metadata FROM rag_search.documents WHERE paper=%s", (job["paper"],)
    ).fetchone()
    if not row:
        return False, "索引缺失", None
    meta = row[0]
    if (
        meta.get("platform_document_id") != did
        or meta.get("platform_version") != version
    ):
        return False, "待更新", None
    counts = c.execute(
        "SELECT count(*),count(*) FILTER (WHERE embedding IS NOT NULL),count(*) FILTER (WHERE payload->>'kind'='text'),count(*) FILTER (WHERE payload->>'kind'='reaction') FROM rag_search.evidence WHERE paper=%s",
        (job["paper"],),
    ).fetchone()
    expected = job.get("vector_count") or 0
    if (
        not expected
        or counts[0] != expected
        or counts[1] != expected
        or not counts[2]
        or not counts[3]
    ):
        return False, "索引不完整", None
    # Exercise pgvector's actual distance operator without loading an embedding model.
    hit = c.execute(
        "SELECT id FROM rag_search.evidence WHERE paper=%s ORDER BY embedding <=> (SELECT embedding FROM rag_search.evidence WHERE paper=%s LIMIT 1) LIMIT 1",
        (job["paper"], job["paper"]),
    ).fetchone()
    return True, "已完成", bool(hit)


def catalog():
    with connect() as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")

        def exists(name):
            return (
                c.execute("SELECT to_regclass(%s)", (name,)).fetchone()[0] is not None
            )

        docs = [r[0] for r in c.execute("SELECT to_jsonb(d) FROM rag_demo.documents d")]
        reactions = [
            r[0] for r in c.execute("SELECT to_jsonb(r) FROM rag_demo.reactions r")
        ]
        jobs = (
            {
                r[0]["document_id"]: r[0]
                for r in c.execute("SELECT to_jsonb(j) FROM rag_demo.vector_jobs j")
            }
            if exists("rag_demo.vector_jobs")
            else {}
        )
        search_exists = exists("rag_search.documents") and exists("rag_search.evidence")
        items = {}
        byid = {}

        def add(doi, title, category="", subcategory=""):
            key = doi.strip().lower().removeprefix("https://doi.org/")
            if key not in items:
                items[key] = dict(
                    doi=key,
                    title=display_title(title, key) or "标题待补充",
                    category=category or "待分类",
                    subcategory=subcategory or "",
                    ids=set(),
                    markdown=False,
                    checks=[],
                    vector_states=[],
                )
            item = items[key]
            candidate = display_title(title, key)
            if candidate and item["title"] == "标题待补充":
                item["title"] = candidate
            if category and category != "待分类":
                item["category"] = category
            if subcategory:
                item["subcategory"] = subcategory
            return item

        for d in docs:
            meta = d.get("metadata") or d.get("manifest") or {}
            did = str(d["document_id"])
            item = add(
                d.get("doi") or "document:" + did,
                d.get("title"),
                meta.get("category"),
                meta.get("subcategory"),
            )
            byid[did] = item
            item["markdown"] |= bool((d.get("markdown") or "").strip())
            ready, state, searchable = (
                ready_index(c, did, d["version"], jobs.get(did))
                if search_exists
                else (False, "索引未建立", False)
            )
            item["checks"].append((ready, bool(searchable)))
            item["vector_states"].append(state)
        for r in reactions:
            item = byid.get(str(r.get("document_id", "")))
            if item is not None:
                item["ids"].add(str(r.get("reaction_id") or r["id"]))
        # Historical imports are not silently treated as indexed by a same-DOI platform record.
        historical = set()
        hist_rows = {}
        hist_docs = {}
        if exists("rag_demo.catalog_reactions"):
            for doi, rid, payload in c.execute(
                "SELECT doi,reaction_id,payload FROM rag_demo.catalog_reactions"
            ):
                item = add(
                    doi,
                    payload.get("title"),
                    payload.get("category"),
                    payload.get("subcategory"),
                )
                item["ids"].add(rid)
                historical.add(item["doi"])
                hist_rows.setdefault(item["doi"], []).append(payload)
        if exists("rag_demo.catalog_documents"):
            for doi, payload, md in c.execute(
                "SELECT doi,payload,markdown FROM rag_demo.catalog_documents"
            ):
                item = add(
                    doi,
                    payload.get("title"),
                    payload.get("category"),
                    payload.get("subcategory"),
                )
                item["markdown"] |= bool(md.strip())
                historical.add(item["doi"])
                hist_docs[item["doi"]] = md
                title = display_title(
                    payload.get("title"), item["doi"]
                ) or markdown_title(md, item["doi"])
                if title:
                    item["title"] = title
                # Document-level metadata is authoritative, including an explicit reset.
                item["category"] = payload.get("category") or "待分类"
                item["subcategory"] = payload.get("subcategory") or ""
        result = []
        for item in items.values():
            if item["doi"] in historical:
                ready, state, searchable = (
                    index_state(
                        c,
                        item["doi"],
                        hist_docs.get(item["doi"], ""),
                        hist_rows.get(item["doi"], []),
                    )
                    if search_exists
                    else (False, "索引未建立", False)
                )
                item["checks"].append((ready, searchable))
                item["vector_states"].append(state)
                item["search_paper_id"] = paper_id(item["doi"])
            checks = item.pop("checks")
            states = item.pop("vector_states")
            item["reactions"] = len(item.pop("ids"))
            item["reaction_json"] = item["reactions"] > 0
            item["vectorized"] = bool(checks) and all(x[0] for x in checks)
            item["searchable"] = bool(checks) and all(x[1] for x in checks)
            item["vector_status"] = "、".join(dict.fromkeys(states)) or "待向量化"
            item["complete"] = all(
                item[k]
                for k in ("markdown", "reaction_json", "vectorized", "searchable")
            )
            result.append(item)
        return dict(
            papers=len(result),
            reactions=sum(x["reactions"] for x in result),
            ready=sum(x["complete"] for x in result),
            documents=sorted(result, key=lambda x: x["title"]),
        )


def platform_search_ready(document_id):
    with connect() as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        d = c.execute(
            "SELECT version FROM rag_demo.documents WHERE document_id=%s",
            (document_id,),
        ).fetchone()
        j = c.execute(
            "SELECT to_jsonb(j) FROM rag_demo.vector_jobs j WHERE document_id=%s",
            (document_id,),
        ).fetchone()
        if not d or not j:
            return False
        ready, _, searchable = ready_index(c, document_id, d[0], j[0])
        return ready and searchable


def main():
    p = argparse.ArgumentParser(description="导入经整理的反应 JSON 数组；默认仅检查。")
    p.add_argument("file")
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    rows = json.loads(Path(a.file).read_text())
    assert isinstance(rows, list), "输入必须为 JSON 数组"
    seen = set()
    for row in rows:
        for key in ("doi", "reaction_id", "title"):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise ValueError("缺少 " + key)
        row["doi"] = row["doi"].strip().lower().removeprefix("https://doi.org/")
        key = (row["doi"], row["reaction_id"])
        if key in seen:
            raise ValueError("输入存在重复 DOI/反应编号：" + str(key))
        seen.add(key)
    if a.apply:
        from psycopg.types.json import Jsonb

        with connect() as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS rag_demo.catalog_reactions (doi text NOT NULL,reaction_id text NOT NULL,payload jsonb NOT NULL,PRIMARY KEY(doi,reaction_id))"
            )
            for row in rows:
                c.execute(
                    "INSERT INTO rag_demo.catalog_reactions VALUES (%s,%s,%s) ON CONFLICT(doi,reaction_id) DO UPDATE SET payload=excluded.payload",
                    (row["doi"], row["reaction_id"], Jsonb(row)),
                )
    print(
        json.dumps(
            dict(records=len(rows), papers=len({x[0] for x in seen}), written=a.apply),
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
