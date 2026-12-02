"""Map approved platform fields without inventing chemistry or absent conditions."""

import re


def scalar(value, units):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    m = re.fullmatch(
        r"\s*([+-]?\d+(?:\.\d+)?)\s*(?:" + units + r")?\s*", str(value or ""), re.I
    )
    return float(m[1]) if m else None


def normalize(row, paper):
    if row.get("status") != "approved":
        raise ValueError("包含未审核反应，停止入库")
    rid = str(row["reaction_id"])
    entry = str(row.get("entry") or rid)
    locator = str(row.get("locator") or "")
    match = re.search(r"(?:entry\s*|[-_]T\d+[-_])(\d+)$", entry, re.I)
    source = {
        "document": "main",
        "file": "source.pdf",
        "pdf_page_1based": row.get("page"),
        "anchor": locator
        + (
            (" entry " + str(int(match[1])))
            if match and "entry" not in locator.lower()
            else ""
        ),
        "entry": entry,
        "chunk_ids": row.get("chunk_ids", []),
        "primary_chunk_ids": row.get("primary_chunk_ids", []),
    }
    components = row.get("components") or []
    c = {
        k: row.get(k) or None
        for k in (
            "solvent",
            "base",
            "additives",
            "temperature",
            "light",
            "ratio",
            "scale",
            "atmosphere",
        )
    }
    c.update(
        time_h=scalar(row.get("time"), "h|hours?|小时"),
        wavelength_nm=scalar(row.get("wavelength"), "nm|纳米"),
        time_reported=row.get("time"),
        wavelength_reported=row.get("wavelength"),
        catalysts=[
            x for x in components if x.get("role") in ("catalyst", "photocatalyst")
        ],
        ligand="; ".join(
            x.get("label", "") for x in components if x.get("role") == "ligand"
        )
        or None,
    )
    # Generic catalyst is deliberately NOT assigned photocatalyst/Ni/HAT by name guessing.
    record = dict(
        record_id=entry,
        paper_doi=row.get("doi"),
        reaction_family=row.get("reaction_type") or None,
        source=source,
        conditions=c,
        yield_data={
            "value": scalar(row.get("yield"), "%"),
            "unit": "%",
            "type": row.get("yield_type") or None,
            "reported": row.get("yield"),
            "outcome": row.get("outcome"),
        },
        ee_percent=scalar(row.get("ee"), "%"),
        er=row.get("er"),
        dr=row.get("dr"),
        regioselectivity=row.get("regioselectivity"),
        byproducts=row.get("byproducts"),
        notes=row.get("notes"),
        components=components,
        review_status="approved",
        platform_reaction_id=rid,
        curated_reactant_smiles=[
            x["smiles"]
            for x in components
            if x.get("role") == "reactant" and x.get("smiles")
        ],
        curated_product_smiles=[
            x["smiles"]
            for x in components
            if x.get("role") == "product" and x.get("smiles")
        ],
    )
    # Partial structures must not be mistaken for complete substrate identity in comparisons.
    for role, key in [
        ("reactant", "curated_reactant_smiles"),
        ("product", "curated_product_smiles"),
    ]:
        selected = [x for x in components if x.get("role") == role]
        if not selected or not all(x.get("smiles") for x in selected):
            record[key] = []
    record["annotation_fields"] = {
        k: row.get(k)
        for k in (
            "yield",
            "yield_type",
            "outcome",
            "ee",
            "er",
            "time",
            "wavelength",
            "evidence",
        )
    }
    return record
