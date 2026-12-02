import os, io, json, csv, uuid, secrets, re, shutil, base64, zipfile, hashlib
from import_tasks import candidates, caption_lines
from prefill import validate as validate_prefill, anchor as prefill_anchor
from rag_package import resolve_evidence, build_chunks, validate_package
from datetime import datetime, timezone, timedelta
from pathlib import Path
from functools import wraps
from urllib.parse import quote
import bleach, markdown, fitz
from flask import Flask, request, session, jsonify, render_template, send_file, abort
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from sqlalchemy.engine import URL
from pgvector.sqlalchemy import Vector
from werkzeug.security import generate_password_hash, check_password_hash
from rdkit import Chem
from rdkit.Chem import Draw

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ["SECRET_KEY"],
    SQLALCHEMY_DATABASE_URI=os.environ.get("DATABASE_URL")
    or URL.create(
        "postgresql+psycopg",
        username="photochem",
        password=os.environ["DB_PASSWORD"],
        host="db",
        database="photochem",
    ),
    MAX_CONTENT_LENGTH=120 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)
db = SQLAlchemy(app)
ROOT = Path(os.getenv("UPLOAD_DIR", "uploads")).resolve()
ROOT.mkdir(exist_ok=True, parents=True)


def uid():
    return str(uuid.uuid4())


def now():
    return datetime.now(timezone.utc).isoformat()


def evidence_for(r, selected=None, strict=False):
    chunks = [
        dict(chunk_id=c.id, anchor=c.anchor, text=c.body)
        for c in db.session.scalars(
            db.select(Chunk).filter_by(document_id=r.document_id)
        )
    ]
    original = sorted(
        selected
        if selected is not None
        else [
            e.chunk_id
            for e in db.session.scalars(db.select(Evidence).filter_by(reaction_id=r.id))
        ]
    )
    try:
        ids, primary = resolve_evidence(r.locator, original, chunks)
    except ValueError as exc:
        if strict:
            abort(409, description=str(exc))
        return original, [], original
    return ids, primary, original


class User(db.Model):
    __tablename__ = "users"
    id = db.Column(db.String, primary_key=True, default=uid)
    name = db.Column(db.String(80), nullable=False, unique=True)
    role = db.Column(db.String, nullable=False)
    password = db.Column(db.String, nullable=False)


class Document(db.Model):
    __tablename__ = "documents"
    id = db.Column(db.String, primary_key=True, default=uid)
    title = db.Column(db.Text, nullable=False)
    doi = db.Column(db.Text)
    md = db.Column(db.Text, nullable=False)
    pages = db.Column(db.Integer, nullable=False)
    created = db.Column(db.String, default=now)


class Chunk(db.Model):
    __tablename__ = "chunks"
    id = db.Column(db.String, primary_key=True, default=uid)
    document_id = db.Column(db.String, db.ForeignKey("documents.id"), nullable=False)
    anchor = db.Column(db.String)
    body = db.Column(db.Text, nullable=False)
    embedding = db.Column(Vector())  # 预留；第一版不生成向量


class Molecule(db.Model):
    __tablename__ = "molecules"
    id = db.Column(db.String, primary_key=True, default=uid)
    document_id = db.Column(db.String, db.ForeignKey("documents.id"), nullable=False)
    label = db.Column(db.String)
    smiles = db.Column(db.Text)
    page = db.Column(db.Integer)
    bbox = db.Column(db.JSON)
    original = db.Column(db.JSON)


class Reaction(db.Model):
    __tablename__ = "reactions"
    id = db.Column(db.String, primary_key=True, default=uid)
    document_id = db.Column(db.String, db.ForeignKey("documents.id"), nullable=False)
    label = db.Column(db.String, nullable=False)
    page = db.Column(db.Integer, nullable=False)
    locator = db.Column(db.String, nullable=False)
    status = db.Column(db.String, default="available", nullable=False)
    owner_id = db.Column(db.String, db.ForeignKey("users.id"))
    data = db.Column(db.JSON, default=dict)
    revision = db.Column(db.Integer, default=0, nullable=False)
    feedback = db.Column(db.Text, default="")


class Evidence(db.Model):
    __tablename__ = "reaction_evidence"
    reaction_id = db.Column(db.String, db.ForeignKey("reactions.id"), primary_key=True)
    chunk_id = db.Column(db.String, db.ForeignKey("chunks.id"), primary_key=True)


class Computation(db.Model):
    __tablename__ = "computations"
    id = db.Column(db.String, primary_key=True, default=uid)
    reaction_id = db.Column(db.String, db.ForeignKey("reactions.id"))
    molecule_id = db.Column(db.String, db.ForeignKey("molecules.id"))
    data = db.Column(db.JSON)


class Audit(db.Model):
    __tablename__ = "audit"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.String, db.ForeignKey("users.id"), nullable=False)
    reaction_id = db.Column(db.String)
    action = db.Column(db.String)
    created = db.Column(db.String, default=now)
    details = db.Column(db.JSON)


@app.cli.command("init-db")
def init_db():
    db.session.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    db.create_all()
    name = os.getenv("ADMIN_NAME", "管理员")
    if not db.session.scalar(db.select(User).filter_by(name=name)):
        db.session.add(
            User(
                name=name,
                role="admin",
                password=generate_password_hash(os.environ["ADMIN_PASSWORD"]),
            )
        )
    db.session.commit()
    print("数据库已就绪")


def auth(admin=False):
    def deco(fn):
        @wraps(fn)
        def wrapped(*a, **kw):
            u = db.session.get(User, session.get("uid", ""))
            if not u:
                abort(401, description="请先登录")
            if admin and u.role != "admin":
                abort(403, description="需要管理员权限")
            if request.method not in ("GET", "HEAD") and not secrets.compare_digest(
                request.headers.get("X-CSRF-Token", ""), session.get("csrf", "!")
            ):
                abort(403, description="登录已过期，请重新登录")
            return fn(u, *a, **kw)

        return wrapped

    return deco


def audit(u, r, action, details=None):
    db.session.add(
        Audit(
            user_id=u.id,
            reaction_id=r.id if r else None,
            action=action,
            details=details,
        )
    )


@app.errorhandler(400)
@app.errorhandler(401)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(409)
@app.errorhandler(413)
@app.errorhandler(422)
def error(e):
    return jsonify(error=e.description), e.code


@app.after_request
def headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
def index():
    return render_template("index.html")


@app.post("/api/login")
def login():
    b = request.get_json() or {}
    name = str(b.get("name", "")).strip()[:80]
    if not name:
        abort(400, description="请输入姓名")
    role = b.get("role")
    password = str(b.get("password", ""))
    u = db.session.scalar(db.select(User).filter_by(name=name))
    if role == "admin":
        if not u or u.role != "admin" or not check_password_hash(u.password, password):
            abort(403, description="姓名或密码不正确")
    elif role == "annotator":
        if not os.environ.get("INVITE_CODE") or not secrets.compare_digest(
            str(b.get("invite", "")), os.environ["INVITE_CODE"]
        ):
            abort(403, description="邀请码不正确")
        if u and u.role != "annotator":
            abort(403, description="该姓名属于管理员，请切换身份")
        if not u:
            u = User(
                name=name,
                role="annotator",
                password=generate_password_hash(secrets.token_urlsafe(32)),
            )
            db.session.add(u)
            db.session.commit()
    else:
        abort(400, description="请选择登录身份")
    session.clear()
    session["uid"] = u.id
    session["csrf"] = secrets.token_urlsafe(32)
    session.permanent = b.get("remember") is True
    return jsonify(name=u.name, role=u.role, csrf=session["csrf"])


@app.get("/api/me")
@auth()
def me(u):
    return jsonify(name=u.name, role=u.role, csrf=session["csrf"])


@app.post("/api/logout")
@auth()
def logout(u):
    session.clear()
    return jsonify(ok=True)


def doc_for(u, did):
    d = db.get_or_404(Document, did)
    if u.role != "admin" and not db.session.scalar(
        db.select(Reaction.id)
        .filter_by(document_id=did)
        .where(Reaction.status.notin_(["candidate", "archived", "excluded"]))
        .limit(1)
    ):
        abort(403)
    return d


@app.get("/api/documents")
@auth()
def documents(u):
    q = db.select(Document).order_by(Document.created.desc())
    if u.role != "admin":
        q = q.where(
            Document.id.in_(
                db.select(Reaction.document_id).where(
                    Reaction.status.notin_(["candidate", "archived", "excluded"])
                )
            )
        )
    return jsonify(
        [
            dict(id=d.id, title=d.title, pages=d.pages, doi=d.doi)
            for d in db.session.scalars(q)
        ]
    )


