import sys, json
from urllib.request import urlopen
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

url = sys.argv[1].rstrip("/")
p = urlsplit(url)
if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
    raise SystemExit("请使用不含密码的标注平台HTTP地址")
try:
    with urlopen(url + "/", timeout=8) as r:
        if r.status != 200:
            raise SystemExit("标注平台响应异常")
except HTTPError as e:
    raise SystemExit("标注平台HTTP状态：" + str(e.code) + "；请检查地址/登录入口")
except (URLError, TimeoutError) as e:
    raise SystemExit(
        "无法连接标注平台 "
        + url
        + "；先启动 annotation_platform_v2 的 run_v2.py serve。此次未调用LLM。"
    )
print("标注平台HTTP可达：" + url + "（尚未验证管理员认证及导入API）")
