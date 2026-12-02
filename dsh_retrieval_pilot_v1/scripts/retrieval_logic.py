"""Retrieval helpers; no model, network, or database side effects."""

import math
import re
from collections import Counter

INDEX_VERSION = "reaction-fields-v3"
ANCHOR = re.compile(
    r"(?<![a-z])(?:table|表|scheme|方案|figure|fig\.?|图)\s*(\d+[a-z]?)(?![a-z0-9])",
    re.I,
)
ENTRY = re.compile(
    r"\bentr(?:y|ies)\s*[.:#：]?\s*(\d+[a-z]?)(?![a-z0-9])|第\s*(\d+)\s*(?:条|项|行)",
    re.I,
)


def anchors(text):
    result = set()
    for m in ANCHOR.finditer(text):
        word = m.group(0).lower()
        kind = (
            "table"
            if word.startswith(("table", "表"))
            else "scheme" if word.startswith(("scheme", "方案")) else "figure"
        )
        result.add((kind, m.group(1).lower()))
    return result


def entries(text):
    return {next(g for g in m.groups() if g).lower() for m in ENTRY.finditer(text)}


def exact_candidates(question, evidence):
    """Match identifiers only against primary source/ID, never inherited notes."""
    wanted_anchors, wanted_entries = anchors(question), entries(question)
    record_ids = {e["record_id"] for e in evidence if e["kind"] == "reaction"}
    wanted_ids = {
        rid
        for rid in record_ids
        if re.search(r"(?<![\w-])" + re.escape(rid) + r"(?![\w-])", question, re.I)
    }
    # Explicit unknown record IDs must not silently turn into similarity matches.
    id_mentions = set(re.findall(r"\b[A-Za-z]+\d+-[A-Za-z]+\d+-\d+\b", question))
    active = bool(wanted_anchors or wanted_entries or wanted_ids or id_mentions)
    matches = []
    for e in evidence:
        if e["kind"] != "reaction":
            continue
        source = e.get("source", {})
        primary = str(source.get("anchor", source.get("locator", "")))
        if wanted_anchors and not (anchors(primary) & wanted_anchors):
            continue
        if wanted_entries and not (entries(primary) & wanted_entries):
            continue
        if (wanted_ids or id_mentions) and e["record_id"].lower() not in {
            x.lower() for x in wanted_ids | id_mentions
        }:
            continue
        matches.append(e)
    return (
        active,
        matches,
        {
            "anchors": sorted(wanted_anchors),
            "entries": sorted(wanted_entries),
            "record_ids": sorted(wanted_ids | id_mentions),
        },
    )


LABELS = {
    "conditions": "反应条件 conditions",
    "yield_data": "产率及测量类型 yield",
    "photocatalyst": "光催化剂 photocatalyst",
    "nickel_catalyst": "镍催化剂 nickel catalyst",
    "HAT_catalyst": "氢转移催化剂 HAT catalyst",
    "ligand": "配体 ligand",
    "solvent": "溶剂 solvent",
    "time_h": "时间 h",
    "wavelength_nm": "波长 nm",
    "temperature": "温度 temperature",
    "light": "光照 light",
    "base": "碱 base",
    "ee_percent": "对映体过量 ee %",
    "dr": "非对映异构体比例 dr",
    "curated_reactant_smiles": "反应物 SMILES",
    "curated_product_smiles": "产物 SMILES",
}


def flatten(value, prefix=""):
    if isinstance(value, dict):
        for key, item in value.items():
            label = LABELS.get(key, key)
            yield from flatten(item, f"{prefix} {label}".strip())
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from flatten(item, f"{prefix}[{i + 1}]")
    else:
        yield f'{prefix}: {"未报告/未核实" if value is None else value}'


