"""真实 HTTP 端到端测试；仅用于临时测试数据库，创建测试记录。"""

import argparse, getpass, json, urllib.request, urllib.error, http.cookiejar, uuid

p = argparse.ArgumentParser()
p.add_argument("--base", default="http://127.0.0.1:8000")
args = p.parse_args()


class Client:
    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )
        self.csrf = ""

    def call(self, path, data=None, expected=200):
        headers = {"Content-Type": "application/json", "X-CSRF-Token": self.csrf}
        req = urllib.request.Request(
            args.base + "/api" + path,
            data=json.dumps(data).encode() if data is not None else None,
            headers=headers,
        )
        try:
            with self.opener.open(req) as r:
                status = r.status
                body = r.read()
        except urllib.error.HTTPError as e:
            status = e.code
            body = e.read()
        assert status == expected, (path, status, body[:500])
        result = json.loads(body)
        if "csrf" in result:
            self.csrf = result["csrf"]
        return result


admin = Client()
anon = Client()
student = Client()
another = Client()
name = input("管理员姓名 [管理员]: ") or "管理员"
password = getpass.getpass("管理员密码: ")
invite = getpass.getpass("团队邀请码: ")
anon.call("/documents", expected=401)
admin.call("/login", {"role": "admin", "name": name, "password": password})
student.call(
    "/login",
    {
        "role": "annotator",
        "name": "测试同学-" + uuid.uuid4().hex[:8],
        "password": uuid.uuid4().hex,
        "invite": invite,
    },
)
another.call(
    "/login",
    {
        "role": "annotator",
        "name": "另一同学-" + uuid.uuid4().hex[:8],
        "password": uuid.uuid4().hex,
        "invite": invite,
    },
)
# 使用已上传的真实示例文献，避免测试生成假 PDF。
docs = admin.call("/documents")
assert docs, "请先用网页上传 example_paper，然后重跑测试"
doc = admin.call("/documents/" + docs[0]["id"])
assert doc["chunks"], "文献没有证据片段"
t = admin.call(
    "/tasks",
    {
        "document_id": doc["id"],
        "label": "流程测试（请勿用于训练）",
        "page": 1,
        "locator": "测试条目",
    },
)
student.call("/tasks", {}, expected=403)
t = student.call("/tasks/" + t["id"] + "/claim", {})
another.call("/tasks/" + t["id"] + "/claim", {}, expected=409)
assert not any(x["id"] == t["id"] for x in another.call("/tasks"))
assert "owner" not in student.call("/tasks")[0]
student.call("/tasks/" + t["id"] + "/audit", expected=403)
body = {
    "revision": t["revision"],
    "data": {
        "reaction_type": "流程测试，不用于训练",
        "outcome": "not_reported",
        "components": [
            {"role": "reactant", "label": "测试占位", "smiles": "", "molecule_id": ""}
        ],
    },
    "chunk_ids": [doc["chunks"][0]["id"]],
    "submit": True,
}
t = student.call("/tasks/" + t["id"] + "/save", body)
student.call("/tasks/" + t["id"] + "/save", body, expected=403)
t = admin.call(
    "/tasks/" + t["id"] + "/review",
    {"revision": t["revision"], "action": "reject", "feedback": "请补充备注"},
)
body["revision"] = t["revision"]
body["data"]["notes"] = "仅验证状态机，不纳入训练"
t = student.call("/tasks/" + t["id"] + "/save", body)
t = admin.call(
    "/tasks/" + t["id"] + "/review", {"revision": t["revision"], "action": "approve"}
)
assert t["status"] == "approved"
assert len(admin.call("/tasks/" + t["id"] + "/audit")) >= 5
print(
    "通过：登录、角色权限、任务独占认领、草稿/提交/退回/通过、审计权限。测试条目ID:",
    t["id"],
)
