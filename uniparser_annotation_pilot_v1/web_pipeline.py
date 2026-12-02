"""Single-process UI with isolated per-paper workspaces and serial stage workers."""

import os, json, secrets, hashlib, shutil, subprocess, sys, threading, time, random, fcntl, zipfile, io
from pathlib import Path
from flask import Flask, request, session, jsonify, send_file, render_template

ROOT = Path(__file__).resolve().parent
STORE = ROOT / "web_jobs"
STORE.mkdir(exist_ok=True)
LOCK = threading.RLock()
STAGES = [
    "UniParser 提取",
    "Markdown 分块",
    "LLM 整理",
    "发送标注平台",
    "标注审核与向量化",
    "检索验证",
]
app = Flask(__name__)
app.secret_key = secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_NAME="photochem_workflow_session",
    MAX_CONTENT_LENGTH=500 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)
TOKEN = os.environ.get("WORKFLOW_UI_PASSWORD", "")

for required in (
    "pilot.py",
    "organize_tasks.py",
    "organize.py",
    "scaffold_candidates.py",
    "compact_format.py",
    "export_platform.py",
    "send_platform.py",
    "workflow.py",
):
    if not (ROOT / required).exists():
        raise SystemExit(
            "缺少 " + required + "；请覆盖到原 v1 目录，不要单独运行补丁目录"
        )


def read(p):
    return json.loads(p.read_text())


def save(p, d):
    t = p.with_suffix(".tmp")
    t.write_text(json.dumps(d, ensure_ascii=False, indent=2))
    t.replace(p)


def alljobs():
    with LOCK:
        return [read(p) for p in sorted(STORE.glob("*/ui.json"))]


def update(j, **kw):
    with LOCK:
        p = STORE / j / "ui.json"
        d = read(p)
        d.update(kw)
        save(p, d)


def state(j):
    return read(STORE / j / "ui.json")


def cmd(j, *args):
    folder = STORE / j
    with (folder / "process.log").open("a") as log:
        r = subprocess.run(
            [sys.executable, *map(str, args)],
            cwd=folder,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
        )
    if r.returncode:
        raise RuntimeError("脚本执行失败，请下载诊断包查看 process.log")


def stages(j, i):
    f = STORE / j
    if i == 0:
        if not (f / "outputs/task.json").exists():
            cmd(j, "pilot.py", "submit", "--pdf", f / "source.pdf")
        cmd(j, "pilot.py", "fetch", "--wait", "1800")
        if not (f / "outputs/document.md").exists():
            raise RuntimeError("提取尚未完成或失败；恢复将查询原任务，不重新提交")
    elif i == 1:
        text = (f / "outputs/document.md").read_text()
        chunks = []
        for start in range(0, len(text), 1200):
            chunks.append(
                {"id": f"{j}-{len(chunks)+1}", "text": text[start : start + 1400]}
            )
        save(f / "md_chunks.json", chunks)
    elif i == 2:
        args = [
            "organize_tasks.py",
            "--run-dir",
            f / "review",
            "--model",
            os.getenv("LLM_MODEL", "deepseek-v4.1-flash"),
        ]
        if state(j).get("retry_llm"):
            args.append("--retry-failed")
        cmd(j, *args)
    elif i == 3:
        wf = f / "workflow_jobs/web"
        wf.mkdir(parents=True, exist_ok=True)
        if not (wf / "state.json").exists():
            save(
                wf / "state.json",
                {
                    "pdf": str(f / "source.pdf"),
                    "sha256": j,
                    "review": str(f / "review"),
                    "status": "handoff_pending",
                },
            )
        cmd(
            j,
            "workflow.py",
            "run",
            "--job",
            "web",
            "--url",
            os.getenv("PLATFORM_URL", "http://127.0.0.1:8000"),
            "--name",
            os.getenv("PLATFORM_ADMIN_NAME", "管理员"),
            "--handoff-only",
        )
    elif i == 4:
        cmd(
            j,
            "workflow.py",
            "watch",
            "--job",
            "web",
            "--url",
            os.getenv("PLATFORM_URL", "http://127.0.0.1:8000"),
            "--name",
            os.getenv("PLATFORM_ADMIN_NAME", "管理员"),
            "--once",
        )
        s = read(f / "workflow_jobs/web/state.json")
        update(j, platform=s)
        if s["status"] in ("deleted", "withdrawn"):
            raise RuntimeError("平台文献或入库已删除；已停止自动恢复")
        if s["status"] == "vector_failed":
            raise RuntimeError(
                s.get("vector_error") or "向量处理失败，请检查 bcb3 worker"
            )
        if s["status"] == "vector_ready":
            return True
        return False
    else:
        from database_catalog import platform_search_ready

        s = read(f / "workflow_jobs/web/state.json")
        if not platform_search_ready(s["document_id"]):
            raise RuntimeError(
                "当前文献版本未通过检索索引检查；修复索引后重试此步骤，不会重复提取或向量化"
            )
    return True


