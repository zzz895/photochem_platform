"""Authenticated, atomic draft import. Never approves or indexes reactions."""


def install(ns):
    import hashlib, json, re, shutil
    from flask import request, jsonify, abort
    from sqlalchemy import text
    from rag_package import pieces

    app, db = ns["app"], ns["db"]
    Document, Chunk, Molecule, Reaction, Evidence = [
        ns[k] for k in ("Document", "Chunk", "Molecule", "Reaction", "Evidence")
    ]
    ROOT, uid, Chem = ns["ROOT"], ns["uid"], ns["Chem"]

    @app.post("/api/automation/import")
    @ns["auth"](admin=True)
    def import_document(user):
        required = ("pdf", "md", "prefill", "formatted", "raw")
        if any(k not in request.files for k in required):
            abort(400, description="缺少 PDF、MD、预填或原始提取 JSON")
        content = {k: request.files[k].read() for k in required}
        digest = hashlib.sha256(content["pdf"]).hexdigest()
        try:
            package = json.loads(content["prefill"])
            formatted = json.loads(content["formatted"])
            json.loads(content["raw"])
            md = content["md"].decode("utf-8-sig")
            if not md.strip():
                raise ValueError("Markdown 为空")
            with ns["fitz"].open(stream=content["pdf"], filetype="pdf") as pdf:
                if pdf.needs_pass:
                    raise ValueError("PDF 加密")
                pages = len(pdf)
            meta = package.get("document", {})
            ns["validate_prefill"](package, pages, meta.get("doi", ""), digest)
            if not package["tasks"]:
                raise ValueError("没有可预填任务")
        except (ValueError, TypeError, KeyError) as exc:
            abort(400, description=str(exc))
        # Serializes concurrent imports of the same PDF without introducing tables.
        db.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": "auto:" + digest},
        )
        for doc in db.session.scalars(db.select(Document)):
            pdfpath = ROOT / doc.id / "source.pdf"
            if (
                pdfpath.exists()
                and hashlib.sha256(pdfpath.read_bytes()).hexdigest() == digest
            ):
                return jsonify(
                    document_id=doc.id,
                    status="already_exists",
                    message="保留已有任务和人工修改；未重复创建",
                    rag_indexed=False,
                )
        did = uid()
        folder = ROOT / did
        try:
            folder.mkdir()
            for key, name in [
                ("pdf", "source.pdf"),
                ("md", "source.md"),
                ("prefill", "prefill.json"),
                ("formatted", "uniparser_formatted.json"),
                ("raw", "uniparser_raw.json"),
            ]:
                (folder / name).write_bytes(content[key])
            (folder / "assets").mkdir()
            doc = Document(
                id=did,
                title=meta.get("title") or request.files["pdf"].filename,
                doi=meta.get("doi", ""),
                md=md,
                pages=pages,
            )
            db.session.add(doc)
            db.session.flush()
            for i, (_, _, body) in enumerate(pieces(md)):
                db.session.add(Chunk(document_id=did, anchor=f"section-{i}", body=body))
            seen = set()
            molecules = 0

            def add_molecule(label, smiles, page=None, bbox=None, original=None):
                nonlocal molecules
                key = (label, smiles, page, str(bbox))
                if key in seen:
                    return
                seen.add(key)
                db.session.add(
                    Molecule(
                        document_id=did,
                        label=label,
                        smiles=smiles,
                        page=page,
                        bbox=bbox,
                        original=original or {},
                    )
                )
                molecules += 1

            # Coordinates describe original images, not inferred R-expanded structures.
            for i, obj in enumerate(formatted.get("objects", [])):
                if obj.get("class") != "molecule":
                    continue
                source = obj.get("str", "")
                smiles = (
                    re.sub(r"\\(?:begin|end)\{molecule\}", "", source)
                    .strip()
                    .split("<sep>")[0]
                    .strip()
                )
                page = obj.get("page")
                box = obj.get("float_xyxy")
                if not isinstance(page, int) or not 0 <= page < pages:
                    page = None
                else:
                    page += 1
                if not (
                    isinstance(box, list)
                    and len(box) == 4
                    and all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in box)
                    and box[0] < box[2]
                    and box[1] < box[3]
                ):
                    box = None
                add_molecule(f"原图候选 {i+1}", smiles, page, box, obj)
            count = 0
            tasks = []
            for group in package["tasks"]:
                records = []
                for row in group["records"]:
                    record = {k: row.get(k, "") for k in ns["FIELDS"]}
                    record.update(
                        record_id=uid(),
                        entry_label=row["entry_label"],
                        _source_row=row["evidence"],
                        components=[],
                    )
                    for c in row.get("components", []):
                        component = {
                            k: c.get(k, "")
                            for k in (
                                "role",
                                "label",
                                "smiles",
                                "amount",
                                "ratio",
                                "correction_note",
                            )
                        }
                        component.update(
                            molecule_id="",
                            smiles_original="",
                            structure_status="unresolved",
                        )
                        if component["smiles"]:
                            mol = Chem.MolFromSmiles(component["smiles"])
                            if mol is None or any(
                                a.GetAtomicNum() == 0 for a in mol.GetAtoms()
                            ):
                                record["notes"] += (
                                    "\n待核对结构："
                                    + component["label"]
                                    + " "
                                    + component["smiles"]
                                )
                                component["smiles"] = ""
                            else:
                                component["structure_status"] = "manual"
                                add_molecule(component["label"], component["smiles"])
                        record["components"].append(component)
                    records.append(record)
                data = ns["validate_data"](
                    {
                        "data": {
                            "schema": "group-v4",
                            "components": [],
                            "records": records,
                        }
                    },
                    False,
                )
                data["_import"] = {
                    "source": "\n".join(r["evidence"] for r in group["records"]),
                    "reviewed": False,
                    "group_only": False,
                    "automation": True,
                    "prefill_schema": package["schema"],
                }
                chunk = Chunk(
                    id=uid(),
                    document_id=did,
                    anchor=group["locator"],
                    body=data["_import"]["source"],
                )
                db.session.add(chunk)
                db.session.flush()
                reaction = Reaction(
                    id=uid(),
                    document_id=did,
                    label=group["locator"],
                    locator=group["locator"],
                    page=group["page"],
                    status="available",
                    data=data,
                    revision=1,
                )
                db.session.add(reaction)
                db.session.flush()
                db.session.add(Evidence(reaction_id=reaction.id, chunk_id=chunk.id))
                tasks.append(reaction.id)
                count += len(records)
            # source-number-link-v1
            db.session.flush()
            from source_links import repair as repair_source_links

            repair_source_links(ns, did, apply=True)
            ns["audit"](
                user,
                None,
                "automation_import",
                {
                    "document_id": did,
                    "tasks": tasks,
                    "records": count,
                    "pdf_sha256": digest,
                },
            )
            db.session.commit()
        except Exception:
            db.session.rollback()
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return jsonify(
            document_id=did,
            status="available",
            tasks=len(tasks),
            records=count,
            molecules=molecules,
            rag_indexed=False,
        )

    @app.get("/api/automation/documents/<did>/status")
    @ns["auth"](admin=True)
    def automation_status(user, did):
        doc = db.session.get(Document, did) or abort(404)
        tasks = list(db.session.scalars(db.select(Reaction).filter_by(document_id=did)))
        required = [
            r
            for r in tasks
            if r.status not in ("archived", "excluded")
            and not (r.status == "candidate" and not r.owner_id)
        ]
        return jsonify(
            document_id=did,
            title=doc.title,
            ready_for_publish=bool(required)
            and all(r.status == "approved" for r in required),
            tasks=[dict(id=r.id, label=r.label, status=r.status) for r in tasks],
        )