@app.patch("/api/documents/<did>")
@auth(admin=True)
def update_document(u, did):
    b = request.get_json() or {}
    title = b.get("title")
    doi = b.get("doi", "")
    if not isinstance(title, str) or not title.strip() or len(title) > 2000:
        abort(400, description="请填写文献标题（不超过2000字）")
    if not isinstance(doi, str) or len(doi) > 500:
        abort(400, description="DOI 格式不正确")
    doi = re.sub(
        r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", doi.strip(), flags=re.I
    )
    if doi and not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        abort(
            400, description="请输入 10.xxxx/… 格式的 DOI，也可留空；支持粘贴 DOI 链接"
        )
    d = db.session.scalar(db.select(Document).filter_by(id=did).with_for_update())
    if not d:
        abort(404, description="文献不存在")
    before = dict(title=d.title, doi=d.doi or "")
    if b.get("previous") != before:
        abort(409, description="文献信息已被其他页面修改，请关闭窗口并刷新后重试")
    d.title = title.strip()
    d.doi = doi
    audit(
        u,
        None,
        "document_metadata_edit",
        dict(document_id=did, before=before, after=dict(title=d.title, doi=d.doi)),
    )
    db.session.commit()
    return jsonify(id=d.id, title=d.title, doi=d.doi)


