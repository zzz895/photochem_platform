import getpass, json, os, secrets
from pathlib import Path
from urllib.parse import urlsplit

root = Path(__file__).resolve().parent
p = root / "config.private.json"
if p.exists():
    raise SystemExit("配置已存在；为避免误改数据库，不覆盖。")
url = (
    getpass.getpass("新版 PostgreSQL URL（不显示，库名必须 photochem_annotation_v2）：")
    .strip()
    .replace("postgresql+psycopg://", "postgresql://", 1)
)
u = urlsplit(url)
if (
    u.scheme not in ("postgres", "postgresql")
    or u.path != "/photochem_annotation_v2"
    or u.query
):
    raise SystemExit("必须指定独立库 photochem_annotation_v2，不允许附带查询参数。")
pw = getpass.getpass("新版管理员密码（至少8位）：")
if len(pw) < 8 or pw != getpass.getpass("再次输入管理员密码："):
    raise SystemExit("密码不一致或太短。")
config = dict(
    DATABASE_URL=url,
    SECRET_KEY=secrets.token_hex(32),
    ADMIN_NAME="管理员",
    ADMIN_PASSWORD=pw,
    UPLOAD_DIR=str(root / "uploads"),
)
fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump(config, f)
print("配置已保存，仅本用户可读。不要将 config.private.json 分享或打包。")
