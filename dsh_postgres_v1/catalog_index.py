"""Index catalog sources into the same pgvector retrieval store; no LLM/network."""

import argparse, copy, hashlib, json, math, traceback, zipfile
from datetime import datetime
from pathlib import Path
import pg_library as pg
from catalog_source import digest, paper_id, index_state, VERSION
from psycopg.types.json import Jsonb


def snapshot(c, doi):
    d = c.execute(
        "SELECT payload,markdown FROM rag_demo.catalog_documents WHERE doi=%s", (doi,)
    ).fetchone()
    rows = [
        r[0]
        for r in c.execute(
            "SELECT payload FROM rag_demo.catalog_reactions WHERE doi=%s ORDER BY reaction_id",
            (doi,),
        )
    ]
    return (d[0], d[1], rows) if d else None


def normalize(row):
    r = copy.deepcopy(row)
    c = r.get("conditions") or {}
    if "nickel_catalyst" not in c and c.get("nickel_precursor"):
        c["nickel_catalyst"] = c["nickel_precursor"]
    r.update(
        record_id=str(row["reaction_id"]),
        paper_doi=row["doi"],
        conditions=c,
        source=row.get("source") or {},
        review_status=row.get(
            "import_review_status", "preserved_original_not_human_approved"
        ),
    )
    r["yield_data"] = {
        "value": row.get("yield_value"),
        "unit": "%",
        "type": row.get("yield_type"),
    }
    r["ee_percent"] = row.get("ee_percent", row.get("ee_value"))
    # Preserve uncertainty; no reconstruction of missing molecules.
    reactants = row.get("reactants")
    if (
        isinstance(reactants, dict)
        and reactants
        and all(isinstance(v, str) and v.strip() for v in reactants.values())
    ):
        r["curated_reactant_smiles"] = list(reactants.values())
    elif not r.get("curated_reactant_smiles"):
        r["curated_reactant_smiles"] = []
    if not r.get("curated_product_smiles"):
        product = row.get("product_smiles")
        r["curated_product_smiles"] = (
            [product] if isinstance(product, str) and product.strip() else []
        )
    return r


def build(doi, md, rows, model):
    paper = paper_id(doi)
    evidence = []
    for i, (lo, hi, text) in enumerate(pg.base.split_tokens(md, model)):
        evidence.append(
            dict(
                id=f"{paper}:md:{i}",
                kind="text",
                text=text,
                source=dict(
                    document="main",
                    file="catalog_main.md",
                    char_start=lo,
                    char_end=hi,
                    pdf_page_1based=None,
                    doi=doi,
                ),
            )
        )
    ids = set()
    for raw in rows:
        r = normalize(raw)
        rid = r["record_id"]
        if rid in ids:
            raise ValueError("反应编号重复: " + rid)
        if raw.get("doi") != doi:
            raise ValueError("反应 DOI 不匹配")
        ids.add(rid)
        body = (
            f"文献 DOI {doi}; 记录 {rid}; 来源 "
            + json.dumps(r["source"], ensure_ascii=False)
            + "\n"
            + pg.base.reaction_text(r)
        )
        for i, (_, _, text) in enumerate(pg.base.split_tokens(body, model)):
            evidence.append(
                dict(
                    id=f"{paper}:rxn:{rid}:{i}",
                    kind="reaction",
                    text=text,
                    record_id=rid,
                    source=r["source"],
                    record=r,
                )
            )
    if (
        not any(e["kind"] == "text" for e in evidence)
        or {e["record_id"] for e in evidence if e["kind"] == "reaction"} != ids
    ):
        raise ValueError("正文或反应内容为空，未写入索引")
    vectors = []
    for start in range(0, len(evidence), 16):
        batch = evidence[start : start + 16]
        v = model.encode(
            [pg.base.CFG["embedding"]["passage_prefix"] + e["text"] for e in batch],
            normalize_embeddings=True,
            batch_size=4,
            show_progress_bar=False,
        ).tolist()
        if len(v) != len(batch) or any(
            len(x) != 384 or not all(math.isfinite(y) for y in x) for x in v
        ):
            raise ValueError("无效向量")
        vectors.extend(v)
        print(f"{doi}: 向量化 {len(vectors)}/{len(evidence)}", flush=True)
    return evidence, vectors