def reaction_text(record):
    # Provenance and review boilerplate remain in full record, not repeated in embeddings.
    keys = (
        "reaction_family",
        "conditions",
        "yield_data",
        "ee_percent",
        "dr",
        "curated_reactant_smiles",
        "curated_product_smiles",
        "reactant_molecule_ids",
        "product_molecule_ids",
        "byproducts",
    )
    states = condition_states(record)
    state_labels = {
        "absent": "未使用 / without / omitted",
        "present": "使用 / present",
        "unknown": "未报告，不能视为未使用 / unknown",
        "conflict": "字段矛盾，待核对 / conflict",
    }
    summary = [f"{LABELS.get(k, k)} 状态: {state_labels[v]}" for k, v in states.items()]
    return "\n".join(
        summary + list(flatten({k: record[k] for k in keys if k in record}))
    )


# Schema-specific mapping is separate from retrieval. New importers can normalize
# their fields to this schema without depending on Chroma or PostgreSQL.
AMOUNTS = {
    "nickel_catalyst": "nickel_mol_percent",
    "photocatalyst": "photocatalyst_mol_percent",
    "HAT_catalyst": "HAT_mol_percent",
    "ligand": "ligand_mol_percent",
    "base": "base_equiv",
}
ROLE_NAMES = {
    "nickel_catalyst": r"(?:镍催化剂|镍|nickel(?:\s+catalyst)?|Ni(?:\s+catalyst)?)",
    "photocatalyst": r"(?:光催化剂|photocatalyst)",
    "HAT_catalyst": r"(?:氢转移催化剂|HAT(?:\s+catalyst)?)",
    "ligand": r"(?:配体|ligand)",
    "base": r"(?:碱|base)",
    "light": r"(?:光照|照光|light)",
}
SOLVENTS = {
    "dmso": ("dmso", "二甲基亚砜", "dimethyl sulfoxide"),
    "acetonitrile": ("acetonitrile", "mecn", "乙腈"),
    "1,4-dioxane": ("1,4-dioxane", "1,4 dioxane", "1,4-二氧六环", "1,4-二噁烷"),
    "acetone": ("acetone", "丙酮"),
    "dmf": ("dmf", "dimethylformamide", "二甲基甲酰胺"),
    "thf": ("thf", "tetrahydrofuran", "四氢呋喃"),
    "water": ("water", "水"),
    "methanol": ("methanol", "meoh", "甲醇"),
    "ethanol": ("ethanol", "etoh", "乙醇"),
    "toluene": ("toluene", "甲苯"),
    "dichloromethane": ("dichloromethane", "dcm", "二氯甲烷"),
}


def alias_pattern(alias):
    return r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])"


def number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def condition_states(record):
    c = record.get("conditions") or {}
    states = {}
    for role, amount in AMOUNTS.items():
        name = str(c.get(role) or "").strip().lower()
        absent = name in {
            "none",
            "no",
            "absent",
            "omitted",
            "without",
            "无",
            "未使用",
            "未添加",
        }
        unknown = not name or name in {"unknown", "not reported", "未报告", "未核实"}
        n = number(c.get(amount))
        if absent and n is not None and n > 0:
            state = "conflict"
        elif n == 0 or absent:
            state = "absent"
        elif not unknown or (n is not None and n > 0):
            state = "present"
        else:
            state = "unknown"
        states[role] = state
    light = str(c.get("light") or "").lower()
    if re.search(
        r"\bdark\b|\bno light\b|\bwithout light\b|^none\b|暗反应|无光|避光", light
    ):
        states["light"] = "absent"
    elif light and light not in {"unknown", "not reported", "未报告", "未核实"}:
        states["light"] = "present"
    else:
        states["light"] = "unknown"
    return states


