"""Reviewed extraction exchange format; never silently repairs chemical structures."""

import re
from copy import deepcopy

FIELDS = {
    "reaction_type",
    "solvent",
    "base",
    "additives",
    "wavelength",
    "light",
    "temperature",
    "time",
    "ratio",
    "scale",
    "atmosphere",
    "yield",
    "yield_type",
    "outcome",
    "ee",
    "er",
    "dr",
    "regioselectivity",
    "byproducts",
    "notes",
}
ROLES = {"reactant", "product", "catalyst", "ligand", "reagent", "byproduct"}


def anchor(value):
    # v18: explicit PDF text-page anchor
    text_page = re.fullmatch(r"Page\s+([1-9][0-9]*)\s+text", str(value).strip(), re.I)
    if text_page:
        return "Page " + str(int(text_page[1])) + " text"
    match = re.fullmatch(
        r"(Table|Scheme|Fig(?:ure)?)\.?\s*(\d+[a-z]?)", str(value).strip(), re.I
    )
    if not match:
        raise ValueError("图表编号须为 Table 1 / Scheme 2 / Figure 3 等明确编号")
    kind = "Figure" if match[1].lower().startswith("fig") else match[1].title()
    return kind + " " + match[2].lower()


def doi(value):
    return re.sub(
        r"^https?://(?:dx\.)?doi\.org/", "", str(value).strip(), flags=re.I
    ).lower()


# Only conditions may be inherited; numerical outcomes always belong to a row.
COMMON_FIELDS = FIELDS - {
    "yield",
    "ee",
    "er",
    "dr",
    "regioselectivity",
    "byproducts",
    "outcome",
}


def expand_compact(package):
    result = deepcopy(package)
    groups = result.get("tasks")
    if not isinstance(groups, list):
        return result
    for group in groups:
        if not isinstance(group, dict):
            continue
        defaults = group.pop("defaults", {})
        if not isinstance(defaults, dict):
            raise ValueError("defaults 必须是对象")
        extra = set(defaults) - COMMON_FIELDS - {"components", "evidence"}
        if extra:
            raise ValueError("公共条件不支持这些字段：" + ", ".join(sorted(extra)))
        for field, value in defaults.items():
            if field != "components" and (
                not isinstance(value, str) or len(value) > 8000
            ):
                raise ValueError("公共字段 " + field + " 须为不超过8000字符的字符串")
        if "components" in defaults and not isinstance(defaults["components"], list):
            raise ValueError("公共 components 必须是数组")
        records = group.get("records")
        if not isinstance(records, list):
            continue
        expanded = []
        for row in records:
            if not isinstance(row, dict):
                expanded.append(row)
                continue
            row = deepcopy(row)
            overrides = row.pop("component_overrides", {})
            if not isinstance(overrides, dict) or set(overrides) - ROLES:
                raise ValueError("component_overrides 必须按有效分子角色填写")
            if overrides and "components" in row:
                raise ValueError(
                    "同一条反应不能同时使用 components 和 component_overrides"
                )
            merged = {**deepcopy(defaults), **row}
            if overrides:
                molecules = merged.get("components", [])
                if not isinstance(molecules, list) or any(
                    not isinstance(c, dict) for c in molecules
                ):
                    raise ValueError("公共 components 格式错误")
                for role, replacements in overrides.items():
                    if not isinstance(replacements, list):
                        raise ValueError(role + " 替换项须为数组，删除用 []")
                    resolved = []
                    for c in replacements:
                        if not isinstance(c, dict):
                            raise ValueError("分子替换项必须是对象")
                        if "role" in c and c["role"] != role:
                            raise ValueError("分子角色与替换角色不一致")
                        resolved.append({**c, "role": role})
                    molecules = [
                        c for c in molecules if c.get("role") != role
                    ] + resolved
                merged["components"] = molecules
            common_evidence = defaults.get("evidence", "")
            row_evidence = row.get("evidence", "")
            if common_evidence and row_evidence:
                if not isinstance(common_evidence, str) or not isinstance(
                    row_evidence, str
                ):
                    raise ValueError("evidence 必须是字符串")
                merged["evidence"] = common_evidence + "\n本条：" + row_evidence
            expanded.append(merged)
        group["records"] = expanded
    return result


def validate(package, pages, document_doi, pdf_hash):
    if not isinstance(package, dict) or package.get("schema") != "photochem-prefill-v1":
        raise ValueError(
            "请上传整理后的 photochem-prefill-v1 JSON；模型原始输出不能直接作为预填包"
        )
    original = package
    package = expand_compact(package)
    document = package.get("document")
    if not isinstance(document, dict):
        raise ValueError("预填包缺少 document")
    expected = document.get("pdf_sha256")
    if not isinstance(expected, str) or expected.lower() != pdf_hash:
        raise ValueError("JSON 中的 pdf_sha256 与上传 PDF 不一致，不能关联到此文献")
    if (
        document.get("doi")
        and document_doi
        and doi(document["doi"]) != doi(document_doi)
    ):
        raise ValueError("JSON DOI 与文献 DOI 不一致")
    groups = package.get("tasks")
    if not isinstance(groups, list) or not groups or len(groups) > 300:
        raise ValueError("tasks 需要 1–300 个图表组")
    seen = set()
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("任务组必须是对象")
        loc = anchor(group.get("locator", ""))
        page = group.get("page")
        if type(page) is not int or not 1 <= page <= pages:
            raise ValueError(loc + " 的 PDF 页码无效")
        key = (loc, page)
        if key in seen:
            raise ValueError("重复图表组：" + loc)
        seen.add(key)
        records = group.get("records")
        if not isinstance(records, list) or not records or len(records) > 500:
            raise ValueError(loc + " 的 records 应有 1–500 条反应")
        labels = set()
        for row in records:
            if not isinstance(row, dict):
                raise ValueError("反应必须是对象")
            extra = set(row) - FIELDS - {"entry_label", "components", "evidence"}
            if extra:
                raise ValueError("不支持的反应字段：" + ", ".join(sorted(extra)))
            label = row.get("entry_label")
            if (
                not isinstance(label, str)
                or not label.strip()
                or label.strip() in labels
            ):
                raise ValueError(loc + " 反应编号为空或重复")
            labels.add(label.strip())
            if not isinstance(row.get("evidence"), str) or not row["evidence"].strip():
                raise ValueError(loc + " / " + label + " 缺少原文依据 evidence")
            for field in FIELDS | {"entry_label", "evidence"}:
                if field in row and (
                    not isinstance(row[field], str) or len(row[field]) > 8000
                ):
                    raise ValueError(
                        field + " 应为不超过8000字符的字符串；未确认请用空字符串"
                    )
            components = row.get("components", [])
            if not isinstance(components, list) or len(components) > 100:
                raise ValueError("components 无效")
            for component in components:
                if (
                    not isinstance(component, dict)
                    or component.get("role") not in ROLES
                ):
                    raise ValueError("分子角色无效")
                if set(component) - {
                    "role",
                    "label",
                    "smiles",
                    "amount",
                    "ratio",
                    "correction_note",
                }:
                    raise ValueError("分子包含不支持的字段")
                if not all(
                    isinstance(v, str) and len(v) <= 8000 for v in component.values()
                ):
                    raise ValueError("分子字段须为字符串")
    original.clear()
    original.update(package)
    return original