def commit(doi, source_digest, evidence, vectors):
    paper = paper_id(doi)
    with pg.connect(write=True) as c:
        # Short locks only during publication: source updates cannot race the commit.
        c.execute(
            "LOCK TABLE rag_demo.catalog_documents,rag_demo.catalog_reactions IN SHARE MODE"
        )
        current = snapshot(c, doi)
        if not current or digest(current[1], current[2]) != source_digest:
            raise ValueError("处理期间原文或反应已更新/删除，请重跑")
        c.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))", ("rag_search:" + paper,)
        )
        old = c.execute(
            "SELECT metadata FROM rag_search.documents WHERE paper=%s", (paper,)
        ).fetchone()
        if old and old[0].get("catalog_doi") != doi:
            raise ValueError("索引编号归属冲突，未覆盖")
        payload, md, rows = current
        meta = dict(
            paper_id=paper,
            doi=doi,
            title=payload.get("title", doi),
            source_type="historical_catalog",
            catalog_doi=doi,
            catalog_fingerprint=source_digest,
            category=payload.get("category", "待分类"),
            subcategory=payload.get("subcategory", ""),
            index_version=pg.base.INDEX_VERSION,
            review_status="preserved_original_not_human_approved",
            rag_indexed=True,
            vector_count=len(evidence),
            reaction_count=len(rows),
            storage_backend="postgresql_pgvector",
        )
        fingerprint = hashlib.sha256(
            (
                source_digest
                + pg.base.dump(pg.base.CFG["embedding"])
                + pg.base.INDEX_VERSION
            ).encode()
        ).hexdigest()
        c.execute("DELETE FROM rag_search.evidence WHERE paper=%s", (paper,))
        c.execute("DELETE FROM rag_search.documents WHERE paper=%s", (paper,))
        c.execute(
            "INSERT INTO rag_search.documents(paper,collection,fingerprint,metadata,embedding_spec) VALUES(%s,%s,%s,%s,%s)",
            (paper, paper, fingerprint, Jsonb(meta), Jsonb(pg.base.CFG["embedding"])),
        )
        with c.cursor() as cur:
            cur.executemany(
                "INSERT INTO rag_search.evidence(paper,id,payload,embedding) VALUES(%s,%s,%s,%s::vector)",
                [
                    (paper, e["id"], Jsonb(e), json.dumps(v))
                    for e, v in zip(evidence, vectors)
                ],
            )
        ready, state, searchable = index_state(c, doi, md, rows)
        if not ready or not searchable:
            raise ValueError("提交前索引校验失败：" + state)
    return dict(
        doi=doi,
        paper=paper,
        status="ready",
        vectors=len(evidence),
        reactions=len(rows),
        searchable=True,
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--doi")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--remove-index", action="store_true")
    a = p.parse_args()
    doi = a.doi.strip().lower().removeprefix("https://doi.org/") if a.doi else None
    if a.remove_index and (not doi or not a.apply):
        p.error("移除索引需 --doi DOI --remove-index --apply")
    reports = []
    model = None
    with pg.connect(write=True) as guard:
        guard.autocommit = True
        if not guard.execute("SELECT pg_try_advisory_lock(33002902)").fetchone()[0]:
            raise SystemExit("已有历史文献索引任务运行")
        with pg.connect(write=True) as c:
            dois = [
                r[0]
                for r in c.execute(
                    "SELECT doi FROM rag_demo.catalog_documents WHERE (%s::text IS NULL OR doi=%s) ORDER BY doi",
                    (doi, doi),
                )
            ]
        if not dois:
            raise ValueError("未找到文献 DOI")
        for d in dois:
            try:
                with pg.connect(write=True) as c:
                    c.execute(
                        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                    )
                    doc = snapshot(c, d)
                    if not doc:
                        continue
                    payload, md, rows = doc
                    state = index_state(c, d, md, rows)
                    spec = c.execute(
                        "SELECT embedding_spec FROM rag_search.documents WHERE paper=%s",
                        (paper_id(d),),
                    ).fetchone()
                if a.remove_index:
                    with pg.connect(write=True) as c:
                        c.execute(
                            "SELECT pg_advisory_xact_lock(hashtext(%s))",
                            ("rag_search:" + paper_id(d),),
                        )
                        old = c.execute(
                            "SELECT metadata FROM rag_search.documents WHERE paper=%s",
                            (paper_id(d),),
                        ).fetchone()
                        if old and old[0].get("catalog_doi") != d:
                            raise ValueError("索引不属于此文献")
                        c.execute(
                            "DELETE FROM rag_search.evidence WHERE paper=%s",
                            (paper_id(d),),
                        )
                        c.execute(
                            "DELETE FROM rag_search.documents WHERE paper=%s",
                            (paper_id(d),),
                        )
                    report = dict(doi=d, status="index_removed", source_preserved=True)
                elif not md.strip() or not rows:
                    report = dict(doi=d, status="skipped", reason=state[1])
                elif state[0] and spec and spec[0] == pg.base.CFG["embedding"]:
                    report = dict(
                        doi=d, paper=paper_id(d), status="unchanged", searchable=True
                    )
                elif not a.apply:
                    report = dict(
                        doi=d,
                        paper=paper_id(d),
                        status="eligible",
                        reactions=len(rows),
                        markdown_chars=len(md),
                    )
                else:
                    if model is None:
                        model = pg.base.encoder()
                    evidence, vectors = build(d, md, rows, model)
                    report = commit(d, digest(md, rows), evidence, vectors)
            except Exception as exc:
                report = dict(
                    doi=d,
                    status="failed",
                    error=type(exc).__name__,
                    sqlstate=getattr(exc, "sqlstate", None),
                )
                if isinstance(exc, ValueError):
                    report["detail"] = str(exc)
                print("失败：", report, flush=True)
            reports.append(report)
            print(json.dumps(report, ensure_ascii=False), flush=True)
    path = (
        Path(__file__).resolve().parent
        / "result"
        / ("catalog_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    )
    path.parent.mkdir(exist_ok=True)
    data = json.dumps(dict(results=reports), ensure_ascii=False, indent=2)
    path.with_suffix(".json").write_text(data)
    with zipfile.ZipFile(path.with_suffix(".zip"), "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("report.json", data)
    print("结果：", path.with_suffix(".zip"))
    if any(r["status"] == "failed" for r in reports):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
