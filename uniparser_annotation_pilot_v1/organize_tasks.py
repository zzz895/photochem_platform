"""Serial, resumable page/source-range drafts; no automatic paid retries."""

import argparse, fcntl, getpass, hashlib, json, os, subprocess, sys, time, zipfile
from pathlib import Path
from anchor_guard import inventory, POLICY

ROOT = Path(__file__).resolve().parent


def read(p):
    return json.loads(p.read_text())


def save(p, x):
    t = p.with_suffix(p.suffix + ".tmp")
    t.write_text(json.dumps(x, ensure_ascii=False, indent=2))
    t.replace(p)


def pack(run):
    with zipfile.ZipFile(str(run) + ".zip", "w", zipfile.ZIP_DEFLATED) as z:
        for p in run.iterdir():
            if p.is_file():
                z.write(p, p.name)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--model", default=os.getenv("LLM_MODEL", "deepseek-v4.1-flash"))
    p.add_argument("--retry-failed", action="store_true")
    p.add_argument(
        "--revalidate-only",
        action="store_true",
        help="离线重验已保存响应，绝不调用模型",
    )
    p.add_argument("--prepare-only", action="store_true")
    p.add_argument(
        "--split-task",
        help="Split one failed task into two source ranges; preserves other successes",
    )
    p.add_argument("--gap", type=float, default=5)
    a = p.parse_args()
    run = a.run_dir.resolve()
    run.mkdir(parents=True, exist_ok=True)
    lock = (run / "task.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    from organize import unpack

    unpack()
    source = ROOT / "outputs/formatted.json"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    pdfhash = read(ROOT / "outputs/task.json").get("sha256")
    planfile = run / "plan.json"
    if planfile.exists():
        plan = read(planfile)
        if plan.get("policy") != POLICY:
            raise ValueError(
                "旧的按页计划不能复用。请删除流程记录后重新上传同一PDF，复用UniParser缓存重做LLM。"
            )
        if plan["source_sha256"] != digest or plan["pdf_sha256"] != pdfhash:
            raise ValueError("提取内容已改变，禁止混用旧任务，请使用新job")
    else:
        inv = inventory(read(source))
        save(run / "anchor_inventory.json", inv)
        if not inv["anchors"]:
            raise ValueError(
                "未识别到真实Table/Scheme标题；保留MD，不创建正文页任务。请核对提取结果。"
            )
        plan = {
            "policy": POLICY,
            "source_sha256": digest,
            "pdf_sha256": pdfhash,
            "tasks": [
                {
                    **anchor,
                    "id": anchor["locator"].lower().replace(" ", "_"),
                    "status": "pending",
                }
                for anchor in inv["anchors"]
            ],
        }
        save(planfile, plan)
    if a.split_task:
        t = next(x for x in plan["tasks"] if x["id"] == a.split_task)
        if t["status"] not in ("failed", "running"):
            raise ValueError("只拆分失败或中断任务")
        ids = t["primary_source_ids"]
        if len(ids) < 2:
            raise ValueError("已无法按对象细分；需人工检查该表格或调整模型预算")
        n = len(ids) // 2
        t["status"] = "superseded"
        for suffix, subset in [("a", ids[:n]), ("b", ids[n:])]:
            plan["tasks"].append(
                {
                    **t,
                    "id": t["id"] + "_" + suffix,
                    "primary_source_ids": subset,
                    "status": "pending",
                }
            )
        save(planfile, plan)
    print("任务清单：", planfile, flush=True)
    if a.prepare_only:
        return
    if a.revalidate_only:
        from recover_evidence import replay_plan

        replay_plan(run, plan, read(source))
        save(planfile, plan)
        missing = [
            t["id"] for t in plan["tasks"] if t["status"] not in ("done", "superseded")
        ]
        if missing:
            raise SystemExit("离线恢复未全部通过；不调用模型：" + ",".join(missing))
    env = os.environ.copy()
    pending = [t for t in plan["tasks"] if t["status"] not in ("done", "superseded")]
    if pending:
        env["LLM_API_KEY"] = env.get("LLM_API_KEY") or getpass.getpass(
            "模型 API Key（输入不显示）："
        )
        if not env["LLM_API_KEY"].strip():
            raise ValueError("API Key为空")
    attempted = 0
    for t in plan["tasks"]:
        if t["status"] in ("done", "superseded"):
            continue
        if t["status"] in ("running", "failed") and not a.retry_failed:
            print(t["id"], "上次失败/中断，保留不重试；其他任务继续", flush=True)
            continue
        if attempted:
            time.sleep(max(0, a.gap))
        attempt = run / (t["id"] + "_" + str(time.time_ns()))
        scope = run / (t["id"] + "_scope.json")
        save(scope, t)
        t.update(status="running", attempt=str(attempt))
        save(planfile, plan)
        print("整理：", t["id"], "（仅本范围，全文作上下文）", flush=True)
        attempted += 1
        try:
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "organize.py"),
                    "--table",
                    t["locator"],
                    "--scope-file",
                    str(scope),
                    "--model",
                    a.model,
                    "--run-dir",
                    str(attempt),
                ],
                env=env,
                check=True,
            )
            if not read(attempt / "generation_status.json").get("import_ready"):
                raise ValueError("任务未完成")
            t["status"] = "done"
        except (Exception, KeyboardInterrupt) as e:
            t["status"] = "failed"
            t["error"] = type(e).__name__
            save(planfile, plan)
            if isinstance(e, KeyboardInterrupt):
                raise
            print(t["id"], "失败，原响应已保留，继续其余任务", flush=True)
        save(planfile, plan)
    unfinished = [
        t["id"] for t in plan["tasks"] if t["status"] not in ("done", "superseded")
    ]
    if unfinished:
        pack(run)
        raise SystemExit(
            "未全部完成，暂不发送标注平台："
            + ",".join(unfinished)
            + "。用 --retry-failed 重试，或 --split-task 任务ID 拆小。"
        )
    coverage = []
    tasks = []
    audit = []
    warnings = []
    unresolved = []
    candidates = []
    seen = {}
    dups = []
    document = None
    for t in plan["tasks"]:
        if t["status"] != "done":
            continue
        d = Path(t["attempt"])
        pre = read(d / "prefill.json")
        document = pre["document"]
        count = sum(len(g.get("records", [])) for g in pre["tasks"])
        coverage.append(
            {
                "task_id": t["id"],
                "locator": t["locator"],
                "page": t["page"],
                "records": count,
                "status": "drafted" if count else "no_records_requires_review",
            }
        )
        notes = read(d / "review_notes.json")
        warnings.extend(notes.get("warnings", []))
        unresolved.extend(notes.get("unresolved", []))
        local_audit = read(d / "experiment_audit.json")
        candidates.extend(
            {"source_task": t["id"], "source_attempt": str(d), "report": x}
            for x in read(d / "scaffold_candidates.json")
        )
        for group in pre["tasks"]:
            for ri, rec in enumerate(group["records"]):
                # Only byte-equivalent records are removed; conflicts stay for review.
                key = json.dumps(
                    [group["locator"], group["page"], rec],
                    sort_keys=True,
                    ensure_ascii=False,
                )
                if key in seen:
                    dups.append(
                        {
                            "task": t["id"],
                            "same_as": seen[key],
                            "entry": rec["entry_label"],
                        }
                    )
                    continue
                seen[key] = t["id"]
                dest = next(
                    (
                        g
                        for g in tasks
                        if (g["locator"], g["page"])
                        == (group["locator"], group["page"])
                    ),
                    None,
                )
                if dest is None:
                    dest = {**group, "records": []}
                    tasks.append(dest)
                evidence = next(
                    (
                        x
                        for x in local_audit
                        if x["locator"] == group["locator"] and x["record_index"] == ri
                    ),
                    {},
                )
                audit.append(
                    {
                        **evidence,
                        "locator": dest["locator"],
                        "record_index": len(dest["records"]),
                        "source_task": t["id"],
                    }
                )
                dest["records"].append(rec)
    save(
        run / "anchor_coverage.json",
        {
            "policy": POLICY,
            "anchors": coverage,
            "empty_anchors": [x["locator"] for x in coverage if x["records"] == 0],
        },
    )
    warnings.extend(
        "图表未生成反应，需人工核对是否为背景/机理图或遗漏：" + x["locator"]
        for x in coverage
        if x["records"] == 0
    )
    if not tasks:
        raise ValueError("所有任务均无实验；请核对提取文件，不自动导入空文献")
    save(
        run / "prefill.json",
        {"schema": "photochem-prefill-v1", "document": document, "tasks": tasks},
    )
    save(run / "experiment_audit.json", audit)
    save(run / "scaffold_candidates.json", candidates)
    save(
        run / "review_notes.json",
        {
            "status": "needs_human_review",
            "warnings": warnings
            + [
                "仅整理真实Table/Scheme；无标题的跨页延续及正文独立实验需人工补充，完成不等于化学覆盖已验证。"
            ],
            "unresolved": unresolved,
            "records": sum(len(g["records"]) for g in tasks),
            "duplicates_removed": dups,
        },
    )
    (run / "document.md").write_bytes((ROOT / "outputs/document.md").read_bytes())
    save(
        run / "rag_source.json",
        {
            "document": document,
            "review_status": "unreviewed_extraction",
            "rag_indexed": False,
            "markdown": "document.md",
        },
    )
    save(
        run / "generation_status.json",
        {
            "import_ready": True,
            "review_status": "needs_human_review",
            "mode": "serial_scoped_tasks",
        },
    )
    pack(run)
    print("全部小任务完成，合并结果：", str(run) + ".zip", flush=True)


if __name__ == "__main__":
    main()