def find_molecules(obj):
    if isinstance(obj, dict):
        if any(k in obj for k in ("smiles_expanded", "smiles_unexpanded", "smiles")):
            yield obj
        else:
            for v in obj.values():
                yield from find_molecules(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from find_molecules(v)


def source_molecule_rows(obj, pages):
    if isinstance(obj, dict) and obj.get("schema") == "photochem-prefill-v1":
        raise ValueError("这里需要 MinerU 原始分子 JSON，不是整理后的预填 JSON")
    for m in find_molecules(obj):
        idx = m.get("page_idx")
        box = m.get("bbox_normalized")
        if type(idx) is not int or not 0 <= idx < pages:
            continue
        if not isinstance(box, list) or len(box) != 4:
            continue
        if not all(type(v) in (int, float) and 0 <= v <= 1 for v in box):
            continue
        if not (box[0] < box[2] and box[1] < box[3]):
            continue
        yield dict(
            label=str(
                m.get("mol_idt") or m.get("mol_id") or m.get("label") or "未编号"
            ),
            smiles=m.get("smiles_expanded")
            or m.get("smiles")
            or m.get("smiles_unexpanded")
            or "",
            page=idx + 1,
            bbox=box,
            original=m,
        )


@app.post("/api/documents/<did>/source-molecules")
@auth(admin=True)
def supplement_source_molecules(u, did):
    d = db.session.execute(
        db.select(Document).filter_by(id=did).with_for_update()
    ).scalar_one_or_none() or abort(404)
    f = request.files.get("json")
    if not f:
        abort(400, description="请选择此文献的 MinerU 原始分子 JSON")
    try:
        raw = f.read()
        rows = list(source_molecule_rows(json.loads(raw), d.pages))
    except (ValueError, TypeError) as exc:
        abort(400, description=str(exc))
    if not rows:
        abort(
            400,
            description="没有有效的 page_idx 与 bbox_normalized；请检查是否选择了原始 molecule-info JSON 及对应文献",
        )

    # Append source occurrences only; never rewrite curated structures or reaction references.
    def key(label, smiles, page, box):
        return (label, smiles, page, tuple(box or []))

    existing = list(db.session.scalars(db.select(Molecule).filter_by(document_id=did)))
    seen = {key(m.label, m.smiles, m.page, m.bbox) for m in existing}
    added = 0
    for row in rows:
        k = key(row["label"], row["smiles"], row["page"], row["bbox"])
        if k in seen:
            continue
        seen.add(k)
        db.session.add(Molecule(document_id=did, **row))
        added += 1
    (ROOT / did / ("source-molecules-" + uid() + ".json")).write_bytes(raw)
    audit(
        u,
        None,
        "supplement_source_molecules",
        dict(document_id=did, added=added, valid_regions=len(rows)),
    )
    db.session.commit()
    return jsonify(added=added, valid_regions=len(rows))


@app.post("/api/documents")
@auth(admin=True)
def upload(u):
    pdf = request.files.get("pdf")
    md = request.files.get("md")
    js = [
        f
        for key in ("json", "mineru_json", "prefill_json")
        for f in request.files.getlist(key)
        if f.filename
    ]
    if not pdf or not md or not js:
        abort(400, description="请选择 PDF、Markdown 和整理后的 JSON")
    raw_pdf = pdf.read()
    try:
        with fitz.open(stream=raw_pdf, filetype="pdf") as f:
            if f.needs_pass:
                raise ValueError()
            pages = len(f)
        mdtext = md.read().decode("utf-8-sig")
        raws = [f.read() for f in js]
        parsed = [json.loads(r) for r in raws]
    except Exception:
        abort(400, description="文件格式错误或 PDF 加密")
    prepared = [
        obj
        for obj in parsed
        if isinstance(obj, dict) and obj.get("schema") == "photochem-prefill-v1"
    ]
    if len(prepared) > 1:
        abort(400, description="每篇文献只上传一个整理后的预填 JSON")
    # Legacy MinerU uploads remain supported, but are not treated as reaction prefill.
    try:
        for package in prepared:
            validate_prefill(
                package,
                pages,
                request.form.get("doi", ""),
                hashlib.sha256(raw_pdf).hexdigest(),
            )
    except ValueError as exc:
        abort(400, description=str(exc))
    did = uid()
    folder = ROOT / did
    folder.mkdir()
    (folder / "source.pdf").write_bytes(raw_pdf)
    (folder / "source.md").write_text(mdtext, encoding="utf-8")
    for i, raw in enumerate(raws):
        (folder / f"extract_{i}.json").write_bytes(raw)
    assets = folder / "assets"
    assets.mkdir()
    for asset in request.files.getlist("images"):
        # 文件夹上传保留相对 images/...；拒绝路径穿越，仅接受位图
        rel = Path(asset.filename.replace("\\", "/"))
        if (
            rel.is_absolute()
            or ".." in rel.parts
            or rel.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp")
        ):
            continue
        dest = assets / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        asset.save(dest)
    d = Document(
        id=did,
        title=request.form.get("title", "").strip() or Path(pdf.filename).stem,
        doi=request.form.get("doi", "").strip(),
        md=mdtext,
        pages=pages,
    )
    db.session.add(d)
    # Insert the parent before adding children: these mappers have no ORM
    # relationships to order their inserts. Flush keeps the upload transactional.
    db.session.flush()
    chunks = re.split(r"(?=^#{1,6}\s)", mdtext, flags=re.M)
    for i, c in enumerate(chunks):
        if c.strip():
            db.session.add(Chunk(document_id=did, anchor=f"section-{i}", body=c))
    seen = set()
    count = 0
    for obj in parsed:
        for m in find_molecules(obj):
            s = (
                m.get("smiles_expanded")
                or m.get("smiles")
                or m.get("smiles_unexpanded")
                or ""
            )
            page = m.get("page_idx")
            page = page + 1 if isinstance(page, int) and 0 <= page < pages else None
            if obj in prepared:
                page = None
                if not s:
                    continue
            label = str(
                m.get("mol_idt") or m.get("mol_id") or m.get("label") or "未编号"
            )
            key = (s, page, label, str(m.get("bbox_normalized")))
            if key in seen:
                continue
            seen.add(key)
            count += 1
            db.session.add(
                Molecule(
                    document_id=did,
                    label=label,
                    smiles=s,
                    page=page,
                    bbox=m.get("bbox_normalized"),
                    original=m,
                )
            )
    db.session.flush()
    if prepared:
        (folder / "prefill.json").write_text(
            json.dumps(prepared[0], ensure_ascii=False), encoding="utf-8"
        )
    generated = 0  # 管理员先拆任务，再显式预填写
    audit(u, None, "upload", {"document_id": did, "molecules": count})
    db.session.commit()
    return jsonify(id=did, molecules=count, pages=pages, tasks=generated)


def generate_tasks(d, regroup=False):
    existing = list(
        db.session.scalars(
            db.select(Reaction).filter_by(document_id=d.id).with_for_update()
        )
    )
    count = 0
    with fitz.open(ROOT / d.id / "source.pdf") as pdf:
        molecules = list(
            db.session.scalars(db.select(Molecule).filter_by(document_id=d.id))
        )
        for candidate in candidates(d.md, pdf, molecules):
            siblings = [
                r
                for r in existing
                if r.locator.lower() == candidate["locator"].lower()
                and r.status != "archived"
            ]
            grouped = next(
                (r for r in siblings if (r.data or {}).get("schema") == "group-v4"),
                None,
            )
            if grouped:
                data = dict(grouped.data)
                info = dict(data.get("_import", {}))
                if not info.get("manual_crop"):
                    info["crop"] = candidate.get("crop")
                    grouped.page = candidate["page"]
                info["source"] = candidate["source"]
                data["_import"] = info
                grouped.data = data
                grouped.revision += 1
                continue
            # Preserve any human work. Only pristine auto-generated entries may
            # be archived automatically; history and computations remain intact.
            if any(
                r.owner_id
                or r.status not in ("candidate", "available")
                or (r.revision and not regroup)
                or not (r.data or {}).get("_import")
                for r in siblings
            ):
                for old in siblings:
                    data = dict(old.data or {})
                    info = dict(data.get("_import", {}))
                    if not info.get("manual_crop"):
                        info["crop"] = candidate.get("crop")
                        info["source"] = candidate["source"]
                        data["_import"] = info
                        old.data = data
                        old.revision += 1
                continue
            for old in siblings:
                old.status = "archived"
                old.revision += 1
            chunk = Chunk(
                id=uid(),
                document_id=d.id,
                anchor=candidate["locator"],
                body=candidate["source"],
            )
            db.session.add(chunk)
            db.session.flush()
            records = [
                dict(row, record_id=uid()) for row in candidate.get("records", [])
            ]
            if regroup and siblings:
                # Keep existing edited rows as child records, rather than silently
                # replacing their fields with a fresh extraction.
                preserved = []
                for old in siblings:
                    if (old.data or {}).get("_import", {}).get("group_only"):
                        continue
                    row = {k: v for k, v in (old.data or {}).items() if k != "_import"}
                    row.update(
                        record_id=old.id,
                        entry_label=old.label,
                        _source_row=(old.data or {})
                        .get("_import", {})
                        .get("row_text", ""),
                    )
                    preserved.append(row)
                if preserved:
                    records = preserved
            data = {
                "schema": "group-v4",
                "records": records,
                "components": [],
                "_import": {
                    "group_only": False,
                    "source": candidate["source"],
                    "reviewed": False,
                    "crop": candidate.get("crop"),
                },
            }
            r = Reaction(
                id=uid(),
                document_id=d.id,
                label=candidate["locator"],
                page=candidate["page"],
                locator=candidate["locator"],
                status="candidate",
                data=data,
            )
            db.session.add(r)
            db.session.flush()
            db.session.add(Evidence(reaction_id=r.id, chunk_id=chunk.id))
            count += 1
    return count


@app.post("/api/documents/<did>/split")
@auth(admin=True)
def split_document(u, did):
    d = db.session.execute(
        db.select(Document).filter_by(id=did).with_for_update()
    ).scalar_one_or_none() or abort(404)
    count = generate_tasks(d, regroup=(request.get_json() or {}).get("regroup") is True)
    audit(u, None, "auto_split", {"document_id": did, "count": count})
    db.session.commit()
    return jsonify(tasks=count)


@app.delete("/api/documents/<did>")
@auth(admin=True)
def delete_document(u, did):
    d = db.session.execute(
        db.select(Document).filter_by(id=did).with_for_update()
    ).scalar_one_or_none() or abort(404)
    if (request.get_json() or {}).get("title") != d.title:
        abort(400, description="请输入完整文献标题确认删除")
    if db.session.execute(text("SELECT to_regclass('rag_demo.documents')")).scalar():
        if db.session.execute(
            text("SELECT 1 FROM rag_demo.documents WHERE document_id=:id"), {"id": did}
        ).scalar():
            abort(
                409, description="该文献已入 RAG 库，请先在已入库列表移除，再删除原文献"
            )
    rids = db.select(Reaction.id).where(Reaction.document_id == did)
    mids = db.select(Molecule.id).where(Molecule.document_id == did)
    db.session.execute(
        db.delete(Computation).where(
            (Computation.reaction_id.in_(rids)) | (Computation.molecule_id.in_(mids))
        )
    )
    db.session.execute(db.delete(Evidence).where(Evidence.reaction_id.in_(rids)))
    db.session.execute(db.delete(Reaction).where(Reaction.document_id == did))
    db.session.execute(db.delete(Molecule).where(Molecule.document_id == did))
    db.session.execute(db.delete(Chunk).where(Chunk.document_id == did))
    audit(u, None, "delete_document", {"document_id": did, "title": d.title})
    db.session.delete(d)
    db.session.commit()
    warning = ""
    try:
        shutil.rmtree(ROOT / did)
    except FileNotFoundError:
        pass
    except OSError:
        warning = "数据库已删除；附件目录清理失败，请管理员检查上传目录。"
    return jsonify(ok=True, warning=warning)


@app.get("/api/documents/<did>/page/<int:page>")
@auth()
def page_image(u, did, page):
    d = doc_for(u, did)
    if not 1 <= page <= d.pages:
        abort(404)
    with fitz.open(ROOT / did / "source.pdf") as pdf:
        pix = pdf[page - 1].get_pixmap(matrix=fitz.Matrix(1.5, 1.5))
        return send_file(io.BytesIO(pix.tobytes("png")), mimetype="image/png")


def document_source_groups(d):
    # Presentation-only grouping; no changes to molecules, reactions or review status.
    digest = hashlib.sha256((ROOT / d.id / "source.pdf").read_bytes()).hexdigest()
    mapping_path = Path(__file__).with_name("source_groups.json")
    groups = []
    if mapping_path.is_file():
        try:
            groups = json.loads(mapping_path.read_text(encoding="utf-8")).get(
                digest, []
            )
        except (ValueError, TypeError):
            pass
    prepared = ROOT / d.id / "prefill.json"
    if prepared.is_file():
        try:
            package = json.loads(prepared.read_text(encoding="utf-8"))
            if package.get("document", {}).get(
                "pdf_sha256", ""
            ).lower() == digest and isinstance(package.get("source_groups"), list):
                groups = package["source_groups"]
        except (ValueError, TypeError, AttributeError):
            pass
    result = []
    if not isinstance(groups, list):
        return result
    for g in groups[:300]:
        if not isinstance(g, dict):
            continue
        b = g.get("bbox")
        page = g.get("page")
        members = g.get("members")
        if type(page) is not int or not 1 <= page <= d.pages:
            continue
        if (
            not isinstance(b, list)
            or len(b) != 4
            or not all(type(v) in (int, float) and 0 <= v <= 1 for v in b)
        ):
            continue
        if not (b[0] < b[2] and b[1] < b[3]):
            continue
        if not isinstance(members, list) or not members or len(members) > 300:
            continue
        if not all(isinstance(x, str) and 0 < len(x) <= 100 for x in members):
            continue
        try:
            locator = prefill_anchor(g.get("locator", ""))
        except ValueError:
            continue
        result.append(
            dict(
                id=str(g.get("id", len(result)))[:100],
                title=str(g.get("title", "公共骨架"))[:200],
                page=page,
                bbox=b,
                locator=locator,
                members=members,
            )
        )
    return result


@app.get("/api/documents/<did>")
@auth()
def document(u, did):
    d = doc_for(u, did)
    doc_chunks = list(db.session.scalars(db.select(Chunk).filter_by(document_id=did)))
    html = "".join(
        '<section id="chunk-'
        + c.id
        + '">'
        + markdown.markdown(c.body, extensions=["tables", "fenced_code"])
        + "</section>"
        for c in doc_chunks
    )

    # 文献图片只能从本次上传附件读取，不能执行 HTML 或外部请求
    def image_replace(m):
        path = m.group(1)
        if "://" in path or path.startswith("/"):
            return 'src=""'
        return 'src="api/documents/' + did + "/assets/" + quote(path.lstrip("./")) + '"'

    html = re.sub(r'src="([^"]*)"', image_replace, html)
    tags = set(bleach.sanitizer.ALLOWED_TAGS) | {
        "p",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "table",
        "thead",
        "tbody",
        "tr",
        "td",
        "th",
        "img",
        "pre",
        "hr",
        "br",
        "sub",
        "sup",
        "section",
    }
    html = bleach.clean(
        html,
        tags=tags,
        attributes={"img": ["src", "alt"], "a": ["href", "title"], "section": ["id"]},
        protocols=["https", "http"],
    )
    return jsonify(
        id=d.id,
        title=d.title,
        doi=d.doi or "",
        pages=d.pages,
        html=html,
        source_groups=document_source_groups(d),
        chunks=[
            dict(id=c.id, anchor=c.anchor, label=c.body[:110])
            for c in db.session.scalars(db.select(Chunk).filter_by(document_id=did))
        ],
        molecules=[
            dict(
                id=m.id,
                label=m.label,
                smiles=m.smiles,
                page=m.page,
                has_crop=bool(m.bbox and m.page),
                bbox=m.bbox,
                source_order=molecule_source_order(m),
            )
            for m in sorted(
                db.session.scalars(db.select(Molecule).filter_by(document_id=did)),
                key=lambda m: (molecule_source_order(m), natural_key(m.label), m.id),
            )
        ],
    )


@app.get("/api/documents/<did>/pdf")
@auth()
def pdf(u, did):
    doc_for(u, did)
    return send_file(ROOT / did / "source.pdf", mimetype="application/pdf")


@app.get("/api/documents/<did>/assets/<path:path>")
@auth()
def asset(u, did, path):
    doc_for(u, did)
    base = (ROOT / did / "assets").resolve()
    p = (base / path).resolve()
    if (
        not p.is_relative_to(base)
        or p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp")
        or not p.is_file()
    ):
        abort(404)
    return send_file(p)


@app.get("/api/molecules/<mid>/image")
@auth()
def molecule_image(u, mid):
    m = db.get_or_404(Molecule, mid)
    doc_for(u, m.document_id)
    if request.args.get("source") == "1" and m.page and m.bbox:
        try:
            with fitz.open(ROOT / m.document_id / "source.pdf") as pdf:
                p = pdf[m.page - 1]
                b = m.bbox
                rect = (
                    fitz.Rect(
                        float(b[0]) * p.rect.width,
                        float(b[1]) * p.rect.height,
                        float(b[2]) * p.rect.width,
                        float(b[3]) * p.rect.height,
                    )
                    & p.rect
                )
                pix = p.get_pixmap(matrix=fitz.Matrix(2, 2), clip=rect)
                return send_file(io.BytesIO(pix.tobytes("png")), mimetype="image/png")
        except Exception:
            abort(422, description="截图坐标不可用，请查看原文")
    mol = Chem.MolFromSmiles(m.smiles or "")
    if mol is None:
        abort(422, description="SMILES 无法解析，请看原文截图")
    im = Draw.MolToImage(mol, size=(300, 180))
    out = io.BytesIO()
    im.save(out, format="PNG")
    out.seek(0)
    return send_file(out, mimetype="image/png")


@app.post("/api/structures/preview")
@auth()
def structure_preview(u):
    b = request.get_json(silent=True) or {}
    smiles = str(b.get("smiles", "")).strip()
    if not smiles or len(smiles) > 8000:
        abort(400, description="请填写有效长度的 SMILES")
    params = Chem.SmilesParserParams()
    params.removeHs = False
    mol = Chem.MolFromSmiles(smiles, params)
    if mol is None:
        abort(400, description="SMILES 无法解析，请对照原文纠正；不会替换为旧图")
    out = io.BytesIO()
    Draw.MolToImage(mol, size=(420, 240)).save(out, format="PNG")
    return jsonify(
        image="data:image/png;base64," + base64.b64encode(out.getvalue()).decode(),
        charge=Chem.GetFormalCharge(mol),
        molblock=Chem.MolToMolBlock(mol),
        warning="RDKit 可解析不代表结构与原文一致，请核对电荷、连接和立体化学。",
    )


def natural_key(value):
    return tuple(
        (0, int(p)) if p.isdigit() else (1, p.lower())
        for p in re.split(r"(\d+)", str(value or ""))
    )


def molecule_source_order(m):
    b = m.bbox
    if (
        isinstance(b, list)
        and len(b) == 4
        and all(isinstance(v, (int, float)) for v in b)
    ):
        return [m.page or 10**9, 0 if b[0] < 0.5 else 1, b[1], b[0]]
    return [m.page or 10**9, 2, 10**9, 0]


def task_source_orders(rows):
    # task-list-no-pdf-v31
    # Listing must not open PDFs; use saved page and natural caption numbers.
    orders = {}
    for row in rows:
        page = row.page if isinstance(row.page, int) and row.page > 0 else 10**9
        locator = str(row.locator or "")
        match = re.search(
            r"(Table|Scheme|Fig(?:ure)?[.]?)\s*(\d+)([A-Za-z]?)", locator, re.I
        )
        if match:
            kind = match[1].lower().rstrip(".")
            family = 0 if kind == "table" else 1 if kind == "scheme" else 2
            suffix = ord(match[3].lower()) - 96 if match[3] else 0
            orders[row.id] = [page, family, int(match[2]), suffix]
        else:
            orders[row.id] = [page, 3, 10**9, 0]
    return orders


def serialize(r, u):
    ids, primary, original = evidence_for(r)
    result = dict(
        id=r.id,
        document_id=r.document_id,
        label=r.label,
        page=r.page,
        locator=r.locator,
        status=r.status,
        data=r.data,
        revision=r.revision,
        feedback=r.feedback,
        mine=r.owner_id == u.id,
        chunk_ids=ids,
        primary_chunk_ids=primary,
        stored_chunk_ids=original,
    )
    if u.role == "admin":
        result["owner"] = db.session.get(User, r.owner_id).name if r.owner_id else None
    return result


@app.get("/api/tasks")
@auth()
def tasks(u):
    q = db.select(Reaction).where(Reaction.status != "archived")
    if u.role != "admin":
        q = q.where(Reaction.status != "excluded").where(
            (Reaction.status == "available") | (Reaction.owner_id == u.id)
        )
    rows = list(db.session.scalars(q))
    orders = task_source_orders(rows)
    rows.sort(key=lambda r: (r.document_id, orders[r.id], natural_key(r.label), r.id))
    return jsonify([dict(serialize(r, u), source_order=orders[r.id]) for r in rows])


@app.post("/api/tasks")
@auth(admin=True)
def create_task(u):
    b = request.get_json()
    d = db.get_or_404(Document, b.get("document_id"))
    label = str(b.get("label", "")).strip()
    locator = str(b.get("locator", "")).strip()
    page = b.get("page")
    if (
        not label
        or not locator
        or not isinstance(page, int)
        or not 1 <= page <= d.pages
    ):
        abort(400, description="需要条目名称、Scheme/Table 及有效页码")
    r = Reaction(
        document_id=d.id,
        label=label,
        page=page,
        locator=locator,
        status="candidate",
        data={"schema": "group-v4", "records": [], "components": []},
    )
    db.session.add(r)
    db.session.flush()
    chunk_ids = list(
        db.session.scalars(
            db.select(Chunk.id).filter_by(document_id=d.id, anchor=locator)
        )
    )
    if not chunk_ids:
        c = Chunk(
            id=uid(),
            document_id=d.id,
            anchor=locator,
            body=f"{locator} · PDF page {page}",
        )
        db.session.add(c)
        db.session.flush()
        chunk_ids = [c.id]
    for cid in chunk_ids:
        db.session.add(Evidence(reaction_id=r.id, chunk_id=cid))
    audit(u, r, "create")
    db.session.commit()
    return jsonify(serialize(r, u))


def locked(rid):
    return db.session.execute(
        db.select(Reaction).filter_by(id=rid).with_for_update()
    ).scalar_one_or_none() or abort(404)


@app.get("/api/annotators")
@auth(admin=True)
def annotators(u):
    return jsonify(
        [
            dict(id=x.id, name=x.name)
            for x in db.session.scalars(
                db.select(User).filter_by(role="annotator").order_by(User.name)
            )
        ]
    )


@app.post("/api/tasks/batch")
@auth(admin=True)
def batch_tasks(u):
    b = request.get_json() or {}
    items = b.get("items", [])
    if not isinstance(items, list) or not 1 <= len(items) <= 500:
        abort(400, description="请选择1–500条任务")
    if any(not isinstance(i, dict) or not isinstance(i.get("id"), str) for i in items):
        abort(400, description="任务格式无效")
    if len({i["id"] for i in items}) != len(items):
        abort(400)
    action = b.get("action")
    if action not in ("publish", "approve", "exclude", "require"):
        abort(400)
    owner = None
    if b.get("owner_id"):
        owner = db.session.get(User, b["owner_id"])
        if not owner or owner.role != "annotator":
            abort(400, description="标注人员无效")
    rows = []
    # Deterministic lock order and one transaction: no partially applied batch.
    for item in sorted(items, key=lambda x: x["id"]):
        r = locked(item["id"])
        if r.revision != item.get("revision"):
            abort(409, description=f"{r.label}已更新，请刷新后重新选择")
        if action == "publish":
            if r.status not in ("candidate", "available"):
                abort(409, description=f"{r.label}不可发布或分配")
            if (r.data or {}).get("_import", {}).get("group_only"):
                abort(400, description=f"{r.label}仍是图组，请先拆分")
            info = (r.data or {}).get("_import", {})
            if info.get("scope_candidate") and not info.get("reviewed"):
                abort(
                    400,
                    description=f"{r.label}是按分子编号提出的候选，请先核对为独立反应并勾选保存",
                )
        elif action == "exclude":
            if r.status not in ("candidate", "available", "excluded") or r.owner_id:
                abort(
                    409,
                    description=f"{r.label}已有人处理，不能直接排除；请先保留并完成审核",
                )
        elif action == "require":
            if r.status not in ("excluded", "candidate", "available"):
                abort(409, description=f"{r.label}已进入标注流程，无需恢复")
        else:
            if r.status != "submitted":
                abort(409, description=f"{r.label}不是待审核状态")
            validate_data({"data": r.data}, True)
        rows.append(r)
    for r in rows:
        if action == "publish":
            r.status = "draft" if owner else "available"
            r.owner_id = owner.id if owner else None
        elif action == "exclude":
            r.status = "excluded"
        elif action == "require":
            if r.status == "excluded":
                r.status = "candidate"
        else:
            r.status = "approved"
        r.revision += 1
        audit(u, r, "batch_" + action, {"owner_id": r.owner_id, "revision": r.revision})
    db.session.commit()
    return jsonify(count=len(rows))


@app.post("/api/tasks/<rid>/publish")
@auth(admin=True)
def publish(u, rid):
    r = locked(rid)
    b = request.get_json() or {}
    if r.status != "candidate" or b.get("revision") != r.revision:
        abort(409, description="任务状态已变化")
    if (r.data or {}).get("_import", {}).get("group_only"):
        abort(
            400, description="这是待拆分图组，请用“补充条目”创建独立反应，再删除图组。"
        )
    info = (r.data or {}).get("_import", {})
    if info.get("scope_candidate") and not info.get("reviewed"):
        abort(400, description="请先核对该编号属于独立反应，并勾选确认后保存")
    r.status = "available"
    r.revision += 1
    audit(u, r, "publish")
    db.session.commit()
    return jsonify(serialize(r, u))


@app.post("/api/tasks/<rid>/crop")
@auth(admin=True)
def set_crop(u, rid):
    r = locked(rid)
    b = request.get_json() or {}
    box = b.get("box")
    if box is not None:
        if (
            not isinstance(box, list)
            or len(box) != 4
            or any(type(v) not in (int, float) or not 0 <= v <= 1 for v in box)
        ):
            abort(400, description="截图坐标无效")
        if box[2] - box[0] < 0.02 or box[3] - box[1] < 0.02:
            abort(400, description="截图区域太小")
    if b.get("revision") != r.revision:
        abort(409, description="任务已更新，请重新选择任务")
    # Crop is presentation metadata. Apply to the same Table/Scheme and page.
    siblings = list(
        db.session.scalars(
            db.select(Reaction)
            .filter_by(document_id=r.document_id, locator=r.locator, page=r.page)
            .with_for_update()
        )
    )
    for item in siblings:
        data = dict(item.data or {})
        info = dict(data.get("_import", {}))
        info["crop"] = box
        info["manual_crop"] = True
        data["_import"] = info
        item.data = data
        item.revision += 1
    audit(u, r, "set_crop", {"box": box})
    db.session.commit()
    return jsonify(ok=True)


@app.get("/api/tasks/<rid>/image")
@auth()
def task_image(u, rid):
    r = db.get_or_404(Reaction, rid)
    doc_for(u, r.document_id)
    with fitz.open(ROOT / r.document_id / "source.pdf") as pdf:
        p = pdf[r.page - 1]
        box = (r.data or {}).get("_import", {}).get("crop")
        clip = (
            fitz.Rect(
                box[0] * p.rect.width,
                box[1] * p.rect.height,
                box[2] * p.rect.width,
                box[3] * p.rect.height,
            )
            if box
            else p.rect
        )
        pix = p.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), clip=clip)
        return send_file(io.BytesIO(pix.tobytes("png")), mimetype="image/png")


