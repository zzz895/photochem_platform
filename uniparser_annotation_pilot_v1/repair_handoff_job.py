"""Offline transport repair. Stop web server before use."""

import argparse, json, shutil, time, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", required=True)
    a = ap.parse_args()
    if not a.job or any(c not in "0123456789abcdef" for c in a.job):
        raise SystemExit("作业ID应为哈希前缀")
    jobs = [
        p for p in (ROOT / "web_jobs").glob(a.job + "*") if (p / "ui.json").is_file()
    ]
    if len(jobs) != 1:
        raise SystemExit("作业匹配数不为1")
    job = jobs[0]
    ui = json.loads((job / "ui.json").read_text())
    if ui.get("stage") != 3 or ui.get("status") != "failed":
        raise SystemExit("仅处理发送平台步骤失败的作业")
    package = job / "workflow_jobs/web/package"
    if (package / "automation_report.json").exists():
        raise SystemExit("存在发送成功报告，请先核对平台，不自动重发")
    backup = job / ("handoff_fix_backup_" + str(time.time_ns()))
    backup.mkdir()
    for p in (job / "ui.json", job / "send_platform.py"):
        if p.exists():
            shutil.copy2(p, backup / p.name)
    shutil.copy2(ROOT / "send_platform.py", job / "send_platform.py")
    sys.path.insert(0, str(job))
    from send_platform import prepare_upload
    from anchor_guard import validate_upload

    validate_upload(
        json.loads((package / "prefill.json").read_text()),
        json.loads((job / "outputs/formatted.json").read_text()),
    )
    prepare_upload(package / "prefill.json")
    ui.update(stage=3, status="queued", retry_llm=False, error="", next_poll=0)
    tmp = job / "ui.json.tmp"
    tmp.write_text(json.dumps(ui, ensure_ascii=False, indent=2))
    tmp.replace(job / "ui.json")
    print("上传前离线检查通过；未调用LLM、未发送网络请求。重启网页后继续发送标注平台。")


if __name__ == "__main__":
    main()
