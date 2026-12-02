"""Storage-independent, conservative comparison of reported reaction records."""

import json
import re
from collections import Counter
from itertools import combinations
from retrieval_logic import (
    AMOUNTS,
    ROLE_NAMES,
    SOLVENTS,
    alias_pattern,
    condition_states,
    number,
    unique_hits,
)


def comparison_request(question):
    if not re.search(
        r"比较|对比|相比|有无|有没有|compare|versus|\bvs\b|区别|差别", question, re.I
    ):
        return None
    roles = [
        k for k, pattern in ROLE_NAMES.items() if re.search(pattern, question, re.I)
    ]
    if (
        re.search(r"暗反应|避光|无光(?!催化)|\bdark\b", question, re.I)
        and "light" not in roles
    ):
        roles.append("light")
    solvents = [
        k
        for k, names in SOLVENTS.items()
        if any(re.search(alias_pattern(n), question, re.I) for n in names)
    ]
    fields = list(roles)
    for field, pattern in [
        ("solvent", r"溶剂|solvent"),
        ("time_h", r"时间|time|duration"),
        ("temperature", r"温度|temperature"),
        ("wavelength_nm", r"波长|wavelength"),
    ]:
        if re.search(pattern, question, re.I) or (field == "solvent" and solvents):
            fields.append(field)
    fields = list(dict.fromkeys(fields))
    # Multi-factor/unspecified questions are explicit unsupported comparisons,
    # never silently reduced to a guessed single factor.
    field = fields[0] if len(fields) == 1 else None
    presence = bool(
        field in ROLE_NAMES
        and re.search(
            r"有无|有没有|不加|未加|没有|无|去掉|暗反应|避光|without|\bno\b|\bdark\b|presence|absence",
            question,
            re.I,
        )
    )
    return {
        "field": field,
        "mentioned_fields": fields,
        "presence_contrast": presence,
        "solvents": solvents,
        "metric": (
            "unsupported"
            if re.search(r"\bee\b|\ber\b|\bdr\b|选择性", question, re.I)
            else "yield"
        ),
    }


def norm(value, field=""):
    if (
        value is None
        or value == ""
        or str(value).lower() in {"unknown", "not reported", "n/a", "未报告", "未核实"}
    ):
        return None
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    if number(value) is not None:
        return number(value)
    text = str(value).strip().lower()
    if field == "solvent":
        for key, names in SOLVENTS.items():
            if text in names:
                return key
    return text


def identity(record):
    # Scope IDs to the paper. A split_group alone is NOT proof of same substrates.
    doi = record.get("paper_doi")
    for left, right, label in [
        ("reactant_molecule_ids", "product_molecule_ids", "paper_molecule_ids"),
        ("curated_reactant_smiles", "curated_product_smiles", "exact_curated_smiles"),
    ]:
        a, b = record.get(left), record.get(right)
        if not doi or not a or not b:
            continue
        a, b = a if isinstance(a, list) else [a], b if isinstance(b, list) else [b]
        if not all(isinstance(x, str) and x.strip() for x in a + b):
            continue
        return (doi.lower(), label, tuple(sorted(a)), tuple(sorted(b)))
    return None