@app.get("/api/tasks/<rid>/source")
@auth()
def task_source(u, rid):
    r = db.get_or_404(Reaction, rid)
    doc_for(u, r.document_id)
    body = (r.data or {}).get("_import", {}).get("source", "")
    html = markdown.markdown(body, extensions=["tables"])

    # Resolve CDN references only to administrator-uploaded local files.
    def replace(m):
        from urllib.parse import urlparse, unquote

        name = Path(unquote(urlparse(m.group(1)).path)).name
        files = [
            p
            for p in (ROOT / r.document_id / "assets").rglob("*")
            if p.is_file() and p.name == name
        ]
        if len(files) != 1:
            return 'src="" alt="未上传此附图，请查看 PDF 原文"'
        rel = files[0].relative_to(ROOT / r.document_id / "assets").as_posix()
        return 'src="api/documents/' + r.document_id + "/assets/" + quote(rel) + '"'

    html = re.sub(r'src="([^"]*)"', replace, html)
    html = bleach.clean(
        html,
        tags=set(bleach.sanitizer.ALLOWED_TAGS)
        | {"p", "table", "thead", "tbody", "tr", "th", "td", "img", "br", "sup", "sub"},
        attributes={"img": ["src", "alt"]},
    )
    return jsonify(html=html)


@app.delete("/api/tasks/<rid>")
@auth(admin=True)
def delete_task(u, rid):
    r = locked(rid)
    if (request.get_json() or {}).get("revision") != r.revision:
        abort(409, description="任务已更新，请刷新")
    db.session.execute(db.delete(Evidence).where(Evidence.reaction_id == rid))
    db.session.execute(db.delete(Computation).where(Computation.reaction_id == rid))
    audit(u, r, "delete_task", {"label": r.label, "document_id": r.document_id})
    db.session.delete(r)
    db.session.commit()
    return jsonify(ok=True)


