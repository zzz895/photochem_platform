"""Conservative UniParser label linkage. No LLM calls or chemical edits."""

import re, json, copy
from pathlib import Path


def box(b):
    return (
        isinstance(b, list)
        and len(b) == 4
        and all(type(x) in (int, float) and 0 <= x <= 1 for x in b)
        and b[0] < b[2]
        and b[1] < b[3]
    )


def inside(a, b):
    return (
        box(a)
        and box(b)
        and b[0] <= (a[0] + a[2]) / 2 <= b[2]
        and b[1] <= (a[1] + a[3]) / 2 <= b[3]
    )


def label(s):
    s = str(s or "").strip().strip("*$").strip()
    # Reject ranges, amounts, yields, multiline OCR and arbitrary prose.
    return (
        s
        if re.fullmatch(r"(?:[A-Za-z]?\d{1,3}[A-Za-z]{0,2}|[IVXivx]{1,6}|[A-Za-z])", s)
        else None
    )


def labels(text):
    """Parse explicit molecule IDs, not yields/amounts or guessed OCR corrections."""
    text = str(text or "")
    text = re.sub(r"\\(?:mathsf|mathbf|mathrm|text)\{([^{}]*)\}", r"\1", text)
    text = text.replace("$", "").replace("\\left", "").replace("\\right", "")
    out = []
    for line in text.splitlines():
        line = line.strip().strip("*").strip()
        # R substituent definitions explicitly put the compound ID in parentheses.
        if re.match(r"^R", line) and "=" in line:
            names = re.findall(r"\(([0-9]{1,3}[a-z]{1,2})\)", line)
        else:
            m = re.match(
                r"^([A-Za-z]?\d{1,3}[A-Za-z]{0,2}|[IVXivx]{1,6}|[A-Za-z])(?=\s*(?:,|\(|$))",
                line,
            )
            names = [m.group(1)] if m else []
        for name in names:
            if name not in out:
                out.append(name)
    return out


def anchor(s):
    return re.sub(r"[\s.]", "", str(s or "").lower()).replace("figure", "fig")


def assignments(formatted):
    objs = formatted.get("objects", [])
    result = {}
    pending = []
    mols = [
        (i, o)
        for i, o in enumerate(objs)
        if o.get("class") == "molecule" and box(o.get("float_xyxy"))
    ]
    containers = [
        o
        for o in objs
        if o.get("class") in ("image", "table") and box(o.get("float_xyxy"))
    ]
    candidates = []
    votes = {}
    for j, o in enumerate(objs):
        if o.get("class") != "moleculeid":
            continue
        names = labels(o.get("str"))
        name = " / ".join(names)
        b = o.get("float_xyxy")
        if not name or not box(b):
            continue
        regions = [
            r
            for r in containers
            if r.get("page") == o.get("page") and inside(b, r["float_xyxy"])
        ]
        region = (
            min(
                regions,
                key=lambda r: (r["float_xyxy"][2] - r["float_xyxy"][0])
                * (r["float_xyxy"][3] - r["float_xyxy"][1]),
            )
            if regions
            else None
        )
        scores = []
        for i, m in mols:
            a = m["float_xyxy"]
            if m.get("page") != o.get("page"):
                continue
            if region and not inside(a, region["float_xyxy"]):
                continue
            # Label must lie directly above/below the drawing, not across columns.
            x = (b[0] + b[2]) / 2
            if not a[0] - 0.008 <= x <= a[2] + 0.008:
                continue
            gap = max(a[1] - b[3], b[1] - a[3], 0)
            if gap > 0.028:
                continue
            scores.append((gap + 0.12 * abs(x - (a[0] + a[2]) / 2), i))
        scores.sort()
        key = id(region) if region is not None else None
        candidates.append((j, names, b, scores, key))
        # Learn caption direction only from unambiguous anchors in this image.
        # Never transfer a layout convention across tables or across pages.
        if (
            key is not None
            and scores
            and (len(scores) == 1 or scores[1][0] - scores[0][0] >= 0.008)
        ):
            mb = objs[scores[0][1]]["float_xyxy"]
            direction = (
                "below" if b[1] >= mb[3] else ("above" if b[3] <= mb[1] else None)
            )
            if direction:
                votes.setdefault(key, []).append(direction)
    for j, names, b, scores, key in candidates:
        name = " / ".join(names)
        evidence = votes.get(key, [])
        direction = None
        for side in ("below", "above"):
            if (
                evidence.count(side) >= 2
                and evidence.count(side) / len(evidence) >= 0.8
            ):
                direction = side
        if direction and len(scores) > 1 and scores[1][0] - scores[0][0] < 0.008:
            scores = [
                (score, i)
                for score, i in scores
                if (
                    b[1] >= objs[i]["float_xyxy"][3]
                    if direction == "below"
                    else b[3] <= objs[i]["float_xyxy"][1]
                )
            ]
        if not scores or (len(scores) > 1 and scores[1][0] - scores[0][0] < 0.008):
            pending.append(
                {"label": name, "object": j, "reason": "位置不唯一或距离过远"}
            )
            continue
        i = scores[0][1]
        result.setdefault(i, []).append(
            {
                "label": name,
                "labels": names,
                "label_object": j,
                "label_bbox": b,
                "method": (
                    "region caption direction + vertical adjacency"
                    if direction
                    else "same-region vertical adjacency"
                ),
            }
        )
    accepted = {}
    for i, items in result.items():
        if len(items) == 1:
            accepted[i] = items[0]
        else:
            pending.append(
                {"object": i, "reason": "同一结构附近多个编号，保留人工核对"}
            )
    # Table rows provide an explicit structure/number relation even when OCR omitted
    # a standalone moleculeid box. Match exact extracted structure within that table.
    conflicts = set()
    for table in containers:
        if table.get("class") != "table":
            continue
        for row in str(table.get("str", "")).splitlines():
            cells = [x.strip() for x in row.strip().strip("|").split("|")]
            names = [
                label(x) for x in cells if re.fullmatch(r"\d{1,3}[A-Za-z]{1,2}", x)
            ]
            structures = re.findall(r"`([^`]+)`", row)
            if len(names) != 1 or len(structures) != 1:
                continue
            hits = []
            for i, m in mols:
                raw = (
                    re.sub(r"\\(?:begin|end)\{molecule\}", "", m.get("str", ""))
                    .strip()
                    .split("<sep>")[0]
                    .strip()
                )
                if (
                    m.get("page") == table.get("page")
                    and inside(m["float_xyxy"], table["float_xyxy"])
                    and raw == structures[0]
                ):
                    hits.append(i)
            if len(hits) != 1:
                continue
            i = hits[0]
            item = {
                "label": names[0],
                "method": "explicit table row + exact structure + table bbox",
            }
            if i in accepted and accepted[i]["label"] != names[0]:
                conflicts.add(i)
            else:
                accepted[i] = item
    for i in conflicts:
        accepted.pop(i, None)
        pending.append({"object": i, "reason": "表格与编号对象冲突"})
    return accepted, pending