def query_constraints(question):
    """Conservative supported subset; never infer absence from a missing field."""
    constraints, notes = [], []
    # Do not turn a comparison of presence and absence into only the absent arm.
    comparison = bool(
        re.search(r"对比|比较|相比|vs\.?\b|versus|compare|有无|有没有", question, re.I)
    )
    for role, names in ROLE_NAMES.items():
        negative = re.search(
            r"(?:没有|不加|不添加|未添加|未使用|不使用|无|去掉|去除|移除|without\s+|no\s+|omit(?:ting)?\s+)"
            + names,
            question,
            re.I,
        )
        if role == "light" and re.search(
            r"暗反应|避光|无光(?!催化)|\bdark\b", question, re.I
        ):
            negative = True
        if negative and not comparison:
            constraints.append({"field": role, "operator": "state", "value": "absent"})
        elif negative or ("有无" in question and re.search(names, question, re.I)):
            notes.append("检测到条件对比，保留语义检索，不把对比问题缩减为无该条件。")
    solvents = [
        key
        for key, aliases in SOLVENTS.items()
        if any(re.search(alias_pattern(a), question, re.I) for a in aliases)
    ]
    if solvents:
        if len(solvents) == 1 and not re.search(
            r"不用|不使用|不是|除外|而非|without|instead|not\b|非.*溶剂", question, re.I
        ):
            constraints.append(
                {
                    "field": "solvent",
                    "operator": "equals_normalized",
                    "value": solvents[0],
                }
            )
        else:
            notes.append("涉及多溶剂或排除溶剂，暂不自动推定其逻辑关系，使用语义检索。")
    return constraints, list(dict.fromkeys(notes))


def condition_match(record, constraints):
    c = record.get("conditions") or {}
    states = condition_states(record)
    checks = []
    for rule in constraints:
        field = rule["field"]
        if rule["operator"] == "state":
            actual = states.get(field, "unknown")
            ok = actual == rule["value"]
        else:
            actual = str(c.get(field) or "").strip().lower()
            # Exact normalized solvent, not substring: a mixed solvent is not pure DMSO.
            ok = actual in SOLVENTS[rule["value"]]
        checks.append(dict(rule, actual=actual, matched=ok))
    return all(c["matched"] for c in checks), checks


def expand_query(question):
    """Small bilingual vocabulary, not paper-specific answers or ranking boosts."""
    pairs = [
        (r"氢原子转移|氢转移|\bHAT\b", "hydrogen atom transfer HAT"),
        (r"酰基自由基", "acyl radical"),
        (r"机理|机制", "mechanism mechanistic"),
        (r"淬灭", "quenching"),
        (r"能量转移", "energy transfer"),
        (r"电子转移", "electron transfer"),
        (r"激发态", "excited state"),
    ]
    return (
        question
        + " "
        + " ".join(
            value for pattern, value in pairs if re.search(pattern, question, re.I)
        )
    )


def attach_context(hits, evidence):
    """Return immediate MD neighbors with their own IDs and locations, not as hits."""
    texts = sorted(
        (e for e in evidence if e["kind"] == "text"),
        key=lambda e: (e["source"].get("file", ""), e["source"].get("char_start", 0)),
    )
    positions = {e["id"]: i for i, e in enumerate(texts)}
    for hit in hits:
        if hit["kind"] != "text":
            continue
        i = positions[hit["id"]]
        hit["adjacent_context"] = [
            dict(texts[j], context_only=True)
            for j in (i - 1, i + 1)
            if 0 <= j < len(texts)
            and texts[j]["source"].get("file") == hit["source"].get("file")
        ]
    return hits


def tokens(text):
    text = text.lower()
    english = re.findall(r"[a-z0-9]+(?:[-.][a-z0-9]+)*", text)
    chinese = re.findall(r"[\u4e00-\u9fff]+", text)
    return english + [s[i : i + 2] for s in chinese for i in range(max(1, len(s) - 1))]


def lexical_rank(question, evidence):
    counts = [Counter(tokens(e["text"])) for e in evidence]
    n = len(counts)
    avg = sum(map(lambda c: sum(c.values()), counts)) / max(n, 1)
    query = set(tokens(question))
    df = {t: sum(t in c for c in counts) for t in query}
    scored = []
    for e, c in zip(evidence, counts):
        score = 0.0
        for t in query:
            f = c[t]
            if f:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                score += (
                    idf
                    * f
                    * 2.2
                    / (f + 1.2 * (0.25 + 0.75 * sum(c.values()) / max(avg, 1)))
                )
        if score:
            scored.append((e["id"], score))
    return sorted(scored, key=lambda x: x[1], reverse=True)


def unique_hits(hits):
    seen, result = set(), []
    for hit in hits:
        key = (
            ("reaction", hit["record_id"])
            if hit["kind"] == "reaction"
            else ("text", hit["id"])
        )
        if key not in seen:
            seen.add(key)
            result.append(hit)
    return result