@app.post("/api/tasks/<rid>/claim")
@auth()
def claim(u, rid):
    if u.role != "annotator":
        abort(403, description="请用标注账号认领")
    r = locked(rid)
    if r.status != "available":
        abort(409, description="任务已被认领")
    r.owner_id = u.id
    r.status = "draft"
    r.revision += 1
    audit(u, r, "claim")
    db.session.commit()
    return jsonify(serialize(r, u))


FIELDS = [
    "reaction_type",
    "solvent",
    "base",
    "additives",
    "wavelength",
    "light",
    "temperature",
    "time",
    "ratio",
    "scale",
    "atmosphere",
    "yield",
    "yield_type",
    "outcome",
    "ee",
    "er",
    "dr",
    "regioselectivity",
    "byproducts",
    "notes",
]


def validate_data(b, submit=False):
    data = b.get("data")
    if isinstance(data, dict) and data.get("schema") == "group-v4":
        rows = data.get("records", [])
        if not isinstance(rows, list) or len(rows) > 500 or (submit and not rows):
            abort(400, description="请添加至少一条反应；每组最多500条")
        clean = {"schema": "group-v4", "records": [], "components": []}
        seen = set()
        for i, row in enumerate(rows):
            if not isinstance(row, dict):
                abort(400, description="反应模块格式错误")
            record_id = str(row.get("record_id", ""))
            try:
                uuid.UUID(record_id)
            except ValueError:
                abort(400, description="反应模块ID无效，请刷新")
            if record_id in seen:
                abort(400, description="反应模块ID重复")
            seen.add(record_id)
            value = validate_data(
                {"data": {k: v for k, v in row.items() if k != "schema"}}, submit
            )
            value.update(
                record_id=record_id,
                entry_label=str(row.get("entry_label", "")).strip()[:200],
                _source_row=str(row.get("_source_row", ""))[:8000],
            )
            if submit and not value["entry_label"]:
                abort(400, description=f"第{i+1}条反应需要编号")
            clean["records"].append(value)
        return clean
    data = b.get("data")
    if not isinstance(data, dict):
        abort(400, description="表单格式错误")
    clean = {k: str(data.get(k, "")).strip()[:8000] for k in FIELDS}
    components = data.get("components", [])
    if not isinstance(components, list) or len(components) > 100:
        abort(400)
    clean["components"] = []
    for c in components:
        if not isinstance(c, dict) or c.get("role") not in [
            "reactant",
            "product",
            "catalyst",
            "ligand",
            "reagent",
            "byproduct",
        ]:
            abort(400, description="分子角色无效")
        clean["components"].append(
            {
                k: str(c.get(k, ""))[:8000]
                for k in [
                    "molecule_id",
                    "role",
                    "label",
                    "smiles",
                    "amount",
                    "ratio",
                    "correction_note",
                    "smiles_original",
                    "structure_status",
                ]
            }
        )
    if submit:
        if not clean["reaction_type"] or not clean["outcome"]:
            abort(400, description="请填写反应类型及结果报告状态")
        if not any(c["role"] == "reactant" for c in clean["components"]):
            abort(400, description="请添加底物；未知结构可手动填编号并说明")
        for key, low, high in [("yield", 0, 100), ("ee", -100, 100)]:
            v = clean[key]
            if v:
                try:
                    n = float(v)
                except ValueError:
                    abort(400, description=f"{key} 填数值；trace、<5等填结果状态和备注")
                if not low <= n <= high:
                    abort(400, description=f"{key} 超出范围")
        if clean["outcome"] == "measured" and (
            not clean["yield"] or not clean["yield_type"]
        ):
            abort(400, description="定量产率需要数值及测量类型")
        if clean["yield_type"] == "转化率（不能视为产率）" and clean["yield"]:
            abort(400, description="转化率请填备注，不能录入产率数值")
        if clean["outcome"] == "zero" and clean["yield"] not in ("0", "0.0"):
            abort(400, description="明确零产率请填0")
        if (
            clean["outcome"] in ("trace", "less_than", "not_detected", "not_reported")
            and clean["yield"]
        ):
            abort(400, description="非精确产率请留空数值，在备注保留原文")
        if clean["outcome"] not in (
            "measured",
            "zero",
            "trace",
            "less_than",
            "not_detected",
            "not_reported",
        ):
            abort(400)
    return clean


