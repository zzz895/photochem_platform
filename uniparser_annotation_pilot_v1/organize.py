"""Reuse UniParser output; create reviewable prefill, never approve or index automatically."""

import argparse, getpass, hashlib, json, os, re, time, zipfile
from pathlib import Path
from scaffold_candidates import apply_candidates
from compact_format import PROMPT, expand
from anchor_guard import constrain, inventory, evidence_objects

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "outputs"


def save(p, data):
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def unpack():
    if (OUT / "formatted.json").exists():
        return
    archive = ROOT / "result.zip"
    if not archive.exists():
        raise ValueError("请保留 v1 outputs，或将原 result.zip 放到当前目录。")
    OUT.mkdir(exist_ok=True)
    with zipfile.ZipFile(archive) as z:
        for name in ("formatted.json", "raw.json", "document.md", "task.json"):
            key = "outputs/" + name
            if key in z.namelist():
                (OUT / name).write_bytes(z.read(key))


def pack(run):
    with zipfile.ZipFile(str(run) + ".zip", "w", zipfile.ZIP_DEFLATED) as z:
        for p in run.iterdir():
            if p.is_file():
                z.write(p, p.name)
    print("结果包：", str(run) + ".zip", flush=True)


FIELDS = [
    "reaction_type",
    "yield",
    "yield_type",
    "outcome",
    "solvent",
    "base",
    "light",
    "wavelength",
    "temperature",
    "time",
    "atmosphere",
    "scale",
    "ratio",
    "notes",
    "ee",
    "er",
    "dr",
]


