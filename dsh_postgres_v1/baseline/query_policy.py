"""Read-only query policy: no paper IDs, expected answers or database mutations."""

import re

MECHANISM = re.compile(
    r"机理|机制|为什么|作用|如何.*(?:形成|生成|转移)|mechanis|\brole\b|\bwhy\b|quench|淬灭|电子转移|能量转移|氢原子转移|\bHAT\b",
    re.I,
)
BIB_QUERY = re.compile(r"参考文献|引用文献|bibliograph|references|cited", re.I)
PARAMETERS = {
    "photon_flux": (
        r"光通量|光子通量|photon\s+flux|light\s+flux",
        r"光(?:子)?通量|photon\s+flux|light\s+flux|einstein|actinometr",
    ),
    "lamp_distance": (
        r"灯距|灯.*距离|距离.*灯|lamp\s+distance|distance.*(?:lamp|light)|(?:lamp|light).*distance",
        r"灯距|灯.*距离|distance|\baway\b|\bcm\b|\bmm\b",
    ),
    "wavelength": (
        r"波长|wavelength",
        r"波长|wavelength|\bnm\b|nanomet|visible\s+light|ultraviolet|\bLED\b|可见光|紫外",
    ),
    "light_power": (
        r"光功率|灯.*功率|lamp\s+power|light\s+power|watt",
        r"功率|power|watt|\b\d+(?:\.\d+)?\s*W\b",
    ),
    "quantum_yield": (
        r"量子产率|quantum\s+yield",
        r"量子产率|quantum\s+yield|actinometr",
    ),
}


def requested_parameters(question):
    return {
        name: pattern
        for name, (query, pattern) in PARAMETERS.items()
        if re.search(query, question, re.I)
    }


def bibliography_like(hit):
    if hit.get("kind") != "text":
        return False
    text = hit.get("text", "")
    # Deliberately conservative: mixed prose/citation chunks remain searchable.
    years = len(re.findall(r"\b(?:19|20)\d{2}\s*[,;]", text))
    numbered = len(re.findall(r"(?:^|\n)\s*\(?\d{1,3}\)?[.)]?\s+[A-Z]", text))
    heading = bool(
        re.match(r"\s*#{0,6}\s*(?:references|bibliography|参考文献)\b", text, re.I)
    )
    return years >= 3 and (numbered >= 2 or years >= 5 or heading)


def parameter_audit(question, evidence):
    terms = requested_parameters(question)
    if not terms:
        return None, []
    texts = [e for e in evidence if e.get("kind") == "text"]
    useful = [e for e in texts if not bibliography_like(e)]
    matched_ids, rows = set(), []
    for name, pattern in terms.items():
        matches = [e for e in useful if re.search(pattern, e.get("text", ""), re.I)]
        matched_ids.update(e["id"] for e in matches)
        rows.append(
            {
                "parameter": name,
                "keyword_pattern": pattern,
                "candidate_count": len(matches),
                "candidate_ids": [e["id"] for e in matches[:12]],
                "candidate_ids_omitted": max(0, len(matches) - 12),
                "result": (
                    "keyword_candidates_require_reading"
                    if matches
                    else "no_keyword_match_in_indexed_text"
                ),
            }
        )
    return {
        "scope": "All indexed text chunks of this paper, not the original PDF or unindexed SI/images.",
        "text_chunks_scanned": len(texts),
        "bibliography_chunks_excluded": len(texts) - len(useful),
        "parameters": rows,
        "limitation": "关键词命中不等于报告了数值；无命中只能说明已入库文本中未找到，不证明全文或 SI 未报告。",
    }, [e for e in useful if e["id"] in matched_ids]


def prefer_body(candidates, question):
    if BIB_QUERY.search(question):
        return candidates
    return sorted(
        candidates, key=bibliography_like
    )  # stable; retain references as fallback
