"""One-paper full lifecycle smoke test. Reuses extraction; paid calls never auto-retry."""

import argparse, fcntl, getpass, hashlib, json, os, subprocess, sys, time
from pathlib import Path
import requests

ROOT = Path(__file__).resolve().parent


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["run", "watch", "status", "delete"])
    p.add_argument("--pdf", type=Path)
    p.add_argument("--model", default=os.getenv("LLM_MODEL", "deepseek-v4.1-flash"))
    p.add_argument("--url", default="http://127.0.0.1:8000")
    p.add_argument("--name", default="管理员")
    p.add_argument("--job", default="full4")
    p.add_argument(
        "--retry-llm", action="store_true", help="明确授权再次计费，保留旧结果"
    )
    p.add_argument("--handoff-only", action="store_true")
    p.add_argument("--once", action="store_true")
    a = p.parse_args()
    if not a.job.replace("-", "").replace("_", "").isalnum():
        p.error("job仅用字母数字下划线")
    os.chdir(ROOT)
    folder = ROOT / "workflow_jobs" / a.job
    folder.mkdir(parents=True, exist_ok=True)
    lock = (folder / "lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("此作业已有进程；请先停止原watch/run。")
    statefile = folder / "state.json"
    state = json.loads(statefile.read_text()) if statefile.exists() else {}

    def save(**kw):
        state.update(kw)
        tmp = folder / "state.tmp"
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2))
        tmp.replace(statefile)
        print(json.dumps(state, ensure_ascii=False), flush=True)

    def run(*args):
        subprocess.run([sys.executable, *map(str, args)], check=True)

    if a.action == "status":
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return
    if state.get("status") == "deleted":
        raise SystemExit("作业已删除，不会重新入库；重新测试请使用新 --job 名称。")
    if a.action == "run" and not state.get("document_id"):
        pdf = (a.pdf or Path(state.get("pdf", ""))).resolve()
        if not pdf.is_file():
            p.error("首次run需要 --pdf 原文路径")
        digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
        task = json.loads((ROOT / "outputs/task.json").read_text())
        if task.get("sha256") != digest:
            raise SystemExit("PDF与outputs不匹配，请勿混用不同文献。")
        if state.get("sha256") and state["sha256"] != digest:
            raise SystemExit("该job已绑定另一篇文献")
        save(pdf=str(pdf), sha256=digest)
        review = Path(state["review"]) if state.get("review") else None
        if not review or not (review / "prefill.json").exists():
            # v11 keeps successful per-page requests across restarts.
            if not review or not (review / "plan.json").exists():
                review = folder / ("split_review_" + str(time.time_ns()))
            save(status="llm_running", llm_started=True, review=str(review))
            args = [ROOT / "organize_tasks.py", "--model", a.model, "--run-dir", review]
            if a.retry_llm:
                args.append("--retry-failed")
            try:
                run(*args)
            except Exception:
                save(status="llm_failed_or_interrupted")
                raise
        if not Path(str(review) + ".zip").exists():
            raise SystemExit("缺少结果ZIP，先检查review目录，未重复请求模型。")
        package = folder / "package"
        if not (package / "handoff_report.json").exists():
            # Interrupted export is rebuildable; keep partial artifacts for inspection.
            if package.exists():
                package.rename(folder / ("partial_package_" + str(time.time_ns())))
            run(
                ROOT / "export_platform.py",
                "--result",
                str(review) + ".zip",
                "--pdf",
                pdf,
                "--out",
                package,
            )
        save(status="handoff_pending", package=str(package))
        report = package / "automation_report.json"
        if not report.exists():
            run(
                ROOT / "send_platform.py",
                "--package",
                package,
                "--url",
                a.url,
                "--name",
                a.name,
            )
        imported = json.loads(report.read_text())
        if imported.get("status") == "already_exists":
            raise SystemExit(
                "该PDF在平台已存在，不能确认是完整全文任务。保留人工数据未覆盖；请核对并删除旧测试文献，再用新 --job 重试（可先复用已有review ZIP手动发送）。"
            )
        save(document_id=imported["document_id"], status="awaiting_review")
    if a.handoff_only:
        return
    did = state.get("document_id")
    if not did:
        raise SystemExit("尚未发送到标注平台，请先run。")
    password = os.getenv("PLATFORM_ADMIN_PASSWORD") or getpass.getpass(
        "标注平台管理员密码（不保存）："
    )
    session = requests.Session()
    base = a.url.rstrip("/")

    def req(method, path, **kw):
        r = session.request(method, base + path, timeout=(20, 180), **kw)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r

    login = req(
        "POST",
        "/api/login",
        json={"role": "admin", "name": a.name, "password": password},
    ).json()
    session.headers["X-CSRF-Token"] = login["csrf"]
    from urllib.parse import urlparse

    if urlparse(base).hostname in ("127.0.0.1", "localhost"):
        for c in session.cookies:
            c.secure = False
    if a.action == "delete":
        save(status="delete_pending")
    while True:
        info = req("GET", f"/api/automation/documents/{did}/status")
        if info is None:
            save(status="deleted")
            return
        info = info.json()
        data = req("GET", "/api/rag/documents").json()
        published = next(
            (x for x in data["published"] if x["document_id"] == did), None
        )
        if state.get("status") == "delete_pending":
            if published:
                req(
                    "DELETE",
                    f"/api/rag/documents/{did}",
                    json={"version": published["version"]},
                )
            req("DELETE", f"/api/documents/{did}", json={"title": info["title"]})
            save(
                status="deleted",
                note="平台文献、标注及其RAG数据已删除；本地原PDF/提取结果保留",
            )
            return
        if published:
            status = published.get("vector_status", "unknown")
            save(
                status="vector_" + status,
                published=True,
                paper=published.get("paper"),
                vector_count=published.get("vector_count"),
                vector_error=published.get("vector_error"),
            )
            if status in ("ready", "failed"):
                return
        elif state.get("published"):
            save(status="withdrawn", note="入库已被移除，停止，不自动恢复")
            return
        elif info["ready_for_publish"]:
            # Server revalidates/locks approval state. Idempotent publication handles interrupted responses.
            r = req("POST", f"/api/documents/{did}/rag-publish", json={})
            if r is None:
                save(status="deleted")
                return
            (folder / "approved_rag.zip").write_bytes(r.content)
            save(status="vector_queued", published=True)
        else:
            save(status="awaiting_review", tasks=info["tasks"])
        if a.once:
            return
        time.sleep(15)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("已停止；使用相同job执行watch恢复，成功步骤不会重新请求。")
