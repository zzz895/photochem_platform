"""Offline only: retain responses, rebuild derivatives after evidence validation."""

import json, shutil, time
from pathlib import Path
from anchor_guard import evidence_objects, inventory


def replay_plan(run, plan, data):
    from organize import process_compact, save, pack

    objects = evidence_objects(data)
    anchors = {x["locator"]: x for x in inventory(data)["anchors"]}
    for t in plan["tasks"]:
        if t["status"] == "superseded":
            continue
        old = Path(t.get("attempt", ""))
        # Works both on Inspire and with downloaded diagnostics.
        d = run / old.name
        if not d.is_dir():
            t.update(status="failed", error="saved_attempt_missing")
            continue
        backup = d / ("before_evidence_fix_" + str(time.time_ns()))
        try:
            response = json.loads((d / "response.json").read_text())
            choice = response["choices"][0]
            if choice.get("finish_reason") != "stop":
                raise ValueError("仅恢复完整stop响应；截断或工具调用响应需另行处理")
            import re

            text = choice["message"].get("content") or ""
            compact = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip()))
            evidence = json.loads((d / "evidence.json").read_text())
            scope = evidence.get("scope")
            if not scope or scope.get("locator") != t["locator"]:
                raise ValueError("scope不匹配")
            actual = anchors.get(t["locator"])
            if (
                not actual
                or scope["page"] != actual["page"]
                or scope["caption_source_ids"] != actual["caption_source_ids"]
            ):
                raise ValueError("标题/页码改变，不可复用旧响应")
            backup.mkdir()
            for p in d.iterdir():
                if p.is_file():
                    shutil.copy2(p, backup / p.name)
            count = process_compact(
                d, compact, scope, objects, evidence["document"], evidence["target"]
            )
            save(
                d / "revalidation.json",
                {
                    "status": "passed",
                    "records": count,
                    "api_calls": 0,
                    "evidence_objects": len(objects),
                    "original_evidence_preserved": True,
                },
            )
            status = json.loads((d / "generation_status.json").read_text())
            status.update(
                import_ready=True,
                review_status="needs_human_review",
                offline_revalidated=True,
            )
            save(d / "generation_status.json", status)
            pack(d)
            t.update(status="done", attempt=str(d))
            t.pop("error", None)
            print(t["locator"], count, "条，离线校验通过", flush=True)
        except Exception as e:
            t.update(status="failed", error=str(e))
            print(t["locator"], "离线校验失败：", str(e), flush=True)
