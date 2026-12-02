"""Run on the CURRENT PostgreSQL instance. No initdb, no copy/start of shared PGDATA."""

import argparse
from datetime import datetime
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shlex
import subprocess

ROOT = Path(__file__).resolve().parent
DEFAULT_DATA = "/path/to/project/annotation_platform_data/postgres"
BEGIN = "# BEGIN DSH RAG PRIVATE ACCESS"
END = "# END DSH RAG PRIVATE ACCESS"


def literal(s):
    return "'" + s.replace("'", "''") + "'"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--server-ip", required=True)
    parser.add_argument("--client-ip", required=True)
    parser.add_argument("--pgdata", default=DEFAULT_DATA)
    parser.add_argument("--dbname", default="photochem")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply roles/schema and restart this running server",
    )
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", args.dbname):
        raise SystemExit("本脚本数据库名仅支持字母、数字、下划线")
    server = str(ipaddress.IPv4Address(args.server_ip))
    client = str(ipaddress.IPv4Address(args.client_ip))
    if (
        not ipaddress.ip_address(server).is_private
        or not ipaddress.ip_address(client).is_private
    ):
        raise SystemExit(
            "本脚本仅用于内网地址；公网迁移另行配置 TLS/私网，不直接开放数据库"
        )
    local_ips = subprocess.check_output(["hostname", "-I"], text=True).split()
    if server not in local_ips:
        raise SystemExit("不是数据库所在实例：server-ip 不属于当前实例；未修改")
    pgdata = Path(args.pgdata).resolve()
    lines = (pgdata / "postmaster.pid").read_text().splitlines()
    pid = int(lines[0])
    port = int(lines[3])
    socket = lines[4].split(",")[0]
    proc = Path("/proc") / str(pid)
    argv = [s.decode() for s in (proc / "cmdline").read_bytes().split(b"\0") if s]
    if "-D" not in argv or Path(argv[argv.index("-D") + 1]).resolve() != pgdata:
        raise SystemExit("进程与 PGDATA 不匹配；未修改")
    owner = pwd.getpwuid(proc.stat().st_uid).pw_name
    prefix = (
        [] if os.geteuid() == proc.stat().st_uid else ["runuser", "-u", owner, "--"]
    )
    if prefix and os.geteuid() != 0:
        raise SystemExit("请在数据库实例以 root 或 PostgreSQL 进程用户运行")
    bin_dir = Path(argv[0]).parent

    def psql(sql, dbname=args.dbname):
        result = subprocess.run(
            prefix
            + [
                str(bin_dir / "psql"),
                "-X",
                "-A",
                "-t",
                "-v",
                "ON_ERROR_STOP=1",
                "-h",
                socket,
                "-p",
                str(port),
                "-d",
                dbname,
            ],
            input=sql,
            text=True,
            capture_output=True,
        )
        if result.returncode:
            # SQL can include generated passwords: do not emit stderr or query text.
            raise RuntimeError(
                "数据库管理 SQL 执行失败；未打印可能包含凭据的 SQL。请确认本机 socket 管理权限、数据库名及 vector 扩展。"
            )
        return result.stdout.strip()

    hba = Path(psql("SHOW hba_file;"))
    extension = psql("SELECT extversion FROM pg_extension WHERE extname='vector';")
    if not extension:
        raise SystemExit("目标数据库未安装 vector 扩展；请先在该数据库安装 pgvector")
    old_opts = shlex.split((pgdata / "postmaster.opts").read_text())[1:]
    # startup -h overrides config. Preserve every other existing startup argument.
    new_opts = []
    i = 0
    while i < len(old_opts):
        if old_opts[i] == "-h":
            i += 2
            continue
        if old_opts[i].startswith("--listen_addresses="):
            i += 1
            continue
        if (
            old_opts[i] == "-c"
            and i + 1 < len(old_opts)
            and old_opts[i + 1].startswith("listen_addresses=")
        ):
            i += 2
            continue
        new_opts.append(old_opts[i])
        i += 1
    new_opts += ["-h", "127.0.0.1," + server]
    print(
        json.dumps(
            dict(
                server_ip=server,
                client_ip=client,
                port=port,
                dbname=args.dbname,
                pg_owner=owner,
                vector=extension,
                action="apply" if args.apply else "preview",
                schema="rag_search",
                annotation_tables="unchanged",
                restart_required=True,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
    if not args.apply:
        print("以上为预览，未修改；核对后加 --apply 执行。")
        return
    connection_path = ROOT / "connection.json"
    writer_path = ROOT / "writer.json"
    if connection_path.exists() != writer_path.exists():
        raise SystemExit("凭据配置不完整，停止，勿重新生成覆盖")
    if connection_path.exists():
        read = json.loads(connection_path.read_text())
        write = json.loads(writer_path.read_text())
        rp = read["reader_password"]
        wp = write["writer_password"]
    else:
        existing = psql(
            "SELECT rolname FROM pg_roles WHERE rolname IN ('dsh_rag_reader','dsh_rag_writer');"
        )
        schema = psql("SELECT nspname FROM pg_namespace WHERE nspname='rag_search';")
        if existing or schema:
            raise SystemExit(
                "发现同名角色/schema但没有本包凭据；停止，避免接管已有资源"
            )
        rp = secrets.token_urlsafe(32)
        wp = secrets.token_urlsafe(32)
    original = hba.read_text()
    if original.count(BEGIN) != original.count(END):
        raise SystemExit("HBA 标记不完整；停止")
    if BEGIN in original:
        start = original.index(BEGIN)
        end = original.index(END) + len(END)
        original = original[:start] + original[end:].lstrip("\n")
    backup = ROOT / "server_backups" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup.mkdir(parents=True, mode=0o700)
    (backup / "pg_hba.conf").write_bytes(hba.read_bytes())
    (backup / "startup.json").write_text(
        json.dumps(
            dict(pgdata=str(pgdata), owner=owner, options=old_opts, hba=str(hba)),
            indent=2,
        )
    )
    for path in (connection_path, writer_path):
        if path.exists():
            target = backup / path.name
            target.write_bytes(path.read_bytes())
            target.chmod(0o600)
    sql = f"""
BEGIN;
SET LOCAL password_encryption='scram-sha-256';
DO $$ BEGIN
 IF NOT EXISTS(SELECT FROM pg_roles WHERE rolname='dsh_rag_reader') THEN CREATE ROLE dsh_rag_reader LOGIN; END IF;
 IF NOT EXISTS(SELECT FROM pg_roles WHERE rolname='dsh_rag_writer') THEN CREATE ROLE dsh_rag_writer LOGIN; END IF;
END $$;
ALTER ROLE dsh_rag_reader PASSWORD {literal(rp)};
ALTER ROLE dsh_rag_writer PASSWORD {literal(wp)};
ALTER ROLE dsh_rag_reader SET default_transaction_read_only=on;
CREATE SCHEMA IF NOT EXISTS rag_search;
CREATE TABLE IF NOT EXISTS rag_search.documents (
 paper text PRIMARY KEY, collection text NOT NULL, fingerprint text NOT NULL,
 metadata jsonb NOT NULL, embedding_spec jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS rag_search.evidence (
 paper text NOT NULL REFERENCES rag_search.documents(paper) ON DELETE CASCADE,
 id text NOT NULL, payload jsonb NOT NULL, embedding vector(384) NOT NULL, PRIMARY KEY(paper,id));
GRANT CONNECT ON DATABASE "{args.dbname.replace(chr(34),chr(34)*2)}" TO dsh_rag_reader,dsh_rag_writer;
GRANT USAGE ON SCHEMA rag_search TO dsh_rag_reader,dsh_rag_writer;
GRANT SELECT ON rag_search.documents,rag_search.evidence TO dsh_rag_reader;
GRANT SELECT,INSERT,UPDATE,DELETE ON rag_search.documents,rag_search.evidence TO dsh_rag_writer;
COMMIT;
"""
    psql(sql)
    read = dict(
        host=server,
        port=port,
        dbname=args.dbname,
        reader_user="dsh_rag_reader",
        reader_password=rp,
    )
    write = dict(writer_user="dsh_rag_writer", writer_password=wp)
    for path, data in ((connection_path, read), (writer_path, write)):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        path.chmod(0o600)
    # Dedicated account allowlist first; retain original local socket/loopback rules.
    block = [
        BEGIN,
        f'host "{args.dbname}" dsh_rag_reader,dsh_rag_writer {client}/32 scram-sha-256',
    ]
    # New listening interface must not accidentally expose pre-existing broad trust rules.
    for network in ipaddress.IPv4Network("0.0.0.0/0").address_exclude(
        ipaddress.IPv4Network("127.0.0.0/8")
    ):
        block.append(f"host all all {network} reject")
    block += [END, ""]
    hba.write_text("\n".join(block) + "\n" + original)
    errors = psql("SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL;")
    if errors != "0":
        hba.write_bytes((backup / "pg_hba.conf").read_bytes())
        raise SystemExit("HBA 校验失败，已恢复原文件，未重启")
    cmd = prefix + [
        str(bin_dir / "pg_ctl"),
        "-D",
        str(pgdata),
        "-w",
        "-t",
        "60",
        "-l",
        str(pgdata / "dsh-postgres.log"),
        "restart",
        "-m",
        "fast",
        "-o",
        shlex.join(new_opts),
    ]
    result = subprocess.run(cmd)
    if result.returncode:
        hba.write_bytes((backup / "pg_hba.conf").read_bytes())
        running = (
            subprocess.run(
                prefix + [str(bin_dir / "pg_ctl"), "-D", str(pgdata), "status"],
                stdout=subprocess.DEVNULL,
            ).returncode
            == 0
        )
        subprocess.run(
            prefix
            + [
                str(bin_dir / "pg_ctl"),
                "-D",
                str(pgdata),
                "-w",
                "-t",
                "60",
                "-l",
                str(pgdata / "dsh-postgres.log"),
                "restart" if running else "start",
                "-o",
                shlex.join(old_opts),
            ]
        )
        raise SystemExit(
            "新监听启动失败；已尝试恢复原启动参数，请检查服务器状态。备份："
            + str(backup)
        )
    print("配置完成；凭据已保存但不显示。数据库短暂重启，原本机连接可重连。")
    print("配置备份：" + str(backup))
    print("请在 bcb3 运行 pg_library.py check；尚未验证跨实例网络是否允许。")


if __name__ == "__main__":
    main()
