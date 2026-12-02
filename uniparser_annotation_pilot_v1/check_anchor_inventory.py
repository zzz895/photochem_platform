"""Inspect cached papers without API calls or changing workflow state."""

import json
from pathlib import Path
from anchor_guard import inventory

root = Path(__file__).resolve().parent
for source in sorted((root / "web_jobs").glob("*/outputs/formatted.json")):
    folder = source.parent.parent
    ui = (
        json.loads((folder / "ui.json").read_text())
        if (folder / "ui.json").exists()
        else {}
    )
    report = inventory(json.loads(source.read_text()))
    (folder / "anchor_inventory_v26.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2)
    )
    print("\n文献：", ui.get("title", folder.name))
    for anchor in report["anchors"]:
        print(anchor["locator"], "PDF页", anchor["pages"])
    if not report["anchors"]:
        print("没有识别到Table/Scheme标题；不创建正文任务，需检查提取文件。")
    print("检查文件：", folder / "anchor_inventory_v26.json")