@app.post("/api/tasks/<rid>/save")
@auth()
def save(u, rid):
    r = locked(rid)
    b = request.get_json()
    admin_candidate = u.role == "admin" and r.status == "candidate"
    admin_review = u.role == "admin" and r.status == "submitted"
    if not (admin_candidate or admin_review) and (
        r.owner_id != u.id or r.status not in ("draft", "rejected")
    ):
        abort(403, description="只能编辑本人草稿，或由管理员编辑待核对、待审核条目")
    before_data = r.data
    before_chunks = [
        e.chunk_id for e in Evidence.query.filter_by(reaction_id=r.id).all()
    ]
    if b.get("revision") != r.revision:
        abort(409, description="记录已更新，请刷新后再编辑")
    submit = b.get("submit") is True
    if admin_candidate and submit:
        abort(400, description="请先保存，再发布任务")
    if admin_review and submit:
        abort(400, description="审核修改请保存后点击审核通过")
    require_complete = submit or admin_review
    data = validate_data(b, require_complete)
    if "_import" in (r.data or {}):
        data["_import"] = dict(
            r.data["_import"], reviewed=bool(b.get("prefill_reviewed"))
        )
        if require_complete and not data["_import"]["reviewed"]:
            abort(400, description="请核对预填值及该行条件改动后勾选确认")
    for c in [
        c for row in data.get("records", [data]) for c in row.get("components", [])
    ]:
        if c["molecule_id"]:
            m = db.session.get(Molecule, c["molecule_id"])
            if not m or m.document_id != r.document_id:
                abort(400, description="分子不属于当前文献")
            c["smiles_original"] = m.smiles or ""
        else:
            c["smiles_original"] = ""
        c["structure_status"] = (
            ("corrected" if c["smiles"] != c["smiles_original"] else "extracted")
            if c["molecule_id"]
            else "manual"
        )
        if not c["smiles"]:
            c["structure_status"] = "unresolved"
        if (
            require_complete
            and c["structure_status"] == "corrected"
            and not c["correction_note"].strip()
        ):
            abort(400, description="修改提取的 SMILES 后请填写纠正依据")
    ids = list(set(b.get("chunk_ids", [])))
    for cid in ids:
        c = db.session.get(Chunk, cid)
        if not c or c.document_id != r.document_id:
            abort(400, description="证据不属于当前文献")
    ids, _, _ = evidence_for(r, ids, strict=True)
    if require_complete and not ids:
        abort(400, description="至少选择一个文献证据片段")
    db.session.execute(db.delete(Evidence).where(Evidence.reaction_id == r.id))
    for cid in ids:
        db.session.add(Evidence(reaction_id=r.id, chunk_id=cid))
    r.data = data
    r.revision += 1
    r.status = (
        "submitted"
        if admin_review
        else ("candidate" if admin_candidate else ("submitted" if submit else "draft"))
    )
    details = {"revision": r.revision, "data": data, "chunk_ids": ids}
    if admin_review:
        details.update(before_data=before_data, before_chunk_ids=before_chunks)
    audit(
        u,
        r,
        "review_edit" if admin_review else ("submit" if submit else "save"),
        details,
    )
    sync_report = {"updated_components": 0, "skipped_components": 0}
    requested = b.get("sync_labels", [])
    if not isinstance(requested, list) or len(requested) > 100:
        abort(400, description="同步编号格式错误")
    selected = {}
    for label in requested:
        label = str(label).strip()
        matches = [
            c
            for row in data.get("records", [data])
            for c in row.get("components", [])
            if c.get("label", "").strip() == label
        ]
        values = {(c.get("smiles", ""), c.get("correction_note", "")) for c in matches}
        if len(values) != 1:
            abort(
                400, description=f"{label} 在当前任务存在不同结构或原因，请先统一后同步"
            )
        smiles, reason = next(iter(values))
        if not smiles or Chem.MolFromSmiles(smiles) is None:
            abort(400, description=f"{label} 的 SMILES 无效")
        if not reason.strip():
            abort(400, description=f"同步 {label} 请填写修改原因")
        selected[label] = (smiles, reason)
    if selected:
        others = list(
            db.session.scalars(
                db.select(Reaction)
                .where(Reaction.document_id == r.document_id, Reaction.id != r.id)
                .order_by(Reaction.id)
                .with_for_update()
            )
        )
        for other in others:
            can_edit = (
                u.role == "admin" and other.status in ("candidate", "submitted")
            ) or (other.owner_id == u.id and other.status in ("draft", "rejected"))
            updated = json.loads(json.dumps(other.data or {}))
            changes = []
            for row in updated.get("records", [updated]):
                for c in row.get("components", []):
                    label = c.get("label", "").strip()
                    if label not in selected:
                        continue
                    smiles, reason = selected[label]
                    if c.get("smiles", "") == smiles:
                        continue
                    if not can_edit:
                        sync_report["skipped_components"] += 1
                        continue
                    changes.append(
                        {
                            "label": label,
                            "before": c.get("smiles", ""),
                            "after": smiles,
                            "reason": reason,
                        }
                    )
                    c["smiles"] = smiles
                    c["correction_note"] = reason
                    c["structure_status"] = (
                        "corrected" if c.get("molecule_id") else "manual"
                    )
            if changes:
                other.data = updated
                other.revision += 1
                audit(
                    u,
                    other,
                    "sync_numbered_structure",
                    {"source_task": r.id, "changes": changes},
                )
                sync_report["updated_components"] += len(changes)
    db.session.commit()
    response = serialize(r, u)
    response["sync_report"] = sync_report
    return jsonify(response)


@app.post("/api/tasks/<rid>/review")
@auth(admin=True)
def review(u, rid):
    r = locked(rid)
    b = request.get_json()
    if r.status != "submitted" or r.revision != b.get("revision"):
        abort(409, description="条目状态已变化")
    action = b.get("action")
    if action not in ("approve", "reject"):
        abort(400)
    feedback = str(b.get("feedback", "")).strip()
    if action == "reject" and not feedback:
        abort(400, description="请填写退回原因")
    if action == "approve":
        validate_data({"data": r.data}, True)
    r.status = "approved" if action == "approve" else "rejected"
    r.feedback = feedback
    r.revision += 1
    audit(u, r, action, {"feedback": feedback})
    db.session.commit()
    return jsonify(serialize(r, u))


@app.get("/api/tasks/<rid>/audit")
@auth(admin=True)
def history(u, rid):
    return jsonify(
        [
            dict(
                name=db.session.get(User, a.user_id).name,
                action=a.action,
                time=a.created,
                details=a.details,
            )
            for a in db.session.scalars(
                db.select(Audit).filter_by(reaction_id=rid).order_by(Audit.id)
            )
        ]
    )


def export_rows(scope, document_id=None):
    status = "submitted" if scope == "pending" else "approved"
    rows = []
    query = db.select(Reaction).filter_by(status=status).order_by(Reaction.id)
    if document_id:
        query = query.where(Reaction.document_id == document_id)
    for r in db.session.scalars(query):
        d = db.session.get(Document, r.document_id)
        review_meta = {}
        if scope == "pending":
            submission = db.session.scalar(
                db.select(Audit)
                .filter_by(reaction_id=r.id, action="submit")
                .order_by(Audit.id.desc())
                .limit(1)
            )
            submitter = db.session.get(User, submission.user_id) if submission else None
            review_meta = dict(
                submitted_by_id=submission.user_id if submission else None,
                submitted_by_name=submitter.name if submitter else None,
                submitted_at=submission.created if submission else None,
                feedback=r.feedback or "",
            )
        for child in (
            r.data.get("records", [])
            if r.data.get("schema") == "group-v4"
            else [r.data]
        ):
            payload = {k: child.get(k, "") for k in FIELDS + ["components"]}
            payload["_import"] = dict(
                r.data.get("_import", {}),
                source_row=child.get("_source_row", ""),
                task_id=r.id,
            )
            ids, primary, original = evidence_for(r, strict=(scope == "approved"))
            rows.append(
                dict(
                    schema_version="2.2",
                    export_scope=scope,
                    status=r.status,
                    task_id=r.id,
                    reaction_id=child.get("record_id", r.id),
                    document_id=d.id,
                    title=d.title,
                    doi=d.doi,
                    entry=child.get("entry_label", r.label),
                    page=r.page,
                    locator=r.locator,
                    revision=r.revision,
                    chunk_ids=ids,
                    primary_source_chunk_ids=primary,
                    provenance_resolution=dict(
                        method="exact_locator_v1",
                        stored_chunk_ids=original,
                        changed=set(ids) != set(original),
                    ),
                    **review_meta,
                    **payload,
                )
            )
    return rows


@app.get("/api/export/<fmt>")
@auth(admin=True)
def export(u, fmt):
    if fmt not in ("json", "jsonl", "csv"):
        abort(404)
    scope = request.args.get("scope", "approved")
    if scope not in ("approved", "pending"):
        abort(400, description="导出范围只能为 approved 或 pending")
    document_id = request.args.get("document_id")
    if document_id:
        db.get_or_404(Document, document_id)
    rows = export_rows(scope, document_id)
    out = io.StringIO()
    if fmt == "json":
        json.dump(rows, out, ensure_ascii=False, indent=2)
    elif fmt == "jsonl":
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    else:
        fields = [
            "schema_version",
            "export_scope",
            "status",
            "task_id",
            "reaction_id",
            "document_id",
            "title",
            "doi",
            "entry",
            "page",
            "locator",
            "revision",
            "chunk_ids",
        ]
        if scope == "pending":
            fields += [
                "submitted_by_id",
                "submitted_by_name",
                "submitted_at",
                "feedback",
            ]
        fields += (
            ["primary_source_chunk_ids", "provenance_resolution"]
            + FIELDS
            + ["components", "_import"]
        )
        w = csv.DictWriter(out, fieldnames=fields)
        w.writeheader()
        for row in rows:
            w.writerow(
                {
                    k: (
                        json.dumps(v, ensure_ascii=False)
                        if isinstance(v, (list, dict))
                        else (
                            "'" + v
                            if isinstance(v, str)
                            and v.startswith(("=", "+", "-", "@", "\t", "\r"))
                            else v
                        )
                    )
                    for k, v in row.items()
                }
            )
    return send_file(
        io.BytesIO(out.getvalue().encode("utf-8-sig" if fmt == "csv" else "utf-8")),
        as_attachment=True,
        download_name=(
            "pending_review_reactions" if scope == "pending" else "approved_reactions"
        )
        + ("_" + document_id if document_id else "_all")
        + "."
        + fmt,
        mimetype={
            "json": "application/json",
            "jsonl": "application/x-ndjson",
            "csv": "text/csv",
        }[fmt],
    )


