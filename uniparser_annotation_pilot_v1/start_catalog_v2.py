"""Single source of DB connection; run web or vector worker on bcb6."""

import argparse, json, os, runpy, sys
from pathlib import Path
from catalog_v2 import normalized_url, connect

ROOT = Path(__file__).resolve().parent
p = argparse.ArgumentParser()
p.add_argument("action", choices=["check", "web", "worker", "search"])
p.add_argument(
    "--config",
    type=Path,
    default=ROOT.parent / "annotation_platform_v2/config.private.json",
)
p.add_argument("--dsh", type=Path, default=ROOT.parent / "dsh_postgres_v1")
args, extra = p.parse_known_args()
cfg = json.loads(args.config.read_text())
os.environ["CATALOG_DATABASE_URL"] = normalized_url(cfg["DATABASE_URL"])
os.environ["ANNOTATION_V2_URL"] = os.getenv(
    "ANNOTATION_V2_URL", "http://127.0.0.1:8002"
)
with connect() as c:
    for name in (
        "rag_demo.documents",
        "rag_demo.vector_jobs",
        "rag_demo.catalog_v2_deleted",
        "rag_search.evidence",
    ):
        if not c.execute("SELECT to_regclass(%s)", (name,)).fetchone()[0]:
            raise SystemExit("缺少 " + name + "，先运行初始化命令")
print("数据库：photochem_annotation_v2；连接和入库表检查通过。", flush=True)
if args.action == "web":
    os.chdir(ROOT)
    os.execvpe("bash", ["bash", "start_web_v2.sh"], os.environ)
elif args.action in ("worker", "search"):
    # Share existing CPU embedding/retrieval implementation, not the old DB configuration.
    dsh = args.dsh.resolve()
    sys.path.insert(0, str(dsh))
    import pg_library as pg

    def routed_connect(write=False):
        c = connect()
        if not write:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        return c

    pg.connect = routed_connect
    os.chdir(dsh)
    if args.action == "worker":
        import platform_worker as worker

        sys.argv = (
            ["platform_worker.py", *extra]
            if extra
            else ["platform_worker.py", "--watch"]
        )
        worker.main()
    else:
        if not extra:
            extra = ["list"]
        if extra[0] not in ("list", "check", "search"):
            raise SystemExit("此入口仅允许检索/list/check，删除请在新库网页操作")
        sys.argv = ["pg_library.py", *extra]
        pg.main()
