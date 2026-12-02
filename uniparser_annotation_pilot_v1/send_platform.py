"""Send an existing extraction package. No UniParser or LLM charges."""

import argparse, getpass, json, os, zipfile, re
from pathlib import Path
from contextlib import ExitStack
from copy import deepcopy
from anchor_guard import validate_upload


def fill_result_fields(data):
    """Normalize UI enums without inventing measurement methods or numerical yields."""
    methods = {
        "isolated": "分离产率",
        "isolated yield": "分离产率",
        "nmr": "NMR产率",
        "nmr yield": "NMR产率",
        "gc": "GC产率",
        "gc yield": "GC产率",
        "hplc": "HPLC产率",
        "hplc yield": "HPLC产率",
        "lc-ms": "LC-MS估算",
        "conversion": "转化率（不能视为产率）",
    }
    valid_methods = set(methods.values()) | {"其他 / 见备注", "未报告"}
    valid_status = {
        "measured",
        "zero",
        "trace",
        "less_than",
        "not_detected",
        "not_reported",
    }
    for group in data.get("tasks", []):
        defaults = group.get("defaults", {})
        for row in group.get("records", []):

            def note(message):
                row["notes"] = "；".join(filter(None, [row.get("notes", ""), message]))

            raw = str(
                row.get("yield_type", defaults.get("yield_type", "")) or ""
            ).strip()
            method = methods.get(raw.lower(), raw)
            if method not in valid_methods:
                if raw:
                    note("原产率测量类型：" + raw + "；请核对。")
                else:
                    note(
                        "提取结果未明确产率测量方法，请核对原文及图表脚注；未报告为预填占位。"
                    )
                method = "其他 / 见备注" if raw else "未报告"
            row["yield_type"] = method
            y = str(
                row.get("yield", "") if row.get("yield") is not None else ""
            ).strip()
            status = str(row.get("outcome", "") or "").strip()
            if status not in valid_status:
                low = y.lower()
                if re.fullmatch(r"(?:\d+(?:\.\d*)?|\.\d+)\s*%?", y):
                    status = "zero" if float(y.rstrip("%").strip()) == 0 else "measured"
                elif low in ("trace", "traces", "痕量"):
                    status = "trace"
                elif low in ("nd", "n.d.", "not detected", "未检出"):
                    status = "not_detected"
                elif re.fullmatch(r"<\s*\d+(?:\.\d+)?\s*%?", y):
                    status = "less_than"
                else:
                    status = "not_reported"
                    note("结果状态未能从提取值确定，请核对；未报告为预填占位。")
                row["outcome"] = status
            if y and status in {"trace", "not_detected", "less_than"}:
                note("原产率限定值：" + y)
                row["yield"] = ""