def worker(i):
    while True:
        chosen = None
        with LOCK:
            for d in alljobs():
                if (
                    d["stage"] == i
                    and d["status"] == "queued"
                    and d.get("next_poll", 0) <= time.time()
                ):
                    chosen = d["id"]
                    update(chosen, status="running")
                    break
        if not chosen:
            time.sleep(2)
            continue
        try:
            done = stages(chosen, i)
            update(
                chosen,
                stage=i + 1 if done else i,
                status="done" if done and i == 5 else "queued",
                error="",
                next_poll=time.time() + 15 if not done else 0,
            )
        except Exception as e:
            update(chosen, status="failed", error=str(e))
        time.sleep(random.uniform(5, 10))


@app.before_request
def auth():
    if not TOKEN:
        session["ok"] = True
        if not session.get("csrf"):
            session["csrf"] = secrets.token_hex(24)
    if request.endpoint in ("login", "index", "static"):
        return
    if not session.get("ok"):
        return jsonify(error="请登录"), 401
    if request.method == "POST" and request.headers.get("X-CSRF-Token") != session.get(
        "csrf"
    ):
        return jsonify(error="请刷新页面后重试"), 403


@app.get("/")
def index():
    return render_template("pipeline.html")


@app.post("/login")
def login():
    if not secrets.compare_digest(
        (request.get_json() or {}).get("password", ""), TOKEN
    ):
        return jsonify(error="密码错误"), 403
    session["ok"] = True
    session["csrf"] = secrets.token_hex(24)
    return jsonify(csrf=session["csrf"])


@app.get("/api/database")
def database():
    try:
        from database_catalog import catalog

        return jsonify(catalog())
    except Exception:
        app.logger.exception("Database catalog unavailable")
        return (
            jsonify(
                error="数据库连接或权限未配置，请检查服务端日志；未把未入库作业计入数量"
            ),
            503,
        )


@app.get("/api/jobs")
def jobs():
    items = alljobs()
    for d in items:
        f = STORE / d["id"] / "workflow_jobs/web/state.json"
        if f.exists():
            d["platform"] = read(f)
    return jsonify(
        jobs=items,
        stages=STAGES,
        csrf=session["csrf"],
        platform_url=os.getenv("PLATFORM_PUBLIC_URL", ""),
    )