@app.get("/api/documents/<did>/rag-package")
@auth(admin=True)
def rag_package(u, did):
    out, manifest = build_rag_snapshot(did)
    db.session.commit()
    return rag_zip_response(out, manifest)


def build_rag_snapshot(did):
    d = db.session.execute(
        db.select(Document).filter_by(id=did).with_for_update()
    ).scalar_one_or_none() or abort(404)
    tasks = list(
        db.session.scalars(
            db.select(Reaction)
            .filter_by(document_id=did)
            .order_by(Reaction.id)
            .with_for_update()
        )
    )
    # rag-readiness-v34
    # Candidate means automatically proposed, not yet published for annotation.
    # Keep every assigned/published task subject to approval, including unusual
    # candidate records with an owner (fail closed on inconsistent state).
    required = [
        r
        for r in tasks
        if r.status not in ("archived", "excluded")
        and not (r.status == "candidate" and not r.owner_id)
    ]
    pending = [
        f"{r.label}（状态：{r.status}，页码：{r.page}）"
        for r in required
        if r.status != "approved"
    ]
    if pending:
        abort(409, description="尚有需标注任务未审核通过：" + "、".join(pending[:12]))
    if not required:
        abort(409, description="至少需要一个已审核的反应任务，才能生成单篇 RAG 文献包")
    rows = export_rows("approved", did)
    if not rows:
        abort(409, description="没有已审核反应记录")
    parents = [
        dict(chunk_id=c.id, document_id=did, anchor=c.anchor, text=c.body)
        for c in db.session.scalars(
            db.select(Chunk).filter_by(document_id=did).order_by(Chunk.id)
        )
    ]
    try:
        chunks = build_chunks(did, d.md, parents, rows)
    except ValueError as exc:
        abort(409, description=str(exc))
    folder = ROOT / did
    files = (
        [(folder / "source.pdf", "source.pdf")]
        if (folder / "source.pdf").is_file()
        else []
    )
    if (folder / "assets").is_dir():
        files.extend(
            (f, "assets/" + f.relative_to(folder / "assets").as_posix())
            for f in sorted((folder / "assets").rglob("*"))
            if f.is_file()
            and not f.is_symlink()
            and folder.resolve() in f.resolve().parents
        )
    file_hashes = {
        name: hashlib.sha256(f.read_bytes()).hexdigest() for f, name in files
    }
    content = dict(
        document_id=did,
        title=d.title,
        doi=d.doi,
        markdown=d.md,
        chunks=chunks,
        reactions=rows,
        excluded_tasks=[
            dict(task_id=r.id, label=r.label, page=r.page, locator=r.locator)
            for r in tasks
            if r.status == "excluded"
        ],
    )
    content["file_sha256"] = file_hashes
    version = hashlib.sha256(
        json.dumps(content, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    manifest = dict(
        schema_version="rag-package-2",
        document_id=did,
        title=d.title,
        doi=d.doi,
        version=version,
        created_at=now(),
        reaction_count=len(rows),
        chunk_count=len(chunks),
        excluded_tasks=content["excluded_tasks"],
        rag_indexed=False,
        file_sha256=file_hashes,
        chunking=dict(
            max_chars=1400, unit="characters", token_truncation_required=True
        ),
        image_policy="上传的本地图片随包导出；远程图片链接不自动下载，离线查图以 source.pdf 为准",
        note="供后续单篇RAG导入；尚未生成向量或连接检索服务。以document_id更新文献，以version识别重复包。原文为机器提取，反应数据为已审核。",
    )
    try:
        validation = validate_package(manifest, chunks, rows)
    except ValueError as exc:
        abort(409, description=str(exc))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        z.writestr("source.md", d.md)
        z.writestr(
            "chunks.jsonl",
            "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in chunks),
        )
        z.writestr("reactions.json", json.dumps(rows, ensure_ascii=False, indent=2))
        z.writestr(
            "validation.json", json.dumps(validation, ensure_ascii=False, indent=2)
        )
        for f, name in files:
            z.write(f, name)
    out.seek(0)
    return out, manifest


# v14: explicit publication, using the same PostgreSQL database as annotation.
# All changes, ZIP snapshot and audit commit together; no separate DSN is required.
def ensure_rag_store():
    db.session.execute(text("SELECT pg_advisory_xact_lock(91414001)"))
    statements = [
        "CREATE SCHEMA IF NOT EXISTS rag_demo",
        "CREATE TABLE IF NOT EXISTS rag_demo.documents (document_id text PRIMARY KEY, version text NOT NULL, title text NOT NULL, doi text, markdown text NOT NULL, manifest jsonb NOT NULL)",
        "CREATE TABLE IF NOT EXISTS rag_demo.chunks (chunk_id text PRIMARY KEY, document_id text NOT NULL REFERENCES rag_demo.documents ON DELETE CASCADE, data jsonb NOT NULL)",
        "CREATE TABLE IF NOT EXISTS rag_demo.reactions (reaction_id text PRIMARY KEY, document_id text NOT NULL REFERENCES rag_demo.documents ON DELETE CASCADE, data jsonb NOT NULL)",
        "CREATE TABLE IF NOT EXISTS rag_demo.reaction_chunks (reaction_id text REFERENCES rag_demo.reactions ON DELETE CASCADE, chunk_id text REFERENCES rag_demo.chunks ON DELETE CASCADE, PRIMARY KEY(reaction_id,chunk_id))",
        "CREATE TABLE IF NOT EXISTS rag_demo.packages (document_id text PRIMARY KEY REFERENCES rag_demo.documents ON DELETE CASCADE, version text NOT NULL, archive bytea NOT NULL, published_at timestamptz NOT NULL DEFAULT now())",
    ]
    for statement in statements:
        db.session.execute(text(statement))


def rag_zip_response(out, manifest):
    response = send_file(
        out,
        as_attachment=True,
        download_name="rag_"
        + manifest["document_id"]
        + "_"
        + manifest["version"][:12]
        + ".zip",
        mimetype="application/zip",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/rag/documents")
@auth(admin=True)
def rag_documents(u):
    published = []
    if db.session.execute(text("SELECT to_regclass('rag_demo.documents')")).scalar():
        has_packages = db.session.execute(
            text("SELECT to_regclass('rag_demo.packages')")
        ).scalar()
        rows = db.session.execute(
            text(
                "SELECT document_id,title,doi,version,manifest FROM rag_demo.documents ORDER BY title"
            )
        ).mappings()
        for row in rows:
            item = dict(row)
            manifest = item.pop("manifest")
            item.update(
                chunks=manifest.get("chunk_count"),
                reactions=manifest.get("reaction_count"),
                rag_indexed=False,
                has_package=False,
            )
            published.append(item)
        if has_packages:
            available = {
                row.document_id: row.version
                for row in db.session.execute(
                    text("SELECT document_id,version FROM rag_demo.packages")
                )
            }
            for item in published:
                item["has_package"] = (
                    available.get(item["document_id"]) == item["version"]
                )
    vector_bridge.decorate(db, published)
    ids = {r["document_id"] for r in published}
    sources = list(db.session.scalars(db.select(Document).order_by(Document.title)))
    source_ids = {d.id for d in sources}
    for item in published:
        item["source_available"] = item["document_id"] in source_ids
    return jsonify(
        pending=[dict(id=d.id, title=d.title) for d in sources if d.id not in ids],
        published=published,
    )


@app.post("/api/documents/<did>/rag-publish")
@auth(admin=True)
def rag_publish(u, did):
    # Build first, retaining source row locks through publication.
    out, manifest = build_rag_snapshot(did)
    ensure_rag_store()
    db.session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:id))"), {"id": did})
    with zipfile.ZipFile(out) as z:
        markdown_text = z.read("source.md").decode("utf-8")
        chunks = [
            json.loads(line)
            for line in z.read("chunks.jsonl").decode("utf-8").splitlines()
            if line.strip()
        ]
        rows = json.loads(z.read("reactions.json"))
    old = db.session.execute(
        text("SELECT version FROM rag_demo.documents WHERE document_id=:id"),
        {"id": did},
    ).scalar()
    payload = dict(
        id=did,
        version=manifest["version"],
        title=manifest["title"],
        doi=manifest.get("doi"),
        md=markdown_text,
        manifest=json.dumps(manifest, ensure_ascii=False),
    )
    if old != manifest["version"]:
        db.session.execute(
            text(
                "INSERT INTO rag_demo.documents (document_id,version,title,doi,markdown,manifest) VALUES (:id,:version,:title,:doi,:md,CAST(:manifest AS jsonb)) ON CONFLICT(document_id) DO UPDATE SET version=excluded.version,title=excluded.title,doi=excluded.doi,markdown=excluded.markdown,manifest=excluded.manifest"
            ),
            payload,
        )
        db.session.execute(
            text("DELETE FROM rag_demo.reactions WHERE document_id=:id"), {"id": did}
        )
        db.session.execute(
            text("DELETE FROM rag_demo.chunks WHERE document_id=:id"), {"id": did}
        )
        if chunks:
            db.session.execute(
                text(
                    "INSERT INTO rag_demo.chunks VALUES (:cid,:did,CAST(:data AS jsonb))"
                ),
                [
                    dict(
                        cid=c["chunk_id"],
                        did=did,
                        data=json.dumps(c, ensure_ascii=False),
                    )
                    for c in chunks
                ],
            )
        if rows:
            db.session.execute(
                text(
                    "INSERT INTO rag_demo.reactions VALUES (:rid,:did,CAST(:data AS jsonb))"
                ),
                [
                    dict(
                        rid=r["reaction_id"],
                        did=did,
                        data=json.dumps(r, ensure_ascii=False),
                    )
                    for r in rows
                ],
            )
        links = [
            dict(rid=r["reaction_id"], cid=cid) for r in rows for cid in r["chunk_ids"]
        ]
        if links:
            db.session.execute(
                text("INSERT INTO rag_demo.reaction_chunks VALUES (:rid,:cid)"), links
            )
    db.session.execute(
        text(
            "INSERT INTO rag_demo.packages (document_id,version,archive) VALUES (:id,:version,:archive) ON CONFLICT(document_id) DO UPDATE SET version=excluded.version,archive=excluded.archive,published_at=now()"
        ),
        dict(id=did, version=manifest["version"], archive=out.getvalue()),
    )
    vector_bridge.enqueue(db, manifest)
    audit(
        u,
        None,
        "rag_publish",
        dict(
            document_id=did,
            version=manifest["version"],
            database="unchanged" if old == manifest["version"] else "imported",
            chunks=len(chunks),
            reactions=len(rows),
        ),
    )
    db.session.commit()
    out.seek(0)
    return rag_zip_response(out, manifest)


@app.get("/api/rag/documents/<did>/package")
@auth(admin=True)
def rag_download(u, did):
    if not db.session.execute(text("SELECT to_regclass('rag_demo.packages')")).scalar():
        abort(409, description="命令行导入的历史文献未保存 ZIP，请点击更新入库并下载")
    row = db.session.execute(
        text(
            "SELECT p.archive,d.manifest FROM rag_demo.packages p JOIN rag_demo.documents d USING(document_id) WHERE p.document_id=:id AND p.version=d.version"
        ),
        {"id": did},
    ).first()
    if not row:
        abort(409, description="暂无当前版本 ZIP，请点击更新入库并下载")
    return rag_zip_response(io.BytesIO(bytes(row.archive)), row.manifest)


@app.delete("/api/rag/documents/<did>")
@auth(admin=True)
def rag_remove(u, did):
    ensure_rag_store()
    db.session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:id))"), {"id": did})
    row = db.session.execute(
        text("SELECT title,version FROM rag_demo.documents WHERE document_id=:id"),
        {"id": did},
    ).first()
    if not row:
        abort(404, description="该文献尚未入库或已被移除，请刷新列表")
    body = request.get_json() or {}
    if body.get("version") != row.version:
        abort(409, description="入库版本已变化，请刷新列表后重试")
    vector_bridge.remove(db, did)
    db.session.execute(
        text("DELETE FROM rag_demo.documents WHERE document_id=:id"), {"id": did}
    )
    audit(
        u,
        None,
        "rag_remove",
        dict(document_id=did, title=row.title, version=row.version),
    )
    db.session.commit()
    return jsonify(ok=True, document_id=did, annotation_preserved=True)