def repair(ns, did, apply=False):
    db = ns["db"]
    M = ns["Molecule"]
    R = ns["Reaction"]
    D = ns["Document"]
    doc = db.session.get(D, did)
    if doc is None:
        raise ValueError("文献不存在")
    folder = Path(ns["ROOT"]) / did
    f = folder / "uniparser_formatted.json"
    if not f.exists():
        raise ValueError("该文献没有保存 uniparser_formatted.json")
    formatted = json.loads(f.read_text())
    mapping, pending = assignments(formatted)
    molecules = list(
        db.session.scalars(db.select(M).filter_by(document_id=did).with_for_update())
    )
    tasks = list(
        db.session.scalars(db.select(R).filter_by(document_id=did).with_for_update())
    )
    report = {
        "document_id": did,
        "title": doc.title,
        "labels": [],
        "links": [],
        "unresolved": pending,
        "skipped_tasks": [],
    }
    # Only exact page/bbox correspondence; never replace a human-entered label.
    aliases = {}
    for i, item in mapping.items():
        o = formatted["objects"][i]
        candidates = [
            m
            for m in molecules
            if m.page == o.get("page", -1) + 1 and m.bbox == o["float_xyxy"]
        ]
        if len(candidates) != 1:
            continue
        m = candidates[0]
        if not (
            not m.label or m.label.startswith("原图候选") or m.label == item["label"]
        ):
            continue
        aliases[m.id] = item.get("labels", [item["label"]])
        if m.label != item["label"]:
            report["labels"].append(
                {
                    "id": m.id,
                    "before": m.label,
                    "after": item["label"],
                    "page": m.page,
                    "bbox": m.bbox,
                }
            )
            if apply:
                m.label = item["label"]
                original = copy.deepcopy(m.original or {})
                original["_number_link"] = item
                m.original = original
    for m in molecules:
        if label(m.label) and box(m.bbox):
            aliases.setdefault(m.id, [m.label])
    source_groups = ns.get("source_groups")
    groups = source_groups(doc) if callable(source_groups) else []
    for task in tasks:
        # Only fill missing links in editable tasks; never alter submitted/approved records.
        if task.status not in ("available", "claimed", "in_progress", "draft"):
            report["skipped_tasks"].append(
                {"id": task.id, "status": task.status, "revision": task.revision}
            )
            continue
        data = copy.deepcopy(task.data or {})
        changed = False
        scopes = [
            g["bbox"]
            for g in groups
            if g.get("page") == task.page
            and anchor(g.get("locator")) == anchor(task.locator)
            and box(g.get("bbox"))
        ]
        crop = data.get("_import", {}).get("crop")
        if box(crop):
            scopes.append(crop)
        if not scopes:
            scopes = inferred_scopes(formatted, task.page, task.locator)
        for row in data.get("records", []):
            for c in row.get("components", []):
                if c.get("molecule_id") or not label(c.get("label")):
                    continue
                matches = [
                    m
                    for m in molecules
                    if c["label"].strip().lower()
                    in [v.lower() for v in aliases.get(m.id, [])]
                    and m.page == task.page
                    and any(inside(m.bbox, s) for s in scopes)
                ]
                if not matches:
                    report["unresolved"].append(
                        {
                            "task": task.locator,
                            "entry": row.get("entry_label"),
                            "label": c.get("label"),
                            "reason": "图表范围内未找到明确编号",
                        }
                    )
                    continue
                exact = []
                for m in matches:
                    if c.get("smiles") and m.smiles:
                        Chem = ns["Chem"]
                        left = Chem.MolFromSmiles(c["smiles"])
                        right = Chem.MolFromSmiles(m.smiles)
                        if (
                            left is not None
                            and right is not None
                            and Chem.MolToSmiles(left) == Chem.MolToSmiles(right)
                        ):
                            exact.append(m)
                # Source references are deliberately separate from molecule_id:
                # a shared R scaffold is not the concrete expanded molecule.
                ids = [m.id for m in matches]
                if c.get("source_molecule_ids") != ids:
                    c["source_molecule_ids"] = ids
                    changed = True
                if len(exact) == 1 and len(aliases.get(exact[0].id, [])) == 1:
                    c["molecule_id"] = exact[0].id
                    changed = True
                report["links"].append(
                    {
                        "task_id": task.id,
                        "entry": row.get("entry_label"),
                        "label": c["label"],
                        "source_molecule_ids": ids,
                        "exact_molecule_id": c.get("molecule_id"),
                        "kind": (
                            "source reference only"
                            if not c.get("molecule_id")
                            else "exact structure"
                        ),
                    }
                )
                if len(matches) > 1:
                    report["unresolved"].append(
                        {
                            "task": task.locator,
                            "entry": row.get("entry_label"),
                            "label": c["label"],
                            "reason": "同图重复编号：仅关联来源集合，未判定具体子图",
                        }
                    )
        if apply and changed:
            task.data = data
            task.revision = (task.revision or 0) + 1
    return report


