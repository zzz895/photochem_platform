"""Caption-grounded task inventory. PDF pages are one-based, never supplied by LLM."""

import re
from copy import deepcopy

POLICY = "caption-anchors-v26"
CAPTION_CLASSES = {
    "imagecaption",
    "tablecaption",
    "figurecaption",
    "schemecaption",
    "caption",
    "legend",
    "title",
}
PATTERN = re.compile(
    r"^(Table|Scheme)\s*([1-9][0-9]*)(?:\s*\(?([a-z])\)?)?(?=$|[\s.:：—–-])", re.I
)

# One canonical inventory for prompting, validation and task discovery.
EVIDENCE_CLASSES = CAPTION_CLASSES | {
    "molecule",
    "expression",
    "table",
    "tablefootnote",
    "paragraph",
    "documenttitle",
    "moleculeid",
    "pagenote",
}


def evidence_objects(data):
    result = []
    for i, o in enumerate(data.get("objects", [])):
        if o.get("class") not in EVIDENCE_CLASSES:
            continue
        page = o.get("page")
        if not isinstance(page, int) or isinstance(page, bool) or page < 0:
            raise ValueError("证据对象缺少有效PDF页码：obj_" + str(i))
        result.append(
            {
                "source_id": f"obj_{i}",
                "kind": o.get("class"),
                "page": page + 1,
                "bbox": o.get("float_xyxy"),
                "text": o.get("str", ""),
                "is_markush": o.get("is_markush"),
            }
        )
    return result


def label(value):
    m = re.fullmatch(
        r"(Table|Scheme)\s*([1-9][0-9]*)(?:\s*\(?([a-z])\)?)?", str(value).strip(), re.I
    )
    if not m:
        return None, None
    return m[1].title() + " " + m[2], (m[3] or "").lower()


def inventory(data):
    anchors = {}
    ignored = []
    for i, o in enumerate(data.get("objects", [])):
        text = re.sub(r"^[#* _]+", "", str(o.get("str", ""))).replace("**", "").strip()
        m = PATTERN.match(text)
        if not m:
            continue
        # Body references, even ones starting a sentence, are not captions.
        if o.get("class") not in CAPTION_CLASSES:
            ignored.append(
                {"source_id": f"obj_{i}", "reason": "not_caption", "text": text[:120]}
            )
            continue
        page = o.get("page")
        if not isinstance(page, int) or isinstance(page, bool) or page < 0:
            raise ValueError("图表标题缺少有效的零基PDF页码：obj_" + str(i))
        key = m[1].title() + " " + m[2]
        page += 1
        a = anchors.setdefault(
            key,
            {
                "locator": key,
                "page": page,
                "pages": [],
                "caption_source_ids": [],
                "captions": [],
            },
        )
        a["pages"] = sorted(set(a["pages"] + [page]))
        a["page"] = min(a["pages"])
        a["caption_source_ids"].append(f"obj_{i}")
        a["captions"].append(
            {
                "source_id": f"obj_{i}",
                "page": page,
                "text": text,
                "bbox": o.get("float_xyxy"),
            }
        )
    for a in anchors.values():
        # Same-page objects remain context. The model must identify the target diagram,
        # not blindly treat every molecule on this page as belonging to it.
        a["primary_source_ids"] = [
            o["source_id"] for o in evidence_objects(data) if o["page"] in a["pages"]
        ]
    return {
        "policy": POLICY,
        "anchors": list(anchors.values()),
        "ignored_references": ignored,
    }


def constrain(compact, scope, objects):
    result = deepcopy(compact)
    rejected = []
    changes = []
    byid = {o["source_id"]: o for o in objects}

    # Normalize reference spelling only when the exact target exists.
    # Restrict rewriting to evidence fields; never alter chemical text or SMILES.
    def normalize(value, path=""):
        if isinstance(value, dict):
            for k, v in value.items():
                if k in ("source_ids", "source_id", "field_evidence"):
                    value[k] = refs(v, path + "/" + k)
                else:
                    normalize(v, path + "/" + k)
        elif isinstance(value, list):
            for i, v in enumerate(value):
                normalize(v, path + "/" + str(i))

    def refs(value, path):
        if isinstance(value, str):
            if value in byid:
                return value
            m = re.fullmatch(r"obj[_ ]?(\d+)", value.strip(), re.I)
            target = "obj_" + m[1] if m else None
            if target in byid:
                changes.append(
                    {
                        "kind": "source_id_spelling",
                        "path": path,
                        "from": value,
                        "to": target,
                    }
                )
                return target
            return value
        if isinstance(value, list):
            return [refs(v, path + "/" + str(i)) for i, v in enumerate(value)]
        if isinstance(value, dict):
            return {k: refs(v, path + "/" + k) for k, v in value.items()}
        return value

    normalize(result)
    accepted = []
    for e in result.get("experiments", []):
        key, panel = label(e.get("locator", ""))
        ids = e.get("source_ids", [])
        if not isinstance(ids, list):
            ids = []
        reason = None
        if key != scope["locator"]:
            reason = "unknown_or_other_anchor"
        elif not ids or any(not isinstance(x, str) or x not in byid for x in ids):
            reason = "missing_or_unknown_evidence"
        elif not any(
            x in scope["primary_source_ids"] and x not in scope["caption_source_ids"]
            for x in ids
        ):
            reason = "no_primary_result_evidence"
        if reason:
            rejected.append({"reason": reason, "experiment": e})
            continue
        evidence_pages = sorted(
            {byid[x]["page"] for x in ids if x in scope["primary_source_ids"]}
        )
        if e.get("page") != scope["page"] or e.get("locator") != key:
            changes.append(
                {
                    "entry": e.get("entry_label"),
                    "from": [e.get("locator"), e.get("page")],
                    "to": [key, scope["page"]],
                }
            )
        e["locator"] = key
        e["page"] = scope["page"]
        note = "来源PDF页：" + ",".join(map(str, evidence_pages))
        if panel:
            note += "；子图：" + panel
        e["notes"] = "；".join(filter(None, [str(e.get("notes") or ""), note]))
        accepted.append(e)
    result["experiments"] = accepted
    return result, {"policy": POLICY, "rejected": rejected, "corrections": changes}


def validate_upload(data, formatted):
    inv = inventory(formatted)
    allowed = {a["locator"]: a for a in inv["anchors"]}
    seen = set()
    for g in data.get("tasks", []):
        key, panel = label(g.get("locator", ""))
        if panel or key not in allowed or g.get("locator") != key:
            raise ValueError(
                "任务不在真实Table/Scheme标题清单中，请从LLM步骤重跑："
                + str(g.get("locator"))
            )
        if key in seen:
            raise ValueError("同一图表出现重复任务：" + key)
        if g.get("page") != allowed[key]["page"]:
            raise ValueError("任务PDF页码不匹配真实标题：" + key)
        seen.add(key)
    if not seen:
        raise ValueError("没有可上传的真实图表任务")
    return inv