def compare_records(evidence, request, limit=5):
    field = request["field"]
    if not field or request["metric"] != "yield":
        return {
            "status": "comparison_needs_clarification",
            "pairs": [],
            "hits": [],
            "warnings": [
                "当前结构化比较支持一次指定一个条件的产率对比；请明确条件，ee/er/dr 对比尚未实现。"
            ],
        }
    groups = {}
    for hit in unique_hits(evidence):
        if hit["kind"] == "reaction":
            key = identity(hit["record"])
            if key:
                groups.setdefault(key, []).append(hit)
    pairs, rejected = [], Counter()
    affected = {field}
    if field in AMOUNTS:
        affected.add(AMOUNTS[field])
    if field == "temperature":
        affected.add("temperature_C")
    for key, hits in groups.items():
        for a, b in combinations(hits, 2):
            ra, rb = a["record"], b["record"]
            # Equal labels must not conceal explicitly different curated structures.
            if any(
                ra.get(k) and rb.get(k) and ra[k] != rb[k]
                for k in ("curated_reactant_smiles", "curated_product_smiles")
            ):
                rejected["structure_conflict"] += 1
                continue
            ca, cb = ra.get("conditions") or {}, rb.get("conditions") or {}
            ya, yb = ra.get("yield_data") or {}, rb.get("yield_data") or {}
            if (
                number(ya.get("value")) is None
                or number(yb.get("value")) is None
                or not norm(ya.get("type"))
                or not norm(ya.get("unit"))
                or norm(ya.get("type")) != norm(yb.get("type"))
                or norm(ya.get("unit")) != norm(yb.get("unit"))
            ):
                rejected["yield_basis_missing_or_different"] += 1
                continue
            sa, sb = condition_states(ra), condition_states(rb)
            if "conflict" in sa.values() or "conflict" in sb.values():
                rejected["conflicting_condition_fields"] += 1
                continue
            if request["presence_contrast"]:
                if {sa.get(field), sb.get(field)} != {"present", "absent"}:
                    continue
            else:
                va = [norm(ca.get(k), k) for k in sorted(affected)]
                vb = [norm(cb.get(k), k) for k in sorted(affected)]
                if va == vb or all(v is None for v in va) or all(v is None for v in vb):
                    continue
                if (
                    field == "solvent"
                    and request["solvents"]
                    and {va[0], vb[0]} != set(request["solvents"])
                ):
                    continue
            mismatches, unknown, equal = [], [], []
            for name in sorted((set(ca) | set(cb)) - affected):
                va, vb = norm(ca.get(name), name), norm(cb.get(name), name)
                if va is None or vb is None:
                    unknown.append(
                        {"field": name, "left": ca.get(name), "right": cb.get(name)}
                    )
                elif va != vb:
                    mismatches.append(name)
                else:
                    equal.append(name)
            if mismatches:
                rejected["other_reported_conditions_differ"] += 1
                continue
            if not equal:
                rejected["insufficient_shared_conditions"] += 1
                continue
            pair = {
                "record_ids": [a["record_id"], b["record_id"]],
                "varied_field": field,
                "identity_basis": key[1],
                "yield_basis": ya["type"],
                "unit": ya["unit"],
                "values": [ya["value"], yb["value"]],
                "right_minus_left": number(yb["value"]) - number(ya["value"]),
                "difference_unit": (
                    "percentage_points" if ya["unit"] == "%" else ya["unit"]
                ),
                "changed_conditions": {
                    k: [ca.get(k), cb.get(k)] for k in sorted(affected)
                },
                "matching_reported_conditions": equal,
                "unknown_conditions": unknown,
                "quality": (
                    "candidate_with_missing_conditions"
                    if unknown
                    else "matched_reported_conditions"
                ),
                "sources": [a["source"], b["source"]],
                "_hits": [a, b],
            }
            pairs.append(pair)
    # No yield-based preference: do not select the largest effect as the control.
    pairs.sort(
        key=lambda p: (
            len(p["unknown_conditions"]),
            -len(p["matching_reported_conditions"]),
            p["record_ids"],
        )
    )
    selected, chosen = [], {}
    for pair in pairs:
        needed = [h for h in pair["_hits"] if h["record_id"] not in chosen]
        if len(chosen) + len(needed) > limit:
            continue
        chosen.update(
            (h["record_id"], dict(h, match_type="matched_comparison_candidate"))
            for h in needed
        )
        selected.append({k: v for k, v in pair.items() if k != "_hits"})
    notes = [
        "对比只使用同文献相同底物/产物标识、相同产率测量口径；未报告条件不视为相同，差值不证明因果关系。",
        "分子编号对应关系与数据审核状态沿用入库记录，本次未重新核实化学结构。",
    ]
    if not selected:
        notes.append(
            "没有可返回的成对证据；请核对结构标识、测量口径、条件覆盖及 top-k（至少 2），不能用其他底物补齐。"
        )
    elif any(p["unknown_conditions"] for p in selected):
        notes.append("对照中存在未知条件：只能视为候选对照，不能宣称严格单变量实验。")
    return {
        "status": (
            "comparison_candidates" if selected else "insufficient_comparison_evidence"
        ),
        "pairs": selected,
        "hits": list(chosen.values()),
        "pair_count": len(pairs),
        "truncated": len(selected) < len(pairs),
        "rejected_pair_counts": dict(rejected),
        "warnings": notes,
    }