def read_prefill(d):
    path = ROOT / d.id / "prefill.json"
    if not path.is_file():
        abort(409, description="当前文献没有整理后的预填 JSON，请先补传")
    try:
        package = json.loads(path.read_text(encoding="utf-8"))
        validate_prefill(
            package,
            d.pages,
            d.doi,
            hashlib.sha256((ROOT / d.id / "source.pdf").read_bytes()).hexdigest(),
        )
        return package
    except (ValueError, TypeError) as exc:
        abort(400, description=str(exc))


@app.post("/api/documents/<did>/prefill-package")
@auth(admin=True)
def upload_prefill(u, did):
    d = db.session.execute(
        db.select(Document).filter_by(id=did).with_for_update()
    ).scalar_one_or_none() or abort(404)
    f = request.files.get("json")
    if not f:
        abort(400, description="请选择整理后的 JSON")
    try:
        package = json.loads(f.read())
        validate_prefill(
            package,
            d.pages,
            d.doi,
            hashlib.sha256((ROOT / did / "source.pdf").read_bytes()).hexdigest(),
        )
    except (ValueError, TypeError) as exc:
        abort(400, description=str(exc))
    target = ROOT / did / "prefill.json"
    temporary = target.with_name("prefill-" + uid() + ".tmp")
    temporary.write_text(json.dumps(package, ensure_ascii=False), encoding="utf-8")
    temporary.replace(target)
    audit(
        u, None, "upload_prefill", {"document_id": did, "groups": len(package["tasks"])}
    )
    db.session.commit()
    return jsonify(groups=len(package["tasks"]))


@app.post("/api/documents/<did>/prefill")
@auth(admin=True)
def apply_prefill(u, did):
    d = db.session.execute(
        db.select(Document).filter_by(id=did).with_for_update()
    ).scalar_one_or_none() or abort(404)
    package = read_prefill(d)
    body = request.get_json() or {}
    ids = body.get("task_ids")
    if ids is not None and (
        not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)
    ):
        abort(400, description="task_ids 格式错误")
    rows = list(
        db.session.scalars(
            db.select(Reaction).filter_by(document_id=did).with_for_update()
        )
    )
    if ids is not None:
        if set(ids) - {r.id for r in rows}:
            abort(400, description="选择的任务不属于当前文献")
        rows = [r for r in rows if r.id in ids]
    report = []
    filled = 0
    total = 0
    for group in package["tasks"]:
        loc = prefill_anchor(group["locator"])
        matches = []
        for r in rows:
            try:
                same = prefill_anchor(r.locator) == loc
            except ValueError:
                same = False
            if same and r.page == group["page"] and r.status != "archived":
                matches.append(r)
        if not matches:
            report.append(
                dict(
                    locator=loc,
                    page=group["page"],
                    status="skipped",
                    reason="没有匹配的已选任务，请检查拆分及页码",
                )
            )
            continue
        if len(matches) != 1:
            report.append(
                dict(locator=loc, status="skipped", reason="多个任务匹配，请先去重")
            )
            continue
        r = matches[0]
        data = r.data or {}
        if (
            r.status != "candidate"
            or r.owner_id
            or data.get("records")
            or data.get("components")
            or any(data.get(k) for k in FIELDS)
        ):
            report.append(
                dict(
                    locator=loc,
                    status="skipped",
                    reason="已发布、已认领或已有填写内容，未覆盖",
                )
            )
            continue
        records = []
        for row in group["records"]:
            record = {k: row.get(k, "") for k in FIELDS}
            record.update(
                record_id=uid(),
                entry_label=row["entry_label"].strip(),
                _source_row=row["evidence"],
                components=[],
            )
            for c in row.get("components", []):
                component = {
                    k: c.get(k, "")
                    for k in [
                        "role",
                        "label",
                        "smiles",
                        "amount",
                        "ratio",
                        "correction_note",
                    ]
                }
                component.update(
                    molecule_id="",
                    smiles_original="",
                    structure_status="manual" if component["smiles"] else "unresolved",
                )
                if component["smiles"]:
                    mol = Chem.MolFromSmiles(component["smiles"])
                    if mol is None or any(
                        a.GetAtomicNum() == 0 for a in mol.GetAtoms()
                    ):
                        record["notes"] += (
                            "\n待核对结构 "
                            + component["label"]
                            + "："
                            + component["smiles"]
                        )
                        component["smiles"] = ""
                        component["structure_status"] = "unresolved"
                record["components"].append(component)
            records.append(record)
        info = dict(data.get("_import", {}))
        info.update(reviewed=False, prefill_schema=package["schema"])
        new_data = {"schema": "group-v4", "components": [], "records": records}
        clean = validate_data({"data": new_data}, False)
        clean["_import"] = info
        r.data = clean
        r.revision += 1
        audit(
            u,
            r,
            "prefill",
            {
                "rows": len(records),
                "package_sha256": hashlib.sha256(
                    json.dumps(package, sort_keys=True).encode()
                ).hexdigest(),
            },
        )
        filled += 1
        total += len(records)
        report.append(dict(locator=loc, status="filled", records=len(records)))
    db.session.commit()
    return jsonify(filled_tasks=filled, filled_records=total, report=report)


# platform-vector-bridge-v33
import rag_vector_bridge as vector_bridge

# UniParser automation v8: create claimable drafts; approval remains manual.
from automation_bridge import install as install_automation_bridge

install_automation_bridge(globals())

# paper-portal-v1
from paper_portal import install as install_paper_portal

install_paper_portal(globals())

app.config["SESSION_COOKIE_NAME"] = "photochem_annotation_v2"

# structure-viewer-v3
from structure_viewer import install as install_structure_viewer

install_structure_viewer(globals())