@app.post("/api/upload")
def upload():
    files = request.files.getlist("pdfs")
    result = []
    if not files:
        return jsonify(error="请选择 PDF"), 400
    with LOCK:
        for file in files:
            raw = file.read()
            if not raw.startswith(b"%PDF-"):
                return jsonify(error=f"{file.filename} 不是 PDF"), 400
            j = hashlib.sha256(raw).hexdigest()
            f = STORE / j
            if (f / "ui.json").exists():
                result.append({"id": j, "existing": True})
                continue
            f.mkdir(exist_ok=True)
            for p in ROOT.glob("*.py"):
                shutil.copy2(p, f / p.name)
            (f / "source.pdf").write_bytes(raw)
            # Reuse current single-paper extraction only after exact PDF hash match.
            old = ROOT / "outputs/task.json"
            if old.exists() and read(old).get("sha256") == j:
                shutil.copytree(ROOT / "outputs", f / "outputs", dirs_exist_ok=True)
            archived = sorted((STORE / "record_archive").glob(j + "_*"), reverse=True)
            for cached in archived:
                if (cached / "outputs/document.md").exists():
                    shutil.copytree(
                        cached / "outputs", f / "outputs", dirs_exist_ok=True
                    )
                    break
            save(
                f / "ui.json",
                {
                    "id": j,
                    "title": Path(file.filename).name,
                    "stage": 0,
                    "status": "queued",
                    "error": "",
                    "created": time.time(),
                },
            )
            result.append({"id": j, "existing": False})
    return jsonify(items=result)


@app.post("/api/jobs/<j>/resume")
def resume(j):
    if len(j) != 64 or any(c not in "0123456789abcdef" for c in j):
        return jsonify(error="无效编号"), 400
    with LOCK:
        d = state(j)
        if d["status"] != "failed":
            return jsonify(error="只能恢复失败或中断作业"), 409
        if d.get("platform", {}).get("status") in ("deleted", "withdrawn"):
            return jsonify(error="已删除的作业不能恢复"), 409
        if d["stage"] == 2 and not (request.get_json() or {}).get("retry_llm"):
            return jsonify(error="请确认重试失败 LLM 子任务，可能再次计费"), 400
        # Refresh code only; preserve cached extraction, review, package and checkpoints.
        for p in ROOT.glob("*.py"):
            shutil.copy2(p, STORE / j / p.name)
        update(j, status="queued", retry_llm=d["stage"] == 2, error="")
    return jsonify(ok=True)


@app.post("/api/jobs/<j>/remove-record")
def remove_record(j):
    if len(j) != 64 or any(c not in "0123456789abcdef" for c in j):
        return jsonify(error="无效编号"), 400
    with LOCK:
        f = STORE / j
        if not (f / "ui.json").exists():
            return jsonify(error="流程记录不存在"), 404
        d = read(f / "ui.json")
        if d["status"] == "running":
            return (
                jsonify(error="此步骤正在执行，请等待完成或失败后再删除流程记录"),
                409,
            )
        archive = STORE / "record_archive"
        archive.mkdir(exist_ok=True)
        # Remove from scheduler atomically; retain diagnostics/extraction for recovery.
        f.rename(archive / (j + "_" + str(time.time_ns())))
    return jsonify(ok=True)


@app.get("/api/jobs/<j>/bundle")
def bundle(j):
    if len(j) != 64 or any(c not in "0123456789abcdef" for c in j):
        return "", 404
    f = STORE / j
    if not f.exists():
        return "", 404
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for p in f.rglob("*"):
            if p.is_file() and p.suffix not in (".py", ".pyc") and p.name != "lock":
                z.write(p, p.relative_to(f))
    b.seek(0)
    return send_file(b, as_attachment=True, download_name=j[:12] + "_review.zip")


from catalog_v2_web import install as install_catalog_v2

install_catalog_v2(globals())

if __name__ == "__main__":
    lock = (STORE / "server.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with LOCK:
        for d in alljobs():
            if d["status"] == "done" and d["stage"] == 5:
                update(d["id"], stage=6)
            if d["status"] == "running":
                update(
                    d["id"], status="failed", error="服务曾中断，请恢复；成功步骤保留"
                )
    for i in range(6):
        threading.Thread(target=worker, args=(i,), daemon=True).start()
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("WORKFLOW_UI_PORT", "8010")),
        threaded=True,
        use_reloader=False,
    )
