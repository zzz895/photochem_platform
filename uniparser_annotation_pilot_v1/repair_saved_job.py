"""Run with web service stopped. No API requests; queue handoff only after validation."""

import argparse, json, shutil, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", required=True, help="web_jobs作业ID或唯一前缀")
    a = ap.parse_args()
    if not a.job or any(c not in "0123456789abcdef" for c in a.job):
        raise SystemExit("作业ID应为PDF哈希前缀")
    matches = [
        p for p in (ROOT / "web_jobs").glob(a.job + "*") if (p / "ui.json").is_file()
    ]
    if len(matches) != 1:
        raise SystemExit("匹配作业不是唯一一个：" + str(len(matches)))
    job = matches[0]
    ui = json.loads((job / "ui.json").read_text())
    if ui.get("status") != "failed" or ui.get("stage") != 2:
        raise SystemExit("仅修复LLM步骤失败作业；不改动已提交/审核/删除作业")
    plan = job / "review/plan.json"
    backup = job / ("evidence_fix_backup_" + str(time.time_ns()))
    backup.mkdir()
    for src in (job / "ui.json", plan):
        shutil.copy2(src, backup / src.name)
    for name in (
        "anchor_guard.py",
        "organize.py",
        "organize_tasks.py",
        "recover_evidence.py",
    ):
        src = job / name
        if src.exists():
            shutil.copy2(src, backup / name)
        shutil.copy2(ROOT / name, src)
    subprocess.run(
        [
            sys.executable,
            str(job / "organize_tasks.py"),
            "--run-dir",
            str(job / "review"),
            "--revalidate-only",
        ],
        cwd=job,
        check=True,
    )
    ui.update(stage=3, status="queued", retry_llm=False, error="", next_poll=0)
    temp = job / "ui.json.tmp"
    temp.write_text(json.dumps(ui, ensure_ascii=False, indent=2))
    temp.replace(job / "ui.json")
    print("离线修复完成，模型调用0次。重启原网页服务后从发送标注平台继续。")


if __name__ == "__main__":
    main()