def prepare_upload(source):
    """Adapt transport roles only; preserve original extraction and all chemistry."""
    data = json.loads(source.read_text(encoding="utf-8"))
    allowed = {"reactant", "product", "catalyst", "ligand", "reagent", "byproduct"}
    changes = []
    anchor_changes = []
    # Explicit text supplements attach to a unique primary anchor, not a new page task.
    original_tasks = data.get("tasks", [])
    primary = {}
    pattern = r"(Table|Scheme|Fig(?:ure)?)\.?\s*(\d+[a-z]?)(?:\s+(entry\s+\d+[a-z]?\s*\(text\s+p\.\s*\d+\)|\(p\.?\s*\d+\s+(?:scale-up|text)(?:[^()]*)\)))?"

    def parse(group):
        raw = str(group.get("locator", "")).strip()
        page_match = re.fullmatch(r"Page\s+(\d+)\s+text", raw, re.I)
        if page_match:
            if int(page_match[1]) != group.get("page"):
                raise ValueError("正文定位与PDF页码不一致；未发送")
            return f"Page {int(page_match[1])} text", None
        m = re.fullmatch(pattern, raw, re.I)
        if not m:
            raise ValueError(f"无法规范化图表编号：{group.get('locator')!r}；未发送")
        return ("Figure" if m[1].lower().startswith("fig") else m[1].title()) + " " + m[
            2
        ].lower(), m[3]

    for group in original_tasks:
        key, supplement = parse(group)
        if not supplement:
            primary.setdefault(key, []).append(group)
    merged = []
    for group in original_tasks:
        key, supplement = parse(group)
        if not supplement:
            continue
        targets = primary.get(key, [])
        if len(targets) != 1:
            raise ValueError(f"{key}正文补充无法对应唯一主图表；未发送，请人工核对")
        target = targets[0]
        # Materialize each group's defaults so merging never borrows other conditions.
        for owner in (target, group):
            defaults = owner.pop("defaults", {})
            owner["records"] = [
                dict(deepcopy(defaults), **row) for row in owner.get("records", [])
            ]
        labels = {str(r.get("entry_label", "")) for r in target["records"]}
        for row in group["records"]:
            original_label = str(row.get("entry_label", "补充"))
            label = original_label
            number = 1
            while label in labels:
                label = f"{original_label} (text supplement {number})"
                number += 1
            row["entry_label"] = label
            labels.add(label)
            note = row.get("notes", "")
            row["notes"] = (
                (note + "；" if note else "")
                + f"正文补充来源：{group.get('locator')}，PDF第{group.get('page')}页，原条目标识{original_label}；仅合并任务，须人工确认是否为独立条件或重复记录。"
            )
            target["records"].append(row)
        merged.append(
            {
                "from": group.get("locator"),
                "source_page": group.get("page"),
                "to": key,
                "task_page": target.get("page"),
                "records": len(group["records"]),
            }
        )
    data["tasks"] = [g for g in original_tasks if not parse(g)[1]]
    seen = set()
    for group in data.get("tasks", []):
        original = str(group.get("locator", "")).strip()
        normalized, _ = parse(group)
        key = (normalized, group.get("page"))
        if key in seen:
            raise ValueError(
                f"上传前检查：规范化后图表组重复 {key}，请先核对合并；未发送。"
            )
        seen.add(key)
        if normalized != original:
            group["locator"] = normalized
            for row in group.get("records", []):
                note = row.get("notes", "")
                row["notes"] = (
                    (note + "；" if note else "")
                    + "原提取定位："
                    + original
                    + "；正文补充记录，请核对是否与表内条目重复。"
                )
            anchor_changes.append(
                {"from": original, "to": normalized, "page": group.get("page")}
            )
        rows = [group.get("defaults", {})] + group.get("records", [])
        for row in rows:
            for component in row.get("components", []):
                role = component.get("role")
                location = f"{group.get('locator')} / {row.get('entry_label','公共条件')} / {component.get('label','')}"
                aliases = {
                    "base": "reagent",
                    "photocatalyst": "catalyst",
                    "photosensitizer": "catalyst",
                    "nickel catalyst": "catalyst",
                    "copper catalyst": "catalyst",
                    "palladium catalyst": "catalyst",
                    "metal catalyst": "catalyst",
                    "photoredox catalyst": "catalyst",
                    "co-catalyst": "catalyst",
                    "cocatalyst": "catalyst",
                    "reactant/solvent": "reactant",
                    "substrate/solvent": "reactant",
                    "substrate": "reactant",
                    "starting material": "reactant",
                    "additive": "reagent",
                }
                raw_role = role
                role = re.sub(r"\s+", " ", str(role or "").strip().lower())
                role = re.sub(r"\s*/\s*", "/", role)
                if role in allowed and role != raw_role:
                    aliases[role] = role
                if role in aliases:
                    component["role"] = aliases[role]
                    note = component.get("correction_note", "")
                    component["correction_note"] = (
                        note + "；" if note else ""
                    ) + f"原提取角色：{raw_role}；仅适配平台角色，结构未修改。"
                    changes.append(
                        {"location": location, "from": raw_role, "to": aliases[role]}
                    )
                    if "/" in role:
                        row["notes"] = "；".join(
                            filter(
                                None,
                                [
                                    row.get("notes", ""),
                                    f"{component.get('label','')} 原角色为 {raw_role}，兼作溶剂；请核对溶剂栏，未自动推断用量。",
                                ],
                            )
                        )
                elif role not in allowed:
                    raise ValueError(
                        f"上传前检查：{location} 的角色 {role!r} 不受支持；未发送，请核对。"
                    )
    fill_result_fields(data)
    output = source.with_name("prefill_upload.json")
    output.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    source.with_name("role_compatibility_report.json").write_text(
        json.dumps(
            {
                "source": source.name,
                "upload": output.name,
                "changed_components": len(changes),
                "changes": changes,
                "anchor_changes": anchor_changes,
                "merged_supplements": merged,
                "note": "原prefill.json保留；未改变SMILES、反应条件或条目数量；结果状态与测量类型已适配，限定产率移入备注；不代表化学审核通过。",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"上传角色适配：{len(changes)} 个角色名称兼容转换；原结果保留。", flush=True)
    print(f"图表编号适配：{len(anchor_changes)} 处；正文定位保留在备注中。", flush=True)
    print(
        f'正文补充合并：{len(merged)} 组；最终 {len(data["tasks"])} 个任务，保留全部候选记录。',
        flush=True,
    )
    return output


def main():
    import requests

    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--package", type=Path, required=True, help="export_platform.py 输出目录"
    )
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--name", default="管理员")
    ap.add_argument("--outputs", type=Path, default=Path("outputs"))
    a = ap.parse_args()
    paths = {
        "pdf": a.package / "source.pdf",
        "md": a.package / "source.md",
        "prefill": a.package / "prefill.json",
        "formatted": a.outputs / "formatted.json",
        "raw": a.outputs / "raw.json",
    }
    for p in paths.values():
        if not p.is_file():
            raise SystemExit("文件不存在：" + str(p))
    task = json.loads((a.outputs / "task.json").read_text())
    import hashlib

    if task.get("sha256") != hashlib.sha256(paths["pdf"].read_bytes()).hexdigest():
        raise SystemExit("outputs 与 PDF 不属于同一篇，未发送")
    validate_upload(
        json.loads(paths["prefill"].read_text()),
        json.loads(paths["formatted"].read_text()),
    )
    paths["prefill"] = prepare_upload(paths["prefill"])
    password = os.environ.get("PLATFORM_ADMIN_PASSWORD") or getpass.getpass(
        "标注平台管理员密码："
    )
    s = requests.Session()

    def response(r):
        if not r.ok:
            raise RuntimeError(f"HTTP {r.status_code}: " + r.text[:1000])
        return r.json()

    login = response(
        s.post(
            a.url.rstrip("/") + "/api/login",
            json={"role": "admin", "name": a.name, "password": password},
            timeout=30,
        )
    )
    s.headers["X-CSRF-Token"] = login["csrf"]
    # Local HTTP supports a platform configured with Secure cookies behind HTTPS.
    # Only relax the local client's cookie flag for loopback; never for remote HTTP.
    from urllib.parse import urlparse

    if urlparse(a.url).hostname in ("127.0.0.1", "localhost"):
        for cookie in s.cookies:
            cookie.secure = False
    with ExitStack() as stack:
        files = {
            k: (p.name, stack.enter_context(p.open("rb"))) for k, p in paths.items()
        }
        result = response(
            s.post(
                a.url.rstrip("/") + "/api/automation/import",
                files=files,
                timeout=(30, 300),
            )
        )
    (a.package / "automation_report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2)
    )
    with zipfile.ZipFile(
        str(a.package) + "_automation.zip", "w", zipfile.ZIP_DEFLATED
    ) as z:
        for name in (
            "automation_report.json",
            "handoff_report.json",
            "role_compatibility_report.json",
            "prefill_upload.json",
        ):
            if (a.package / name).exists():
                z.write(a.package / name, name)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print("检查包：", str(a.package) + "_automation.zip")


if __name__ == "__main__":
    main()
