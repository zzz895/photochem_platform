import argparse, json, os, subprocess, sys
from pathlib import Path
from urllib.parse import urlsplit

p = argparse.ArgumentParser()
p.add_argument("action", choices=["init", "serve"])
p.add_argument("--port", type=int, default=8002)
a = p.parse_args()
root = Path(__file__).resolve().parent
cfg = json.loads((root / "config.private.json").read_text())
if urlsplit(cfg["DATABASE_URL"]).path != "/photochem_annotation_v2":
    raise SystemExit("拒绝使用非 v2 数据库。")
env = os.environ.copy()
env.update(cfg)
env["CATALOG_DATABASE_URL"] = cfg["DATABASE_URL"]
env["DATABASE_URL"] = (
    cfg["DATABASE_URL"]
    .replace("postgresql://", "postgresql+psycopg://", 1)
    .replace("postgres://", "postgresql+psycopg://", 1)
)
if a.action == "init":
    for command in ["init-db", "init-paper-portal"]:
        subprocess.run(
            [sys.executable, "-m", "flask", "--app", "app", command],
            cwd=root / "server",
            env=env,
            check=True,
        )
else:
    os.chdir(root / "server")
    os.execve(
        sys.executable,
        [
            sys.executable,
            "-m",
            "gunicorn",
            "--bind",
            f"0.0.0.0:{a.port}",
            "--workers",
            "2",
            "--timeout",
            "300",
            "app:app",
        ],
        env,
    )
