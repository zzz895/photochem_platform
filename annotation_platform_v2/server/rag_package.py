"""Deterministic export preparation; no model calls or network downloads."""

import re
import uuid

LIMIT = 1400  # characters, not tokens; embedding must still enforce its token limit


def anchor_key(value):
    match = re.fullmatch(r"\s*(table|scheme)\s*(\d+)([a-z]?)\s*", value or "", re.I)
    return "".join(match.groups()).lower() if match else None


def resolve_evidence(locator, selected, chunks):
    def key(value):
        return anchor_key(value) or re.sub(r"\s+", " ", value or "").strip().casefold()

    primary = sorted(
        c["chunk_id"]
        for c in chunks
        if key(locator) and key(c["anchor"]) == key(locator)
    )
    if not primary:
        raise ValueError(f"{locator} 缺少同表号的来源片段，请管理员核对任务来源")
    by_id = {c["chunk_id"]: c for c in chunks}
    # Keep supplementary prose evidence; unrelated Table/Scheme links are legacy errors.
    extra = sorted(
        cid for cid in selected if cid in by_id and not anchor_key(by_id[cid]["anchor"])
    )
    return list(dict.fromkeys(primary + extra)), primary


def pieces(text):
    start = 0
    while start < len(text):
        end = min(start + LIMIT, len(text))
        if end < len(text):
            boundary = text.rfind("\n", start + LIMIT // 2, end)
            if boundary > start:
                end = boundary + 1
        part = text[start:end]
        if part.strip():
            yield start, end, part
        start = end


def scoped_body(body, anchor):
    """Do not let a caption window absorb the following named section."""
    for match in re.finditer(
        r"(?m)^\s*(?:#{1,6}\s+)?[■▪◆*\s]*(Table\s+\d+[A-Za-z]?|Scheme\s+\d+[A-Za-z]?|CONCLUSIONS?\b|REFERENCES\b|AUTHOR INFORMATION\b|ASSOCIATED CONTENT\b|ACKNOWLEDGMENTS?\b)",
        body,
        re.I,
    ):
        if anchor_key(match.group(1)) != anchor_key(anchor):
            return body[: match.start()]
    return body


def build_chunks(document_id, markdown, parents, rows):
    output = []
    mapping = {}

    def add(text, anchor, parent_id, origin):
        ids = []
        for start, end, part in pieces(text):
            identity = f"{document_id}|{origin}|{parent_id}|{anchor}|{start}|{part}"
            cid = str(uuid.uuid5(uuid.NAMESPACE_URL, identity))
            ids.append(cid)
            output.append(
                dict(
                    chunk_id=cid,
                    document_id=document_id,
                    anchor=anchor,
                    parent_chunk_id=parent_id,
                    origin=origin,
                    char_start=start,
                    char_end=end,
                    text=part,
                    reaction_ids=[],
                )
            )
        return ids

    # One full-text pass replaces overlapping historical section/anchor copies.
    for n, section in enumerate(re.split(r"(?=^#{1,6}\s)", markdown, flags=re.M)):
        add(section, f"section-{n}", None, "markdown")
    used = {cid for row in rows for cid in row["chunk_ids"]}
    for parent in sorted(parents, key=lambda c: c["chunk_id"]):
        if parent["chunk_id"] not in used:
            continue
        body = (
            scoped_body(parent["text"], parent["anchor"])
            if anchor_key(parent["anchor"])
            else parent["text"]
        )
        mapping[parent["chunk_id"]] = add(
            body, parent["anchor"], parent["chunk_id"], "reaction_evidence"
        )
    by_id = {c["chunk_id"]: c for c in output}
    for row in rows:
        parents_ids = row["chunk_ids"]
        row["source_chunk_ids"] = parents_ids
        row["chunk_ids"] = list(
            dict.fromkeys(cid for pid in parents_ids for cid in mapping.get(pid, []))
        )
        primary = row.pop("primary_source_chunk_ids", [])
        row["primary_chunk_ids"] = [
            cid for pid in primary for cid in mapping.get(pid, [])
        ]
        if not row["primary_chunk_ids"]:
            raise ValueError(f"{row['entry']} 的主证据为空，不能导出")
        for cid in row["chunk_ids"]:
            by_id[cid]["reaction_ids"].append(row["reaction_id"])
    return output


def validate_package(manifest, chunks, rows):
    did = manifest["document_id"]
    ids = {c["chunk_id"] for c in chunks}
    if len(ids) != len(chunks):
        raise ValueError("重复 chunk_id")
    if len({r["reaction_id"] for r in rows}) != len(rows):
        raise ValueError("重复 reaction_id")
    if any(
        c["document_id"] != did or not c["text"].strip() or len(c["text"]) > LIMIT
        for c in chunks
    ):
        raise ValueError("文献归属或分块长度错误")
    for row in rows:
        if row["document_id"] != did or row["status"] != "approved":
            raise ValueError("反应归属或审核状态错误")
        if not row["chunk_ids"] or not set(row["chunk_ids"]) <= ids:
            raise ValueError("反应存在悬空证据引用")
        if not row["primary_chunk_ids"] or not set(row["primary_chunk_ids"]) <= set(
            row["chunk_ids"]
        ):
            raise ValueError("主证据引用错误")
        for c in chunks:
            if c["chunk_id"] in row["primary_chunk_ids"] and anchor_key(
                c["anchor"]
            ) != anchor_key(row["locator"]):
                raise ValueError("主证据表号与反应不一致")
    expected = {c["chunk_id"]: set() for c in chunks}
    for row in rows:
        for cid in row["chunk_ids"]:
            expected[cid].add(row["reaction_id"])
    if any(set(c.get("reaction_ids", [])) != expected[c["chunk_id"]] for c in chunks):
        raise ValueError("片段与反应的双向引用不一致")
    if manifest["chunk_count"] != len(chunks) or manifest["reaction_count"] != len(
        rows
    ):
        raise ValueError("包内计数不一致")
    return dict(
        valid=True,
        chunks=len(chunks),
        reactions=len(rows),
        max_chunk_chars=max((len(c["text"]) for c in chunks), default=0),
        checks=[
            "document ownership",
            "unique IDs",
            "approved reactions",
            "primary anchor match",
            "no dangling references",
            "bounded chunks",
        ],
    )
