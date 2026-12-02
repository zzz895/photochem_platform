"""Existing successful LLM result -> export -> automatic platform creation/publish."""

import argparse, subprocess, sys
from datetime import datetime
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--result", required=True)
p.add_argument("--pdf", required=True)
p.add_argument("--url", default="http://127.0.0.1:8000")
p.add_argument("--name", default="管理员")
a = p.parse_args()
out = Path("platform_packages") / datetime.now().strftime("auto_%Y%m%d_%H%M%S_%f")
subprocess.run(
    [
        sys.executable,
        "export_platform.py",
        "--result",
        a.result,
        "--pdf",
        a.pdf,
        "--out",
        str(out),
    ],
    check=True,
)
subprocess.run(
    [
        sys.executable,
        "send_platform.py",
        "--package",
        str(out),
        "--url",
        a.url,
        "--name",
        a.name,
    ],
    check=True,
)
