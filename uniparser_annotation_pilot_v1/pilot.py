"""Single-document UniParser pilot. Submission is never automatically retried."""

import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import uuid
import zipfile

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "outputs"
STATE = OUT / "task.json"
BASE = "https://uniparser.dp.tech"


def save(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    temporary.replace(path)


def pack():
    target = ROOT / "result.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(OUT.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(ROOT))
    print("结果包：", target, flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["submit", "fetch", "pack"])
    parser.add_argument(
        "--wait", type=int, default=0, help="查询等待秒数；不会重新提交"
    )
    parser.add_argument("--pdf", type=Path)
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True)
    if args.action == "pack":
        pack()
        return
    if args.action == "submit" and STATE.exists():
        print("已有任务，未重复提交。请运行 python pilot.py fetch --wait 1800")
        return
    if args.action == "fetch" and not STATE.exists():
        sys.exit("尚无 task.json，请先 submit。")
    import requests

    key = os.environ.get("UNIPARSER_API_KEY") or getpass.getpass(
        "UniParser API Key（输入不显示）："
    )
    if not key.strip():
        sys.exit("API Key 不能为空。")
    session = requests.Session()
    session.headers["X-API-Key"] = key.strip()

    def request(endpoint, filename, **kwargs):
        response = session.post(BASE + endpoint, timeout=(20, 120), **kwargs)
        try:
            data = response.json()
        except ValueError:
            (OUT / (filename + ".txt")).write_text(response.text, encoding="utf-8")
            raise RuntimeError(
                "接口未返回 JSON；响应已保存。HTTP " + str(response.status_code)
            )
        save(OUT / filename, data)
        print(
            "HTTP",
            response.status_code,
            "状态：",
            data.get("status"),
            "计费状态：",
            data.get("billing_status"),
            "说明：",
            data.get("description") or data.get("message") or "",
            flush=True,
        )
        response.raise_for_status()
        return data

    if args.action == "submit":
        pdf = args.pdf or ROOT / "inputs" / "acs.orglett.5b03705.pdf"
        task = {
            "token": uuid.uuid4().hex,
            "doi": "",
            "pdf": pdf.name,
            "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "settings": {
                "sync": "false",
                "textual": "2",
                "equation": "2",
                "table": "2",
                "molecule": "1",
                "figure": "-1",
                "chart": "-1",
                "expression": "1",
            },
        }
        # Persist before any network I/O: a timeout must not cause a second task.
        save(STATE, task)
        print("任务编号已保存：", task["token"], flush=True)
        with pdf.open("rb") as file:
            request(
                "/trigger-file-async",
                "submit_response.json",
                data={"token": task["token"], **task["settings"]},
                files={"file": file},
            )
        print("继续：python pilot.py fetch --wait 1800")
        return

    task = json.loads(STATE.read_text(encoding="utf-8"))
    if (OUT / "raw.json").exists() and (OUT / "document.md").exists():
        print("结果已保存在本地，直接打包；未请求再次解析。")
        pack()
        return
    deadline = time.monotonic() + max(0, args.wait)
    while True:
        if (OUT / "raw.json").exists():
            raw = json.loads((OUT / "raw.json").read_text(encoding="utf-8"))
        else:
            raw = request("/get-result", "status.json", json={"token": task["token"]})
        status = raw.get("status")
        if status == "success":
            save(OUT / "raw.json", raw)
            formatted = request(
                "/get-formatted",
                "formatted.json",
                json={
                    "token": task["token"],
                    "content": True,
                    "objects": True,
                    "pages_dict": True,
                    "pages_tree": True,
                    "textual": "markdown",
                    "table": "markdown",
                    "equation": "markdown",
                },
            )
            if formatted.get("status") == "success":
                content = formatted.get("content")
                if not isinstance(content, str) or not content.strip():
                    raise RuntimeError(
                        "格式化结果没有非空文本 content；已保留完整 JSON，需核查结构。"
                    )
                (OUT / "document.md").write_text(content, encoding="utf-8")
                print(
                    "提取完成：raw.json、formatted.json、document.md。请人工核对分子和反应。"
                )
                pack()
                return
            status = formatted.get("status")
        if status not in ("undefined", "waiting", "processing", "success"):
            print("失败或未知状态；已保存响应，停止查询，不重新提交。")
            pack()
            return
        if time.monotonic() >= deadline:
            print("本次等待结束，远端任务可能仍在继续。之后再次运行 fetch。")
            pack()
            return
        print("30 秒后查询同一任务……", flush=True)
        time.sleep(min(30, max(0, deadline - time.monotonic())))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n已停止本地等待；保留原任务，使用 fetch 继续。")
    except Exception as exc:
        print(
            "未完成：",
            str(exc),
            "\n保留 outputs/task.json；不要删除后重提。先用 fetch 查询原任务。",
            file=sys.stderr,
        )
        if OUT.exists():
            pack()
        sys.exit(1)
