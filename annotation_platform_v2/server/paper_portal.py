"""Additive paper dashboard; retains the deployed editor and automation contract."""

import re
import secrets
from collections import Counter
from pathlib import Path
from flask import request, session, jsonify, abort, render_template, redirect
from werkzeug.security import generate_password_hash, check_password_hash
from sqlalchemy.exc import IntegrityError

ACTIVE = ("available", "draft", "submitted", "rejected", "approved")


def paper_state(rows):
    counts = Counter(r.status for r in rows)
    if not rows:
        return "unpublished"
    if counts["approved"] == len(rows):
        return "approved"
    if counts["rejected"]:
        return "rejected"
    if counts["submitted"] + counts["approved"] == len(rows):
        return "submitted"
    if any(r.owner_id for r in rows):
        return "working"
    return "available"


def install(ns):
    app, db, User, Document, Reaction = [
        ns[k] for k in ("app", "db", "User", "Document", "Reaction")
    ]
    auth, audit = ns["auth"], ns["audit"]

    class PortalAccount(db.Model):
        __tablename__ = "paper_portal_accounts"
        user_id = db.Column(
            db.String, primary_key=True
        )  # legacy users remain untouched
        student_id = db.Column(db.String(64), unique=True, nullable=False)
        display_name = db.Column(db.String(80), nullable=False)

    @app.cli.command("init-paper-portal")
    def init_portal():
        PortalAccount.__table__.create(db.engine, checkfirst=True)
        print("文献任务门户就绪；原文献、任务、审核记录未修改。")

    def payload(u):
        account = db.session.get(PortalAccount, u.id)
        return dict(
            name=account.display_name if account else u.name,
            role=u.role,
            csrf=session["csrf"],
        )

    def signed_in(u):
        session.clear()
        session["uid"] = u.id
        session["csrf"] = secrets.token_urlsafe(32)
        session.permanent = (request.get_json(silent=True) or {}).get(
            "remember"
        ) is True
        return jsonify(payload(u))

    @app.post("/api/portal/register")
    def portal_register():
        b = request.get_json(silent=True) or {}
        sid = str(b.get("student_id", "")).strip()
        name = str(b.get("name", "")).strip()
        pw = str(b.get("password", ""))
        if not re.fullmatch(r"[A-Za-z0-9_-]{3,40}", sid):
            abort(400, description="学号须为3–40位字母、数字、下划线或连字符")
        if not 1 <= len(name) <= 60:
            abort(400, description="请填写姓名（最多60字）")
        if not 8 <= len(pw) <= 128:
            abort(400, description="密码须为8–128位")
        # Student identity is stored separately; equal names never merge accounts.
        try:
            u = User(
                name="student:" + sid,
                role="annotator",
                password=generate_password_hash(pw),
            )
            db.session.add(u)
            db.session.flush()
            db.session.add(
                PortalAccount(user_id=u.id, student_id=sid, display_name=name)
            )
            audit(u, None, "register_student", {"student_id": sid})
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            abort(409, description="该学号已经注册，请直接登录")
        return signed_in(u)

    def portal_login():
        b = request.get_json(silent=True) or {}
        pw = str(b.get("password", ""))
        if b.get("role") == "admin":
            name = str(b.get("name") or ns["os"].getenv("ADMIN_NAME", "管理员"))
            u = db.session.scalar(db.select(User).filter_by(name=name, role="admin"))
        elif b.get("role") == "annotator":
            sid = str(b.get("student_id", "")).strip()
            account = db.session.scalar(
                db.select(PortalAccount).filter_by(student_id=sid)
            )
            u = db.session.get(User, account.user_id) if account else None
        else:
            abort(400, description="请选择身份")
        if not u or not check_password_hash(u.password, pw):
            abort(403, description="账号或密码不正确")
        return signed_in(u)

    app.view_functions["login"] = (
        portal_login  # API path and admin automation credentials unchanged
    )

    @auth()
    def portal_me(u):
        return jsonify(payload(u))

    app.view_functions["me"] = portal_me
    app.view_functions["index"] = lambda: render_template("paper_portal.html")

    @app.get("/workbench")
    @auth()
    def portal_workbench(u):
        # The existing index.html computes base from pathname; remove this one path segment.
        html = render_template("index.html")
        needle = "const appBase = location.pathname.endsWith('/') ? location.pathname : location.pathname + '/';"
        if needle not in html:
            abort(
                409,
                description="当前编辑器的代理路径版本不匹配，请保留诊断并更新适配器",
            )
        html = html.replace(
            needle,
            "const portalPaper = new URLSearchParams(location.search).get('paper'); const appBase = location.pathname.replace(/workbench\\/?$/, '');",
        )
        html = html.replace(
            "</body>", '<script src="static/paper_workbench.js?v=6"></script></body>'
        )
        return html

    def lock_document(did):
        return db.session.scalar(
            db.select(Document).filter_by(id=did).with_for_update()
        ) or abort(404)

    def active(did, lock=False):
        q = (
            db.select(Reaction)
            .where(Reaction.document_id == did, Reaction.status.in_(ACTIVE))
            .order_by(Reaction.id)
        )
        if lock:
            q = q.with_for_update()
        return list(db.session.scalars(q))

    def claim_paper(u, did):
        if u.role != "annotator":
            abort(403)
        lock_document(did)
        rows = active(did, True)
        if not rows:
            abort(409, description="没有已发布的标注任务")
        if any(r.owner_id and r.owner_id != u.id for r in rows):
            abort(409, description="该文献已由其他标注人员负责")
        if not any(r.status == "available" for r in rows):
            abort(409, description="没有可认领任务；请在我的任务中查看")
        for r in rows:
            if r.status == "available":
                r.owner_id = u.id
                r.status = "draft"
                r.revision += 1
                audit(u, r, "claim_paper", {"document_id": did})
        db.session.commit()

    @app.post("/api/portal/papers/<did>/claim")
    @auth()
    def portal_claim(u, did):
        claim_paper(u, did)
        return jsonify(ok=True)

    # Even legacy task-level claim buttons claim the whole paper, under one document lock.
    @auth()
    def task_claim(u, rid):
        r = db.get_or_404(Reaction, rid)
        claim_paper(u, r.document_id)
        return jsonify(ns["serialize"](db.session.get(Reaction, rid), u))

    app.view_functions["claim"] = task_claim

    @app.get("/api/portal/papers")
    @auth()
    def portal_papers(u):
        accounts = {a.user_id: a for a in db.session.scalars(db.select(PortalAccount))}
        users = {x.id: x for x in db.session.scalars(db.select(User))}
        grouped = {}
        for r in db.session.scalars(
            db.select(Reaction).where(Reaction.status.in_(ACTIVE))
        ):
            grouped.setdefault(r.document_id, []).append(r)
        result = []
        for d in db.session.scalars(
            db.select(Document).order_by(Document.created.desc())
        ):
            rows = grouped.get(d.id, [])
            owners = {r.owner_id for r in rows if r.owner_id}
            mine = u.id in owners
            public = (
                bool(rows) and not owners and any(r.status == "available" for r in rows)
            )
            if u.role != "admin" and not (mine or public):
                continue
            counts = Counter(r.status for r in rows)
            names = [
                (
                    accounts[o].display_name + " (" + accounts[o].student_id + ")"
                    if o in accounts
                    else users[o].name if o in users else "未知账号"
                )
                for o in sorted(owners)
            ]
            result.append(
                dict(
                    id=d.id,
                    title=d.title,
                    doi=d.doi,
                    mine=mine,
                    public=public,
                    owners=names,
                    state=paper_state(rows),
                    total=len(rows),
                    approved=counts["approved"],
                    submitted=counts["submitted"],
                    records=sum(
                        (
                            len((r.data or {}).get("records", []))
                            if (r.data or {}).get("schema") == "group-v4"
                            else 1
                        )
                        for r in rows
                    ),
                    tasks=[
                        dict(
                            id=r.id, label=r.label, status=r.status, revision=r.revision
                        )
                        for r in rows
                    ],
                )
            )
        return jsonify(result)

    @app.post("/api/portal/papers/<did>/review")
    @auth(admin=True)
    def portal_review(u, did):
        lock_document(did)
        rows = active(did, True)
        b = request.get_json(silent=True) or {}
        revisions = b.get("revisions", {})
        if not rows or any(revisions.get(r.id) != r.revision for r in rows):
            abort(409, description="任务已变化，请刷新后重新审核")
        if any(r.status not in ("approved", "submitted") for r in rows):
            abort(409, description="仍有未提交或被退回的任务，请逐项检查")
        if all(r.status == "approved" for r in rows):
            return jsonify(ok=True, ready_for_publish=True)
        for r in rows:
            if r.status == "submitted":
                ns["validate_data"]({"data": r.data}, True)
                if (r.data.get("_import") or {}) and not r.data["_import"].get(
                    "reviewed"
                ):
                    abort(409, description="预填写内容尚未确认")
        for r in rows:
            if r.status == "submitted":
                r.status = "approved"
                r.revision += 1
                r.feedback = ""
                audit(u, r, "approve", {"scope": "paper", "document_id": did})
        db.session.commit()
        # Existing workflow watches /api/automation/.../status; no embedding in HTTP request.
        return jsonify(
            ok=True,
            ready_for_publish=True,
            message="审核已保存，等待自动入库平台接续处理",
        )
