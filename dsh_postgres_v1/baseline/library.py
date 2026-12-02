"""Personal literature pilot. Run on Inspire; no LLM or network model downloads."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid
from comparison import comparison_request, compare_records
from query_policy import (
    MECHANISM,
    BIB_QUERY,
    parameter_audit,
    prefer_body,
    bibliography_like,
)
from retrieval_logic import (
    INDEX_VERSION,
    exact_candidates,
    reaction_text,
    lexical_rank,
    unique_hits,
    query_constraints,
    condition_match,
    expand_query,
    attach_context,
)

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
ROOT = Path(os.environ["RETRIEVAL_ROOT"]).resolve()
CFG = json.loads((ROOT / "config/retrieval.json").read_text())
OUT = ROOT / "outputs"


def dump(value):
    return json.dumps(value, ensure_ascii=False, indent=2)


def database():
    OUT.mkdir(exist_ok=True)
    db = sqlite3.connect(OUT / "library.sqlite3")
    db.execute(
        "CREATE TABLE IF NOT EXISTS documents (paper TEXT PRIMARY KEY, collection TEXT, fingerprint TEXT, metadata TEXT)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS evidence (paper TEXT, id TEXT, payload TEXT, PRIMARY KEY(paper,id))"
    )
    return db


def client():
    import chromadb

    return chromadb.PersistentClient(path=str(ROOT / CFG["database_path"]))


def encoder():
    from sentence_transformers import SentenceTransformer

    path = ROOT / CFG["embedding"]["path"]
    if not (path / "config.json").is_file():
        raise ValueError(f"缺少完整模型目录：{path}")
    model = SentenceTransformer(str(path), device="cpu", local_files_only=True)
    model.max_seq_length = min(model.max_seq_length, 512)
    return model


def split_tokens(text, model, reserve=32):
    # Keep every source character, split by tokenizer offsets, reserve prefix/special tokens.
    spans = model.tokenizer(
        text, add_special_tokens=False, return_offsets_mapping=True, verbose=False
    )["offset_mapping"]
    size = min(384, model.max_seq_length - reserve)
    if size < 64:
        raise ValueError("模型序列长度不足")
    if not spans:
        return
    for start in range(0, len(spans), size - 48):
        end = min(start + size, len(spans))
        lo = 0 if start == 0 else spans[start][0]
        hi = len(text) if end == len(spans) else spans[end - 1][1]
        yield lo, hi, text[lo:hi]
        if end == len(spans):
            break


def ingest(args, db):
    catalog = json.loads((ROOT / CFG["catalog_path"]).read_text())
    doc = next((d for d in catalog["documents"] if d["paper_id"] == args.paper), None)
    if (
        not doc
        or doc["source_type"] != "personal_upload"
        or not doc["eligible_for_initial_import"]
    ):
        raise ValueError(
            "本入口仅接受 catalog 中允许导入的 personal 文献；平台审核包后续单独接入。"
        )
    folder = ROOT / doc["path"]
    md = (folder / "source.md").read_text()
    raw = (folder / "review_records.json").read_text()
    data = json.loads(raw)
    records = data["reactions"]
    ids = [r["record_id"] for r in records]
    if len(ids) != len(set(ids)) or data["doi"].lower() != doc["doi"].lower():
        raise ValueError("记录ID重复或文献DOI不匹配")
    fingerprint = hashlib.sha256(
        (md + raw + dump(doc) + dump(CFG["embedding"]) + INDEX_VERSION).encode()
    ).hexdigest()
    old = db.execute(
        "SELECT collection,fingerprint FROM documents WHERE paper=?", (args.paper,)
    ).fetchone()
    chroma = client()
    if old and old[1] == fingerprint and not args.rebuild:
        print(
            dump(
                {
                    "status": "unchanged",
                    "paper": args.paper,
                    "vectors": chroma.get_collection(old[0]).count(),
                    "rag_indexed": True,
                }
            )
        )
        return
    model = encoder()
    evidence = []
    for i, (lo, hi, text) in enumerate(split_tokens(md, model)):
        evidence.append(
            {
                "id": f"{args.paper}:md:{i}",
                "kind": "text",
                "text": text,
                "source": {
                    "file": str(Path(doc["path"]) / "source.md"),
                    "char_start": lo,
                    "char_end": hi,
                    "pdf_page_1based": None,
                },
            }
        )
    for record in records:
        header = f"文献 {args.paper}; DOI {record.get('paper_doi', '')}; 记录 {record['record_id']}; 来源 {dump(record['source'])}\n"
        for i, (lo, hi, text) in enumerate(
            split_tokens(
                reaction_text(record),
                model,
                reserve=len(model.tokenizer.encode(header, add_special_tokens=False))
                + 32,
            )
        ):
            evidence.append(
                {
                    "id": f"{args.paper}:reaction:{record['record_id']}:{i}",
                    "kind": "reaction",
                    "text": header + text,
                    "record_id": record["record_id"],
                    "source": record["source"],
                    "record": record,
                }
            )
    name = "lit_" + uuid.uuid4().hex
    coll = chroma.create_collection(name, metadata={"hnsw:space": "cosine"})
    try:
        for start in range(0, len(evidence), 16):
            batch = evidence[start : start + 16]
            vectors = model.encode(
                [CFG["embedding"]["passage_prefix"] + e["text"] for e in batch],
                normalize_embeddings=True,
                batch_size=4,
                show_progress_bar=False,
            )
            coll.add(
                ids=[e["id"] for e in batch],
                embeddings=vectors.tolist(),
                documents=[e["text"] for e in batch],
                metadatas=[
                    {
                        "paper_id": args.paper,
                        "kind": e["kind"],
                        "review_status": doc["review_status"],
                    }
                    for e in batch
                ],
            )
            print(
                f"入库进度：{min(start+16,len(evidence))}/{len(evidence)}", flush=True
            )
        if coll.count() != len(evidence):
            raise ValueError("向量数量校验失败")
        metadata = dict(
            doc,
            index_version=INDEX_VERSION,
            rag_indexed=True,
            reaction_count=len(records),
            vector_count=len(evidence),
        )
        with db:
            db.execute("DELETE FROM evidence WHERE paper=?", (args.paper,))
            db.executemany(
                "INSERT INTO evidence VALUES (?,?,?)",
                [(args.paper, e["id"], dump(e)) for e in evidence],
            )
            db.execute(
                "INSERT OR REPLACE INTO documents VALUES (?,?,?,?)",
                (args.paper, name, fingerprint, dump(metadata)),
            )
    except Exception:
        chroma.delete_collection(name)
        raise
    if old:
        try:
            chroma.delete_collection(old[0])
        except Exception as exc:
            print(f"旧索引清理失败（新索引已生效）：{exc}")
    result = {
        "status": "imported",
        "paper": args.paper,
        "reactions": len(records),
        "text_chunks": sum(e["kind"] == "text" for e in evidence),
        "vectors": len(evidence),
        "review_status": doc["review_status"],
        "rag_indexed": True,
        "dsh_connected": False,
    }
    (OUT / "last_import.json").write_text(dump(result))
    print(dump(result))


def rerank(question, hits):
    from sentence_transformers import CrossEncoder

    path = ROOT / CFG["reranker"]["path"]
    if not (path / "config.json").is_file():
        raise ValueError(f"缺少完整重排模型目录：{path}")
    model = CrossEncoder(str(path), device="cpu", max_length=512, local_files_only=True)
    # CrossEncoder truncates question/document pairs to its supported length.
    scores = model.predict(
        [(question, h["text"]) for h in hits], batch_size=4, show_progress_bar=False
    )
    for hit, score in zip(hits, scores):
        hit["rerank_score"] = float(score)
    return sorted(hits, key=lambda h: h["rerank_score"], reverse=True)


def search(args, db):
    row = db.execute(
        "SELECT collection,metadata FROM documents WHERE paper=?", (args.paper,)
    ).fetchone()
    if not row:
        raise ValueError("这篇文献尚未入库")
    metadata = json.loads(row[1])
    if metadata.get("index_version") != INDEX_VERSION:
        raise ValueError(
            "请先执行 ingest --paper " + args.paper + " --rebuild，更新反应检索文本。"
        )
    evidence = [
        json.loads(r[0])
        for r in db.execute(
            "SELECT payload FROM evidence WHERE paper=? ORDER BY id", (args.paper,)
        )
    ]
    all_evidence = evidence
    requested_kind = args.kind
    explicit_before_filter, _, _ = exact_candidates(args.question, evidence)
    if (
        not args.kind
        and not explicit_before_filter
        and not comparison_request(args.question)
        and MECHANISM.search(args.question)
    ):
        args.kind = "text"
    if args.kind:
        evidence = [e for e in evidence if e["kind"] == args.kind]
    payload = {
        "question": args.question,
        "document": metadata,
        "llm_called": False,
        "storage_backend": "postgresql_pgvector",
        "reranker_used": False,
        "warnings": [],
        "hits": [],
    }
    payload["query_policy"] = {
        "version": 3,
        "requested_kind": requested_kind,
        "effective_kind": args.kind,
        "mechanism_text_routing": requested_kind is None and args.kind == "text",
    }
    audit, parameter_hits = parameter_audit(args.question, all_evidence)
    if audit:
        payload["parameter_audit"] = audit
    constraints, constraint_notes = query_constraints(args.question)
    payload.update(constraints=constraints, query_expanded=expand_query(args.question))
    payload["warnings"].extend(constraint_notes)
    explicit, exact, selectors = exact_candidates(args.question, evidence)
    comparison = comparison_request(args.question)
    # Text-only search is intentionally semantic: chunk locations are not reaction IDs.
    if comparison and args.kind != "text":
        compared = compare_records(
            exact if explicit else evidence, comparison, args.top_k
        )
        payload["warnings"] = compared.pop("warnings")
        payload.update(
            compared,
            route="structured_comparison",
            comparison_request=comparison,
            selectors=selectors,
            constraints=[],
        )
        if explicit and not exact:
            payload["warnings"].append("指定编号没有匹配记录，未扩大到其他编号。")
    elif explicit and args.kind != "text":
        exact = unique_hits(exact)
        payload.update(
            route="structured_exact",
            selectors=selectors,
            match_count=len(exact),
            truncated=len(exact) > args.top_k,
            status="matched" if exact else "identifier_not_found",
            hits=[
                dict(e, match_type="primary_source_or_record_id")
                for e in exact[: args.top_k]
            ],
        )
        if len(exact) > args.top_k:
            payload["warnings"].append(
                "匹配条目多于 top-k；此结果不是整张表的全部记录，请增大 --top-k。"
            )
        if not exact:
            payload["warnings"].append(
                "没有匹配指定编号的结构化记录；没有用相似记录代替。可另用 --kind text 查正文。"
            )
        for hit in payload["hits"]:
            ok, checks = condition_match(hit["record"], constraints)
            hit["condition_checks"] = checks
            if not ok:
                payload["warnings"].append(
                    "指定编号的记录不满足问题中的条件；保留原记录供核对，不能按问题假设改写条件。"
                )
    elif audit and args.kind != "reaction":
        # Exhaustive keyword scan is bounded to indexed text, never a claim about missing SI.
        ranks = dict(lexical_rank(expand_query(args.question), parameter_hits))
        parameter_hits.sort(key=lambda h: ranks.get(h["id"], 0), reverse=True)
        payload.update(
            route="indexed_text_parameter_audit",
            status="retrieved" if parameter_hits else "not_found_in_indexed_text",
            match_count=len(parameter_hits),
            truncated=len(parameter_hits) > args.top_k,
            hits=[dict(h) for h in parameter_hits[: args.top_k]],
        )
        payload["warnings"].append(audit["limitation"])
    elif constraints and args.kind != "text":
        # Scan structured rows BEFORE top-k retrieval, so the valid control cannot
        # be lost outside vector recall. This stage is independent of vector storage.
        candidates = []
        for e in unique_hits(evidence):
            if e["kind"] != "reaction":
                continue
            ok, checks = condition_match(e["record"], constraints)
            if ok:
                candidates.append(
                    dict(
                        e,
                        text=reaction_text(e["record"]),
                        condition_checks=checks,
                        match_type="explicit_field_constraint",
                    )
                )
        ranks = dict(lexical_rank(expand_query(args.question), candidates))
        candidates.sort(key=lambda h: ranks.get(h["id"], 0), reverse=True)
        count = len(candidates)
        candidates = candidates[: args.candidates]
        if not args.no_rerank and candidates:
            try:
                candidates = rerank(args.question, candidates)
                payload["reranker_used"] = True
            except Exception as exc:
                payload["warnings"].append(
                    f"重排未完成，保留条件匹配排序：{type(exc).__name__}: {exc}"
                )
        payload.update(
            route="structured_conditions",
            status="matched" if count else "condition_not_found",
            match_count=count,
            truncated=count > args.top_k,
            hits=candidates[: args.top_k],
        )
        if not count:
            payload["warnings"].append(
                "没有明确满足条件的结构化记录；未报告不视为未使用，未返回条件不符的相似条目。可另用 --kind text 查正文。"
            )
        elif count > args.top_k:
            payload["warnings"].append("条件匹配记录超过 top-k，返回的不是全部记录。")
    elif not evidence:
        payload.update(route="hybrid", status="no_evidence", match_count=0)
    else:
        model = encoder()
        query = model.encode(
            [CFG["embedding"]["query_prefix"] + args.question],
            normalize_embeddings=True,
        ).tolist()
        coll = client().get_collection(row[0])
        result = coll.query(
            query_embeddings=query,
            n_results=min(args.candidates, len(evidence)),
            include=["distances"],
            where={"kind": args.kind} if args.kind else None,
        )
        lookup = {e["id"]: e for e in evidence}
        fused, distances = {}, {}
        for rank, (eid, distance) in enumerate(
            zip(result["ids"][0], result["distances"][0]), 1
        ):
            fused[eid] = fused.get(eid, 0) + 1 / (60 + rank)
            distances[eid] = distance
        lexical = lexical_rank(expand_query(args.question), evidence)[: args.candidates]
        for rank, (eid, score) in enumerate(lexical, 1):
            fused[eid] = fused.get(eid, 0) + 1 / (60 + rank)
        candidates = [
            dict(lookup[eid], fusion_score=score, cosine_distance=distances.get(eid))
            for eid, score in sorted(fused.items(), key=lambda x: x[1], reverse=True)
            if eid in lookup
        ]
        candidates = candidates[: args.candidates]
        if not args.no_rerank and candidates:
            try:
                candidates = rerank(expand_query(args.question), candidates)
                payload["reranker_used"] = True
            except Exception as exc:
                payload["warnings"].append(
                    f"重排未完成，保留混合检索排序：{type(exc).__name__}: {exc}"
                )
        hits = unique_hits(prefer_body(candidates, args.question))
        payload.update(
            route="hybrid",
            status="retrieved",
            candidate_chunks=len(candidates),
            unique_candidates=len(hits),
            hits=hits[: args.top_k],
        )
    payload["hits"] = attach_context(payload["hits"], evidence)
    if not BIB_QUERY.search(args.question):
        for hit in payload["hits"]:
            if "adjacent_context" in hit:
                hit["adjacent_context"] = [
                    c for c in hit["adjacent_context"] if not bibliography_like(c)
                ]
    if any(
        h.get("kind") == "text" and not (h.get("source") or {}).get("pdf_page_1based")
        for h in payload["hits"]
    ):
        payload["warnings"].append(
            "部分正文证据未绑定 PDF 页码；请引用 chunk ID 和已有定位，不推测页码。"
        )
    payload["evidence_policy"] = (
        "返回的是待审核资料中的证据，不等于已经核实的化学事实；评分不是正确概率。"
    )
    target = Path(args.output) if args.output else OUT / "last_search.json"
    if not target.is_absolute():
        target = ROOT / target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(dump(payload))
    print(dump(payload))


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("ingest")
    p.add_argument("--paper", required=True)
    p.add_argument("--rebuild", action="store_true")
    sub.add_parser("list")
    p = sub.add_parser("search")
    p.add_argument("--paper", required=True)
    p.add_argument("--question", required=True)
    p.add_argument("--top-k", type=int, default=5)
    p.add_argument("--kind", choices=["text", "reaction"])
    p.add_argument("--candidates", type=int, default=30)
    p.add_argument("--no-rerank", action="store_true")
    p.add_argument("--output", help="结果文件，相对路径以包根目录为基准")
    p = sub.add_parser("remove")
    p.add_argument("--paper", required=True)
    p.add_argument("--confirm", action="store_true")
    args = parser.parse_args()
    with database() as db:
        if args.command == "ingest":
            ingest(args, db)
        elif args.command == "search":
            if args.top_k < 1 or args.candidates < args.top_k:
                raise ValueError("top-k 必须为正数，candidates 不能小于 top-k")
            search(args, db)
        elif args.command == "list":
            print(
                dump(
                    [
                        json.loads(row[0])
                        for row in db.execute(
                            "SELECT metadata FROM documents ORDER BY paper"
                        )
                    ]
                )
            )
        elif args.command == "remove":
            if not args.confirm:
                raise ValueError("移出检索库需加 --confirm；保留原始上传文件。")
            row = db.execute(
                "SELECT collection FROM documents WHERE paper=?", (args.paper,)
            ).fetchone()
            if row:
                client().delete_collection(row[0])
                db.execute("DELETE FROM evidence WHERE paper=?", (args.paper,))
                db.execute("DELETE FROM documents WHERE paper=?", (args.paper,))
            print(
                dump(
                    {
                        "status": "removed" if row else "not_indexed",
                        "paper": args.paper,
                        "source_files_preserved": True,
                    }
                )
            )


if __name__ == "__main__":
    main()
