"""Run on Inspire only. Checks retrieval, not LLM answers or chemical validity."""

import json
from pathlib import Path
import subprocess
import sys
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
CASES = [
    (
        "exact_entry1",
        "reaction",
        "Table 1 entry 1 的催化剂、溶剂、时间和产率是什么？",
        "VIS09-T1-01",
    ),
    ("exact_chinese", "reaction", "表1第1条的光照波长是否明确报告？", "VIS09-T1-01"),
    (
        "exact_entry2",
        "reaction",
        "Table 1 entry 2 的溶剂和产率类型是什么？",
        "VIS09-T1-02",
    ),
    ("exact_id", "reaction", "VIS09-T1-01 的 SMILES 和核对状态是什么？", "VIS09-T1-01"),
    ("missing_entry", "reaction", "Table 99 entry 999 的产率是什么？", "NO_HITS"),
    (
        "semantic_conditions",
        "reaction",
        "DMSO 溶剂中的反应采用什么催化剂，反应多久？",
        "VIS09-T1-01",
    ),
    ("semantic_failure", "reaction", "没有镍催化剂时，反应产率怎么样？", "VIS09-T1-06"),
    (
        "text_mechanism",
        "text",
        "quinuclidine 在氢原子转移和酰基自由基形成中起什么作用？",
        None,
    ),
    (
        "without_photocatalyst",
        "reaction",
        "不加光催化剂时，产率是多少？",
        "VIS09-T1-05",
    ),
    ("dark_control", "reaction", "暗反应对照的产率是多少？", "VIS09-T1-07"),
    (
        "unknown_is_not_absent",
        "reaction",
        "不加配体的反应产率是多少？",
        "NO_CONDITION_HITS",
    ),
    (
        "identifier_condition_conflict",
        "reaction",
        "Table 1 entry 1 是没有镍催化剂的实验吗？",
        "VIS09-T1-01",
    ),
    ("compare_controls", "reaction", "比较有无镍催化剂时的产率", "PAIR_NI"),
    ("compare_light", "reaction", "比较光照和暗反应的产率", "PAIR_LIGHT"),
    ("compare_pc", "reaction", "比较有无光催化剂时的产率", "PAIR_PC"),
    ("compare_solvents", "reaction", "比较 DMSO 和乙腈中的产率", "PAIR_SOLVENT"),
    ("compare_unknown_ligand", "reaction", "比较有无配体时的产率", "NO_PAIR"),
    ("compare_multi", "reaction", "比较溶剂和温度变化对产率的影响", "CLARIFY"),
    (
        "compare_scoped",
        "reaction",
        "比较 Table 1 entry 1 和 entry 2 的溶剂与产率",
        "PAIR_SOLVENT",
    ),
]


def main():
    folder = (
        ROOT
        / "outputs"
        / ("retrieval_v4_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    )
    folder.mkdir(parents=True)
    results = []
    for name, kind, question, expected in CASES:
        print(f"检索测试：{name}", flush=True)
        target = folder / f"{name}.json"
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts/library.py"),
                "search",
                "--paper",
                "VIS09",
                "--kind",
                kind,
                "--question",
                question,
                "--output",
                str(target),
            ],
            capture_output=True,
            text=True,
        )
        (folder / f"{name}.log").write_text(proc.stdout + "\n" + proc.stderr)
        result = {
            "case": name,
            "question": question,
            "exit_code": proc.returncode,
            "expected_record": expected,
            "automatic_check": None,
        }
        if proc.returncode == 0 and target.is_file():
            result["retrieval"] = json.loads(target.read_text())
            hits = result["retrieval"]["hits"]
            if expected == "NO_HITS":
                result["automatic_check"] = (
                    not hits and result["retrieval"]["status"] == "identifier_not_found"
                )
            elif expected == "NO_CONDITION_HITS":
                result["automatic_check"] = (
                    not hits and result["retrieval"]["status"] == "condition_not_found"
                )
            elif expected == "NO_PAIR":
                result["automatic_check"] = (
                    not hits
                    and result["retrieval"]["status"]
                    == "insufficient_comparison_evidence"
                )
            elif expected == "CLARIFY":
                result["automatic_check"] = (
                    not hits
                    and result["retrieval"]["status"]
                    == "comparison_needs_clarification"
                )
            elif expected and expected.startswith("PAIR_"):
                wanted = {
                    "PAIR_NI": {"VIS09-T1-03", "VIS09-T1-06"},
                    "PAIR_LIGHT": {"VIS09-T1-03", "VIS09-T1-07"},
                    "PAIR_PC": {"VIS09-T1-03", "VIS09-T1-05"},
                    "PAIR_SOLVENT": {"VIS09-T1-01", "VIS09-T1-02"},
                }[expected]
                pairs = result["retrieval"].get("pairs", [])
                ids = {h["record_id"] for h in hits}
                result["automatic_check"] = (
                    any(set(p["record_ids"]) == wanted for p in pairs)
                    and all(set(p["record_ids"]) <= ids for p in pairs)
                    and all(h["record_id"].startswith("VIS09-T1-") for h in hits)
                )
            elif expected:
                result["automatic_check"] = (
                    len(hits) == 1 and hits[0].get("record_id") == expected
                )
            if name == "identifier_condition_conflict":
                result["automatic_check"] = result["automatic_check"] and any(
                    not c["matched"] for c in hits[0].get("condition_checks", [])
                )
            if result["retrieval"].get("route") == "structured_conditions" and hits:
                result["automatic_check"] = result["automatic_check"] and all(
                    h.get("condition_checks")
                    and all(c["matched"] for c in h["condition_checks"])
                    for h in hits
                )
            if name == "compare_controls":
                result["manual_check"] = (
                    "检查候选对照的 unknown_conditions，尤其配体未知；不得称为严格单变量或据此证明因果。"
                )
            if name == "text_mechanism":
                result["manual_check"] = (
                    "核查正文是否解释 HAT / 酰基自由基，adjacent_context 只作关联上下文，不算独立命中。"
                )
        else:
            result["error"] = proc.stderr[-4000:]
        results.append(result)
    summary = {
        "scope": "编号与条件回归测试 + 语义人工检查；不代表完整基准或化学复核",
        "cases": results,
        "automatic_checks_passed": sum(r["automatic_check"] is True for r in results),
        "automatic_checks_total": sum(
            r["expected_record"] is not None for r in results
        ),
        "execution_errors": sum(r["exit_code"] != 0 for r in results),
    }
    (folder / "retrieval_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2)
    )
    print("请下载这一个汇总文件：", folder / "retrieval_summary.json")
    if summary["execution_errors"] or any(
        r["automatic_check"] is False for r in results
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