def process_compact(run, compact, scope, objects, document, target):
    if scope:
        compact, report = constrain(compact, scope, objects)
        save(run / "anchor_validation.json", report)
        save(run / "compact_constrained.json", compact)
        if report["rejected"]:
            raise ValueError(
                "模型返回了无依据/其他图表记录；已隔离到anchor_validation.json，不自动导入、不自动重试。"
            )
    parsed = expand(compact)
    save(run / "expanded_draft.json", parsed)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("tasks"), list):
        raise ValueError("缺少tasks列表；原响应已保留。")
    candidate_reports = apply_candidates(parsed, {o["source_id"] for o in objects})
    save(run / "scaffold_candidates.json", candidate_reports)
    warnings = []
    tasks = []
    audit = []
    for candidate in candidate_reports:
        if candidate["status"] == "unresolved":
            warnings.append("R基候选待核对：" + candidate.get("reason", ""))
    known_sources = {o["source_id"] for o in objects}
    try:
        from rdkit import Chem
    except ImportError:
        Chem = None
        warnings.append("未安装RDKit：本次未执行SMILES语法检查，平台导入后需核对。")
    for t in parsed["tasks"]:
        if not isinstance(t, dict) or not isinstance(t.get("records"), list):
            warnings.append("跳过非任务对象，详见response.json")
            continue
        clean = {
            "locator": str(t.get("locator") or target),
            "page": t.get("page"),
            "records": [],
        }
        for i, r in enumerate(t["records"]):
            if not isinstance(r, dict):
                warnings.append("非对象记录待人工检查")
                continue
            item = {
                k: ("" if r.get(k) is None else str(r[k]))
                for k in FIELDS + ["entry_label", "evidence"]
            }
            flags = r.get("review_flags", [])
            if isinstance(flags, str):
                flags = [flags]
            if not isinstance(flags, list):
                flags = []
            # Keep uncertain drafts usable without inventing a reaction class.
            item["reaction_type"] = item["reaction_type"].strip() or "待确认"
            if item["reaction_type"] == "待确认":
                flags.append("reaction_type:待确认，请根据原文补充反应类型")
            else:
                flags.append("reaction_type:自动候选，请核对，可直接修改")
            for field in ("yield", "yield_type", "atmosphere", "ratio"):
                if not item[field]:
                    flags.append(field + ":未填写，需核对原文/适用性")
            variant = str(r.get("experiment_variant") or "")
            source_ids = r.get("source_ids", [])
            if not isinstance(source_ids, list):
                source_ids = []
            unknown = [
                str(x)
                for x in source_ids
                if not isinstance(x, str) or x not in known_sources
            ]
            if unknown:
                flags.append("未知证据ID：" + ",".join(unknown))
            if not source_ids:
                flags.append("缺少source_ids，需核对来源")
            if not variant:
                flags.append("未说明实验版本，需核对条件归属")
            item["notes"] = "自动预填，待人工审核。" + item["notes"]
            if variant:
                item["notes"] += "；实验版本：" + variant
            if flags:
                item["notes"] += "；待核对：" + "；".join(map(str, flags))
            item["components"] = []
            for c in (
                r.get("components", [])
                if isinstance(r.get("components", []), list)
                else []
            ):
                if not isinstance(c, dict):
                    continue
                cc = {
                    k: ("" if c.get(k) is None else str(c[k]))
                    for k in [
                        "role",
                        "label",
                        "smiles",
                        "amount",
                        "ratio",
                        "correction_note",
                    ]
                }
                s = cc["smiles"]
                if s and (
                    "<sep>" in s or "*" in s or (Chem and Chem.MolFromSmiles(s) is None)
                ):
                    cc["correction_note"] += "；待核对候选SMILES：" + s
                    cc["smiles"] = ""
                    warnings.append(
                        item["entry_label"] + ":候选结构未解析，保留在修改说明"
                    )
                item["components"].append(cc)
            if not item["evidence"]:
                warnings.append(item["entry_label"] + ":缺少逐条依据")
            audit.append(
                {
                    "locator": clean["locator"],
                    "record_index": len(clean["records"]),
                    "entry_label": item["entry_label"],
                    "experiment_variant": variant,
                    "source_ids": source_ids,
                    "field_evidence": r.get("field_evidence", {}),
                    "review_flags": flags,
                }
            )
            clean["records"].append(item)
        tasks.append(clean)
    save(
        run / "prefill.json",
        {"schema": "photochem-prefill-v1", "document": document, "tasks": tasks},
    )
    save(run / "experiment_audit.json", audit)
    save(
        run / "review_notes.json",
        {
            "status": "needs_human_review",
            "warnings": warnings,
            "unresolved": parsed.get("unresolved", []),
            "experiment_audit": "experiment_audit.json",
            "scaffold_candidates": "scaffold_candidates.json",
            "candidate_count": len(candidate_reports),
            "applied_candidates": sum(
                bool(x.get("applied")) for x in candidate_reports
            ),
            "generated_candidates": sum(
                x["status"] == "candidate_needs_review" for x in candidate_reports
            ),
            "flagged_records": sum(bool(x["review_flags"]) for x in audit),
            "records": sum(len(t["records"]) for t in tasks),
            "structure_check": "syntax_only" if Chem else "not_run",
        },
    )
    return sum(len(t["records"]) for t in tasks)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--table", default="Table 1")
    ap.add_argument("--full-paper", action="store_true")
    ap.add_argument("--scope-file", type=Path)
    ap.add_argument("--run-dir", type=Path)
    ap.add_argument("--model", default=os.getenv("LLM_MODEL", "deepseek-v4.1-flash"))
    ap.add_argument(
        "--base-url",
        default=os.getenv("LLM_BASE_URL", "https://apicz.boyuerichdata.com/v1"),
    )
    ap.add_argument("--prepare-only", action="store_true")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument(
        "--max-tokens",
        type=int,
        default=32768,
        help="模型输出预算，需接口支持；可能包含推理token",
    )
    a = ap.parse_args()
    unpack()
    if a.full_paper:
        a.table = "全文全部实测反应（正文全部页、表格、Scheme、图注及脚注）"
    data = json.loads((OUT / "formatted.json").read_text())
    task = (
        json.loads((OUT / "task.json").read_text())
        if (OUT / "task.json").exists()
        else {}
    )
    objects = evidence_objects(data)
    document = {
        "doi": task.get("doi", ""),
        "pdf_sha256": task.get("sha256", ""),
        "title": next(
            (o["text"].strip("# \n") for o in objects if o["kind"] == "documenttitle"),
            "",
        ),
    }
    run = a.run_dir or ROOT / "review_results" / time.strftime("run_%Y%m%d_%H%M%S")
    run.mkdir(parents=True, exist_ok=False)
    evidence = {
        "document": document,
        "target": a.table,
        "objects": objects,
        "reading_note": "moleculeid可能含产率、er及脚注，不仅是编号；结合页码和bbox关联表格，不可忽略。",
    }
    save(run / "evidence.json", evidence)
    # Ready for the existing library ingestion workflow, not an alternative chunking implementation.
    (run / "document.md").write_text(
        (OUT / "document.md").read_text(), encoding="utf-8"
    )
    save(
        run / "rag_source.json",
        {
            "document": document,
            "review_status": "unreviewed_extraction",
            "rag_indexed": False,
            "markdown": "document.md",
        },
    )
    if a.prepare_only:
        pack(run)
        return
    if not a.model:
        raise ValueError("请用 --model 填 DSH 中实际成功的模型 ID，不是令牌名称。")
    key = os.getenv("LLM_API_KEY") or getpass.getpass("模型 API Key（输入不显示）：")
    if not key.strip():
        raise ValueError("API Key 不能为空")
    instructions = PROMPT
    scope = None
    if a.scope_file:
        scope = json.loads(a.scope_file.read_text())
        evidence["scope"] = scope
        instructions += "\n本次仅整理scope指定范围。objects是全文上下文，不能据此输出其他任务的实验。按产率/结果或实验条目的主要证据source_id归属：只有主要证据在primary_source_ids中才输出；跨页条件、公共骨架可以引用其他objects。不要重复输出仅作为上下文的实验。无实验返回空experiments并在unresolved说明；所有表格脚注变体都要检查。"
        if "locator" not in scope:
            raise ValueError("需要v25真实图表任务计划")
        instructions += "\n强制规则：只输出scope.locator这一真实Table/Scheme，page固定为scope.page（PDF物理页，从1起）。a/b/c属于同一图表的子图，写入notes和entry_label，不新建2a/2b任务。不得输出Page N text、Figure或正文段落任务。同页其他图表只作上下文，不能当作本图实验。依据caption_source_ids定位标题并结合bbox分清区域。机理图/概念图没有实测结果时返回空experiments并说明，不创造反应实验。正文可补条件但不能创造额外任务。"
        save(run / "evidence.json", evidence)
    if a.full_paper:
        evidence["full_markdown"] = (OUT / "document.md").read_text()
        instructions += "\n本轮覆盖全文，不能只提Table 1。按原文Table/Scheme/Figure及真实页码分组，逐项检查所有底物范围、优化实验、放大与脚注。只省略参考文献、纯机理示意和无实测实验的内容；在unresolved列出所有省略图表及理由、未确定覆盖范围。不补造SI实验。正文重复叙述同一实验只收一次。"
        save(run / "evidence.json", evidence)
    import requests

    save(
        run / "request_meta.json",
        {
            "model": a.model,
            "base_url": a.base_url,
            "target": a.table,
            "review_status": "draft",
            "max_tokens": a.max_tokens,
        },
    )
    try:
        print("发送一次模型请求；最长等待", a.timeout, "秒。不自动重试。", flush=True)
        started = time.monotonic()
        r = requests.post(
            a.base_url.rstrip("/") + "/chat/completions",
            headers={"Authorization": "Bearer " + key.strip()},
            json={
                "model": a.model,
                "messages": [
                    {"role": "system", "content": instructions},
                    {
                        "role": "user",
                        "content": json.dumps(evidence, ensure_ascii=False),
                    },
                ],
                "max_tokens": a.max_tokens,
                "stream": False,
            },
            timeout=(30, a.timeout),
        )
        if not r.ok:
            save(
                run / "error.json",
                {
                    "http_status": r.status_code,
                    "message": "模型接口错误；请检查账户平台日志。",
                },
            )
            raise ValueError("模型接口 HTTP " + str(r.status_code))
        elapsed = round(time.monotonic() - started, 2)
        response = r.json()
        save(run / "response.json", response)
        save(run / "timing.json", {"model_request_seconds": elapsed})
        choice = response["choices"][0]
        text = choice["message"].get("content") or ""
        (run / "model_output.txt").write_text(text, encoding="utf-8")
        save(
            run / "generation_status.json",
            {
                "finish_reason": choice.get("finish_reason"),
                "usage": response.get("usage", {}),
                "requested_max_tokens": a.max_tokens,
                "content_chars": len(text),
                "import_ready": False,
            },
        )
        if choice.get("finish_reason") == "length":
            raise ValueError(
                "模型达到输出token上限（不是等待超时）；详见generation_status.json。原响应已保存，本轮不生成预填文件，不自动重试。"
            )
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
        compact = json.loads(text)
        save(run / "compact_output.json", compact)
        count = process_compact(run, compact, scope, objects, document, a.table)
        save(
            run / "generation_status.json",
            {
                "finish_reason": choice.get("finish_reason"),
                "usage": response.get("usage", {}),
                "requested_max_tokens": a.max_tokens,
                "content_chars": len(text),
                "import_ready": True,
                "review_status": "needs_human_review",
            },
        )
        print("预填条目：", count, "；仍需人工审核。")
    finally:
        pack(run)


if __name__ == "__main__":
    main()
