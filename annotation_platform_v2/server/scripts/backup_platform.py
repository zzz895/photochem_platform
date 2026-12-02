"""Manual maintenance backup. Stop every web/worker writer before running."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
import zipfile
from sqlalchemy.engine import make_url


def main():
    parser = argparse.ArgumentParser(
        description="备份数据库与上传文件；请先停止网页服务，保持 PostgreSQL 运行"
    )
    parser.add_argument(
        "--app-stopped", action="store_true", help="确认已停止所有网页和其他写入进程"
    )
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()
    if not args.app_stopped:
        parser.error(
            "请先 Ctrl-C 停止 Gunicorn，并停止其他写入进程，然后加 --app-stopped"
        )
    os.umask(0o077)
    if not os.environ.get("DATABASE_URL") or not os.environ.get("UPLOAD_DIR"):
        parser.error("请先加载 platform.env；必须包含 DATABASE_URL 和 UPLOAD_DIR")
    upload = Path(os.environ["UPLOAD_DIR"]).resolve()
    if not upload.is_dir():
        parser.error("UPLOAD_DIR 不存在，请核对配置")
    dest = Path(args.output_dir).resolve()
    if dest == upload or upload in dest.parents:
        parser.error("备份目录不能位于上传目录内")
    dest.mkdir(parents=True, exist_ok=True)
    with (dest / ".backup.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("已有备份正在运行")
        url = make_url(os.environ["DATABASE_URL"])
        if url.get_backend_name() != "postgresql":
            parser.error("当前脚本仅支持 PostgreSQL")
        pg_dump = shutil.which("pg_dump")
        if not pg_dump:
            parser.error("找不到 pg_dump，请安装与数据库兼容的 PostgreSQL 客户端")
        env = os.environ.copy()
        for key in (
            "PGHOST",
            "PGPORT",
            "PGUSER",
            "PGDATABASE",
            "PGPASSWORD",
            "PGSERVICE",
            "PGSERVICEFILE",
        ):
            env.pop(key, None)
        for key, value in {
            "PGHOST": url.host,
            "PGPORT": url.port,
            "PGUSER": url.username,
            "PGDATABASE": url.database,
            "PGPASSWORD": url.password,
        }.items():
            if value is not None:
                env[key] = str(value)
        for key in ("host", "port", "sslmode", "sslrootcert", "sslcert", "sslkey"):
            if key in url.query:
                env["PG" + key.upper()] = str(url.query[key])
        name = "annotation_backup_" + datetime.now(timezone.utc).strftime(
            "%Y%m%dT%H%M%S_%fZ"
        )
        archive = dest / (name + ".zip")
        # Temporary output is never advertised as a completed backup.
        with tempfile.TemporaryDirectory(prefix=".backup-", dir=dest) as temp:
            temp = Path(temp)
            dump = temp / "database.dump"
            result = subprocess.run(
                [
                    pg_dump,
                    "--format=custom",
                    "--no-owner",
                    "--no-acl",
                    "--file",
                    str(dump),
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if result.returncode:
                raise RuntimeError(
                    "pg_dump 失败；未生成备份。请核对数据库运行状态、连接配置和客户端版本。"
                )
            if not dump.stat().st_size:
                raise RuntimeError("数据库备份为空")
            manifest = {
                "format": "annotation-backup-1",
                "created_utc": datetime.now(timezone.utc).isoformat(),
                "consistency": "operator confirmed all application writers stopped",
                "database_dump": "database.dump",
                "credentials_included": False,
                "files": [],
            }

            def add(z, path, arc):
                if path.is_symlink():
                    raise RuntimeError("发现符号链接，未完成备份，请检查文件目录")
                h = hashlib.sha256()
                with path.open("rb") as src, z.open(arc, "w", force_zip64=True) as dst:
                    while block := src.read(1024 * 1024):
                        dst.write(block)
                        h.update(block)
                manifest["files"].append({"path": arc, "sha256": h.hexdigest()})

            partial = temp / "backup.zip"
            with zipfile.ZipFile(
                partial, "w", zipfile.ZIP_DEFLATED, allowZip64=True
            ) as z:
                add(z, dump, "database.dump")
                for path in sorted(upload.rglob("*")):
                    if path.is_symlink():
                        raise RuntimeError(
                            "上传目录包含符号链接，请先检查；未生成完整备份"
                        )
                    if path.is_file():
                        add(z, path, "uploads/" + path.relative_to(upload).as_posix())
                project = Path(__file__).resolve().parent.parent
                for rel in (
                    "app.py",
                    "import_tasks.py",
                    "rag_package.py",
                    "requirements.txt",
                    "templates",
                    "static",
                    "scripts",
                ):
                    path = project / rel
                    if path.is_file():
                        add(z, path, "code/" + rel)
                    elif path.is_dir():
                        for item in sorted(path.rglob("*")):
                            if item.is_file() and "__pycache__" not in item.parts:
                                add(
                                    z,
                                    item,
                                    "code/" + item.relative_to(project).as_posix(),
                                )
                z.writestr(
                    "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2)
                )
            with zipfile.ZipFile(partial) as z:
                if z.testzip() is not None:
                    raise RuntimeError("ZIP 校验失败")
            os.replace(partial, archive)
        print("备份完成（已校验 ZIP 完整性，未执行数据库恢复演练）：" + str(archive))
        print(
            "请下载 ZIP 到本地保存；platform.env 未包含在内，请单独安全保存。现在可以重新启动网页。"
        )


if __name__ == "__main__":
    main()
