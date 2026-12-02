"""Prepare an existing successful review ZIP for the annotation platform. No API calls."""

import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import zipfile


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--result", required=True, type=Path)
    ap.add_argument("--pdf", required=True, type=Path)
    ap.add_argument(
        "--platform", type=Path, help="Validate with the deployed platform prefill.py"
    )
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    with zipfile.ZipFile(a.result) as z:
        package = json.loads(z.read("prefill.json"))
        markdown = z.read("document.md")
        audit = json.loads(z.read("experiment_audit.json"))
        extras = {
            n: z.read(n)
            for n in (
                "review_notes.json",
                "scaffold_candidates.json",
                "experiment_audit.json",
            )
            if n in z.namelist()
        }
    digest = hashlib.sha256(a.pdf.read_bytes()).hexdigest()
    if package.get("document", {}).get("pdf_sha256") != digest:
        raise ValueError(
            "PDF 与预填包的 SHA256 不一致，未输出；请用最初提交的原文 PDF。"
        )
    changes = []
    for group in package["tasks"]:
        counts = Counter(r["entry_label"] for r in group["records"])
        used = set()
        for i, row in enumerate(group["records"]):
            old = row["entry_label"]
            if counts[old] > 1:
                evidence = next(
                    (
                        x
                        for x in audit
                        if x["locator"] == group["locator"] and x["record_index"] == i
                    ),
                    {},
                )
                variant = evidence.get("experiment_variant") or "独立实验"
                label = f"{old} · {variant}"
                suffix = 2
                while label in used or (label != old and label in counts):
                    label = f"{old} · {variant} · {suffix}"
                    suffix += 1
                row["entry_label"] = label
                changes.append(
                    {
                        "locator": group["locator"],
                        "index": i,
                        "original": old,
                        "label": label,
                    }
                )
            used.add(row["entry_label"])
    validation = "not_run: provide --platform to validate with deployed code"
    if a.platform:
        import pymupdf

        spec = importlib.util.spec_from_file_location(
            "platform_prefill", a.platform.resolve() / "prefill.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with pymupdf.open(a.pdf) as pdf:
            module.validate(
                deepcopy(package), len(pdf), package["document"].get("doi", ""), digest
            )
        validation = "passed_deployed_prefill_validator"
    out = a.out or Path("platform_packages") / datetime.now().strftime(
        "run_%Y%m%d_%H%M%S_%f"
    )
    out.mkdir(parents=True, exist_ok=False)
    shutil.copy2(a.pdf, out / "source.pdf")
    (out / "source.md").write_bytes(markdown)
    (out / "prefill.json").write_text(
        json.dumps(package, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for n, content in extras.items():
        (out / n).write_bytes(content)
    report = {
        "records": sum(len(g["records"]) for g in package["tasks"]),
        "groups": len(package["tasks"]),
        "label_changes": changes,
        "validation": validation,
        "review_status": "draft",
        "rag_indexed": False,
        "pdf_sha256": digest,
        "chemical_identity_verified": False,
    }
    (out / "handoff_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with zipfile.ZipFile(str(out) + ".zip", "w", zipfile.ZIP_DEFLATED) as z:
        for p in out.iterdir():
            z.write(p, p.name)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("平台上传文件：", out.resolve(), "\n结果包：", str(out.resolve()) + ".zip")


if __name__ == "__main__":
    main()
