"""Recover Table 1 from saved response; no API calls, approval or database writes."""

import argparse, importlib, json, shutil, sys, time
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", required=True)
    a = ap.parse_args()
    root = Path(__file__).resolve().parent
    job = (root / "web_jobs" / a.job).resolve()
    if job.parent != (root / "web_jobs").resolve():
        raise ValueError("invalid job")
    planfile = job / "review/plan.json"
    plan = json.loads(planfile.read_text())
    task = next(t for t in plan["tasks"] if t["id"] == "table_1")
    if task["status"] == "done":
        print("Table 1 already done; no changes.")
        return
    old = job / "review" / Path(task["attempt"]).name
    compact = json.loads((old / "compact_output.json").read_text())
    evidence = json.loads((old / "evidence.json").read_text())
    scope = json.loads((job / "review/table_1_scope.json").read_text())
    stamp = str(time.time_ns())
    guard = job / "anchor_guard.py"
    if guard.exists():
        shutil.copy2(guard, job / ("anchor_guard.before_v30_" + stamp + ".bak"))
    shutil.copy2(root / "anchor_guard.py", guard)
    sys.path.insert(0, str(job))
    importlib.invalidate_caches()
    from organize import process_compact, pack

    out = job / "review" / ("table_1_recovered_" + stamp)
    shutil.copytree(old, out)
    count = process_compact(
        out, compact, scope, evidence["objects"], evidence["document"], "Table 1"
    )
    pack(out)
    shutil.copy2(planfile, planfile.with_name("plan.before_v30_" + stamp + ".json"))
    task.update(status="done", attempt=str(out))
    task.pop("error", None)
    temp = planfile.with_suffix(".tmp")
    temp.write_text(json.dumps(plan, ensure_ascii=False, indent=2))
    temp.replace(planfile)
    print(
        f"Recovered {count} draft records without LLM. Restart UI and retry failed step to merge/send for review."
    )


if __name__ == "__main__":
    main()
