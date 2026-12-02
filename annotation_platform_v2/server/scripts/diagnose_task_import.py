"""Read uploaded PDF/MD files only; never open or modify the database."""

import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fitz
import import_tasks as parser


def inspect_document(pdf_path, md_path):
    result = {"document_id": pdf_path.parent.name}
    try:
        md = md_path.read_text(encoding="utf-8-sig")
        hints = parser.caption_hints(md)
        result["markdown_captions"] = [f"{kind} {number}" for kind, number in hints]
        with fitz.open(pdf_path) as pdf:
            result["pages"] = len(pdf)
            result["pdf_captions"] = []
            result["heading_line_samples"] = []
            for page_number, page in enumerate(pdf, 1):
                for text, box, match in parser.caption_lines(page, hints):
                    result["pdf_captions"].append(
                        {"page": page_number, "text": text, "bbox": list(box)}
                    )
                samples = []
                for text, box in parser.pdf_caption_rows(page):
                    if parser.HEADING.match(text) and text not in samples:
                        samples.append(text)
                result["heading_line_samples"].append(
                    {"page": page_number, "lines": samples[:30]}
                )
            tasks = parser.candidates(md, pdf)
            result["candidate_count"] = len(tasks)
            result["candidates"] = [
                {
                    "locator": t["locator"],
                    "page": t["page"],
                    "prefilled_records": len(t.get("records", [])),
                    "crop": t.get("crop"),
                }
                for t in tasks
            ]
            result["note"] = (
                "仅验证文件识别；不代表数据库新增任务数。未传入分子卡，不核验结构。"
            )
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--all", action="store_true", help="检查 UPLOAD_DIR 下全部已上传文献"
    )
    cli.add_argument("--pdf", type=Path)
    cli.add_argument("--md", type=Path)
    cli.add_argument("--output", type=Path, default=Path("result/task_import_v16.json"))
    args = cli.parse_args()
    if args.all and (args.pdf or args.md):
        cli.error("--all 和 --pdf/--md 不能同时使用")
    if args.all:
        root = Path(os.environ.get("UPLOAD_DIR", "uploads")).resolve()
        pairs = [
            (p, p.with_name("source.md")) for p in sorted(root.glob("*/source.pdf"))
        ]
    elif args.pdf and args.md:
        pairs = [(args.pdf, args.md)]
    else:
        cli.error("使用 --all，或同时指定 --pdf 和 --md")
    report = {
        "parser_version": getattr(parser, "PARSER_VERSION", "unknown"),
        "parser_file": str(Path(parser.__file__).resolve()),
        "documents": [inspect_document(p, m) for p, m in pairs],
        "database_modified": False,
    }
    if not pairs:
        report["warning"] = (
            "未找到文献文件；请在项目目录执行并加载 platform.env 中的 UPLOAD_DIR。"
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Parser: {report['parser_version']}")
    print(f"Module: {report['parser_file']}")
    for document in report["documents"]:
        print(
            f"{document['document_id']}: {document.get('candidate_count', 'ERROR')} 个候选任务"
        )
    print(f"诊断已保存：{args.output}；未修改数据库。")


if __name__ == "__main__":
    main()