def inferred_scopes(formatted, page, locator):
    """Caption + contiguous same-column image/table blocks; no full-page fallback."""
    objs = formatted.get("objects", [])
    captions = []
    for o in objs:
        if o.get("page") != page - 1 or not box(o.get("float_xyxy")):
            continue
        if o.get("class") not in (
            "tablecaption",
            "figurecaption",
            "imagecaption",
            "caption",
            "paragraph",
            "title",
        ):
            continue
        match = re.match(
            r"^\s*\**\s*((?:Table|Scheme|Figure|Fig\.)\s*\d+[a-z]?)\b",
            str(o.get("str", "")),
            re.I,
        )
        if match:
            captions.append((anchor(match[1]), o["float_xyxy"]))
    found = [b for a, b in captions if a == anchor(locator)]
    if len(found) != 1:
        return []
    b = found[0]
    end = b[3]
    regions = []
    for o in sorted(
        objs,
        key=lambda x: (
            x.get("float_xyxy", [0, 0, 0, 0])[1] if box(x.get("float_xyxy")) else 9
        ),
    ):
        a = o.get("float_xyxy")
        if (
            o.get("page") != page - 1
            or o.get("class") not in ("image", "table")
            or not box(a)
        ):
            continue
        overlap = max(0, min(a[2], b[2]) - max(a[0], b[0])) / min(
            a[2] - a[0], b[2] - b[0]
        )
        if overlap < 0.65 or a[1] < b[3] - 0.003 or a[1] > end + 0.04:
            continue
        if any(
            c[1] > b[1] + 0.001
            and c[1] < a[3]
            and max(0, min(c[2], b[2]) - max(c[0], b[0])) > 0.03
            for _, c in captions
        ):
            continue
        regions.append(a)
        end = max(end, a[3])
    if regions:
        return regions
    candidates = []
    for o in objs:
        a = o.get("float_xyxy")
        if (
            o.get("page") != page - 1
            or o.get("class") not in ("image", "table")
            or not box(a)
        ):
            continue
        overlap = max(0, min(a[2], b[2]) - max(a[0], b[0])) / min(
            a[2] - a[0], b[2] - b[0]
        )
        gap = b[1] - a[3]
        if overlap >= 0.65 and -0.003 <= gap <= 0.04:
            candidates.append((max(0, gap), a))
    candidates.sort(key=lambda x: x[0])
    if candidates and (
        len(candidates) == 1 or candidates[1][0] - candidates[0][0] > 0.008
    ):
        return [candidates[0][1]]
    return []
