"""Conservative, local extraction. Candidates must be reviewed before publication."""

import re
import unicodedata
from html import unescape
from html.parser import HTMLParser


def plain(value):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", value))).strip()


class Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.rows = None
        self.row = None
        self.cell = None
        self.merged = False

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.rows = []
            self.merged = False
        elif tag == "tr" and self.rows is not None:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
            if any(k in ("rowspan", "colspan") and v != "1" for k, v in attrs):
                self.merged = True

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.row.append(plain(" ".join(self.cell)))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None
        elif tag == "table" and self.rows is not None:
            self.tables.append([] if self.merged else self.rows)
            self.rows = None


PARSER_VERSION = "v17-manual-reaction-rows"
CAPTION = re.compile(
    r"(?im)^[ \t]*(?:#{1,6}[ \t]*)?(?:\*\*)?(Table|Scheme|Fig(?:ure)?\.?)\s*(S?\d+[A-Za-z]?)\b[^\n]*"
)
HEADING = re.compile(r"^(Table|Scheme|Fig(?:ure)?\.?)\s*(S?\d+[A-Za-z]?)\b", re.I)


def normalize_caption(text):
    text = (
        unicodedata.normalize("NFKC", text).replace("\u200b", "").replace("\u00ad", "")
    )
    # PDF text spans can omit the space separating the number and title.
    return re.sub(r"(\d)(?=[A-Z][a-z]{2})", r"\1 ", text).strip()


def prose_reference(rest):
    return bool(
        re.match(
            r"^[),;]|^(shows?|summari[sz]es|illustrates|presents|indicates|was|were|is|are|and|but|in|of)\b",
            rest,
            re.I,
        )
    )


def caption_hints(md):
    hints = {}
    for m in CAPTION.finditer(md):
        # Footnote markers belong to the caption metadata, not its title.
        raw = re.sub(r"<sup\b[^>]*>.*?</sup>", "", m[0], flags=re.I)
        text = normalize_caption(plain(raw).lstrip("#* "))
        heading = HEADING.match(text)
        if heading:
            rest = text[heading.end() :].strip().lstrip("*").strip()
            if rest and not prose_reference(rest):
                hints.setdefault(
                    (heading[1].rstrip(".").lower(), heading[2].lower()), []
                ).append(rest)
    return hints


def pdf_caption_rows(page):
    """Rebuild physical rows, independent of PDF block/span boundaries.

    Split large horizontal gaps so two-column captions remain separate.
    No OCR or page-number guessing is performed.
    """
    rows = []
    for word in sorted(page.get_text("words"), key=lambda w: (w[1], w[0])):
        x0, y0, x1, y1, value = word[:5]
        if not value.strip():
            continue
        row = next(
            (
                r
                for r in reversed(rows[-12:])
                if abs(r["y"] - y1) <= max(2, min(r["height"], y1 - y0) * 0.3)
            ),
            None,
        )
        if row is None:
            row = {"y": y1, "height": y1 - y0, "words": []}
            rows.append(row)
        row["words"].append(word)
    output = []
    for row in rows:
        segments = [[]]
        for word in sorted(row["words"], key=lambda w: w[0]):
            if segments[-1] and word[0] - segments[-1][-1][2] > max(
                24, row["height"] * 3
            ):
                segments.append([])
            segments[-1].append(word)
        for segment in segments:
            box = (
                min(w[0] for w in segment),
                min(w[1] for w in segment),
                max(w[2] for w in segment),
                max(w[3] for w in segment),
            )
            output.append((normalize_caption(" ".join(w[4] for w in segment)), box))
    # Retain original lines too: superscripts or unusual word boxes may disrupt
    # physical row reconstruction. Insert spaces at actual inter-span gaps.
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            parts = []
            previous = None
            for span in line.get("spans", []):
                if previous is not None and span["bbox"][0] - previous["bbox"][2] > 0.5:
                    parts.append(" ")
                parts.append(span["text"])
                previous = span
            output.append((normalize_caption("".join(parts)), line["bbox"]))
    return sorted(output, key=lambda item: (item[1][1], item[1][0]))


def caption_lines(page, hints=None):
    """Accept caption headings, not line-wrapped prose references like Table 3B)."""
    rows = pdf_caption_rows(page)
    seen = set()
    for text, box in rows:
        match = HEADING.match(text)
        if not match:
            continue
        rest = text[match.end() :].strip()
        if prose_reference(rest):
            continue
        key = (match[1].rstrip(".").lower(), match[2].lower())
        expected = (hints or {}).get(key, [])
        # A separately encoded title may start on the same baseline or the
        # next line. Only join local, aligned text supported by the MD title.
        if expected and not rest:
            for other, other_box in rows:
                same_row = (
                    abs(other_box[3] - box[3]) < 3 and 0 <= other_box[0] - box[2] < 60
                )
                next_row = (
                    0 <= other_box[1] - box[3] < 18 and abs(other_box[0] - box[0]) < 12
                )
                if (same_row or next_row) and not HEADING.match(other):
                    text = text + " " + other
                    rest = other
                    break
        compact = lambda value: re.sub(r"[^\w]", "", value.casefold())
        corroborated = any(
            len(compact(title)) >= 8
            and compact(rest).startswith(compact(title)[: min(24, len(compact(title)))])
            for title in expected
        )
        bold = False
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                if (
                    abs(line["bbox"][1] - box[1]) < 3
                    and abs(line["bbox"][0] - box[0]) < 3
                ):
                    bold = bold or any(
                        (s.get("flags", 0) & 16)
                        or re.search(r"bold|demi", s.get("font", ""), re.I)
                        for s in line.get("spans", [])
                    )
        # A title delimiter or a bold heading is positive evidence. Ambiguous
        # unformatted references are left for manual task creation.
        # Some publishers encode bold fonts as opaque names (AdvOT...).
        # Recognise caption-like noun phrases without relying on that flag;
        # retain the prose-reference rejection above (e.g. Table 3B)).
        caption_phrase = re.match(
            r"^(?:Optimization(?:\s+studies|\s+of|\s+conditions)?|"
            r"Scope\s+of|Substrate\s+scope|Reaction\s+conditions|"
            r"Mechanistic\s+(?:studies|investigations|experiments)|"
            r"Proposed\s+(?:mechanism|catalytic)|"
            r"Light\s+on\s+and\s+off\s+study|"
            r"TBADT/nickel\s+co-catalyzed)\b",
            rest,
            re.I,
        )
        if (
            not re.match(r"^[.:：](?:\s|$)", rest)
            and not (bold and re.match(r"^[A-Z(]", rest))
            and not caption_phrase
            and not corroborated
        ):
            continue
        if key in seen:
            continue
        seen.add(key)
        yield text, box, match


def explicit_fields(headers, values):
    """Only copy explicit columns. Do not infer conditions from nearby prose."""
    result = {}
    mapping = {
        "solvent": r"solvent|溶剂",
        "temperature": r"temp|温度",
        "time": r"^time|时间",
        "wavelength": r"wavelength|波长",
        "base": r"^base|碱",
        "additives": r"additive|添加剂",
        "scale": r"scale|规模",
        "atmosphere": r"atmosphere|气氛",
        "ratio": r"^ratio|比例",
        "light": r"light|power|光源",
    }
    for h, v in zip(headers, values):
        if not v:
            continue
        for field, pattern in mapping.items():
            if re.search(pattern, h, re.I):
                result[field] = v
    # Yields are left for verification: tables often contain several yield columns.
    return result


def common_fields(region):
    # Read only the caption's conditions paragraph before the table, not discussion.
    prefix = region.split("<table", 1)[0]
    text = plain(prefix)
    m = re.search(
        r"(?:reactions? (?:were|was) (?:conducted|performed)|reaction conditions)\b(.+?)(?:\.\s+(?:[A-Z]|<)|$)",
        text,
        re.I,
    )
    if not m:
        return {}
    text = m[0]
    patterns = {
        "wavelength": r"\b\d+(?:\.\d+)?\s*nm\b",
        "light": r"\b\d+(?:\.\d+)?\s*W\s*(?:LED)?\b",
        "time": r"\b\d+(?:\.\d+)?\s*(?:hours?|hrs?|min(?:utes)?)\b",
        "temperature": r"\broom temperature\b|[-−]?\d+(?:\.\d+)?\s*°\s*C",
        "scale": r"\b\d+(?:\.\d+)?\s*mmol\b",
        "solvent": r"\b\d+(?:\.\d+)?\s*mL\s+(?:acetone|acetonitrile|dichloromethane|toluene|methanol|ethanol|THF|DMSO|DMF)\b",
    }
    return {
        key: matches[0]
        for key, pattern in patterns.items()
        if len(matches := re.findall(pattern, text, re.I)) == 1
    }


def illustration(page, pattern, hints=None):
    """PDF-region crop supports vector artwork. Keep a full column including footnotes.
    If caption placement is ambiguous, use the complete page rather than omit content.
    """
    lines = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = "".join(span["text"] for span in line.get("spans", [])).strip()
            if text:
                lines.append((text, line["bbox"]))
    matches = [
        box for text, box, _ in caption_lines(page, hints) if pattern.match(text)
    ]
    if len(matches) != 1:
        return None
    c = matches[0]
    w = page.rect.width
    h = page.rect.height
    # Only use column crops for clearly separated two-column captions.
    if c[0] > w * 0.48:
        left, right = w * 0.48, w
    elif c[2] < w * 0.54:
        left, right = 0, w * 0.52
    else:
        return None
    # A figure or text spanning the gutter makes column cropping unsafe.
    for b in page.get_text("blocks"):
        if b[0] < w * 0.45 and b[2] > w * 0.55 and b[3] > h * 0.12 and b[1] < h * 0.9:
            return None
    for drawing in page.get_drawings():
        r = drawing["rect"]
        if r.x0 < w * 0.45 and r.x1 > w * 0.55 and r.y1 > h * 0.12 and r.y0 < h * 0.9:
            return None
    for image in page.get_image_info():
        x0, y0, x1, y1 = image["bbox"]
        if x0 < w * 0.45 and x1 > w * 0.55 and y1 > h * 0.12 and y0 < h * 0.9:
            return None
    # Include full vertical extent: reaction schemes can precede the caption,
    # and footnotes can follow the scope by a considerable distance.
    return [left / w, 0, right / w, 1]


def entry_candidates(md, pdf, molecules=()):
    hints = caption_hints(md)
    captions = list(CAPTION.finditer(md))
    found = []
    seen = set()
    for i, match in enumerate(captions):
        locator = f"{match[1].rstrip('.')} {match[2]}"
        if locator.lower() in seen:
            continue
        seen.add(locator.lower())
        start = match.start()
        preceding = md[:start]
        image = re.search(r"!\[[^\]]*\]\([^)]+\)\s*$", preceding)
        if image:
            start = image.start()
        end = captions[i + 1].start() if i + 1 < len(captions) else len(md)
        if i + 1 < len(captions):
            next_image = re.search(r"!\[[^\]]*\]\([^)]+\)\s*$", md[:end])
            if next_image and next_image.start() > match.end():
                end = next_image.start()
        region = md[start:end]
        # A caption must be located in the PDF, not merely mentioned in a paragraph.
        pattern = re.compile(
            r"^\s*"
            + re.escape(match[1].rstrip("."))
            + r"\.?\s*"
            + re.escape(match[2])
            + r"\b",
            re.I,
        )
        page = None
        for pi, p in enumerate(pdf):
            if any(pattern.match(text) for text, _, _ in caption_lines(p, hints)):
                page = pi + 1
                break
        if page is None:
            continue
        crop = illustration(pdf[page - 1], pattern, hints)
        parser = Tables()
        parser.feed(region)
        tables = parser.tables
        if not tables:
            lines = [line.strip() for line in region.splitlines()]
            for n, line in enumerate(lines[:-1]):
                if "|" in line and re.fullmatch(r"[\s|:\-]+", lines[n + 1] or "x"):
                    rows = [[c.strip() for c in line.strip("|").split("|")]]
                    for row in lines[n + 2 :]:
                        if "|" not in row:
                            break
                        rows.append([c.strip() for c in row.strip("|").split("|")])
                    tables.append(rows)
        entries = []
        common = common_fields(region)
        for rows in tables:
            if len(rows) < 2:
                continue
            headers = rows[0]
            entry_index = next(
                (
                    j
                    for j, h in enumerate(headers)
                    if re.fullmatch(r"entry|entry\s*no\.?|no\.?|条目|编号", h, re.I)
                ),
                None,
            )
            if entry_index is None:
                continue
            for row in rows[1:]:
                if len(row) != len(headers) or not re.fullmatch(
                    r"\d+[a-z]?", row[entry_index], re.I
                ):
                    continue
                entry = row[entry_index]
                evidence = "；".join(f"{h}: {v}" for h, v in zip(headers, row))
                variation_index = next(
                    (
                        j
                        for j, h in enumerate(headers)
                        if re.search(r"variation|deviation|改动|变化", h, re.I)
                    ),
                    None,
                )
                variation = row[variation_index] if variation_index is not None else ""
                inherited = {}
                if variation_index is not None and re.fullmatch(
                    r"none|standard|无|—|-", variation, re.I
                ):
                    inherited = dict(common)
                elif variation_index is not None and re.fullmatch(
                    r"L\d+\s+instead of\s+L\d+", variation, re.I
                ):
                    # Explicit ligand-only substitution: physical conditions unchanged.
                    inherited = dict(common)
                inherited.update(explicit_fields(headers, row))
                compact = re.sub(r"\\[A-Za-z]+|[{}_\s]", "", variation)
                alternatives = bool(
                    re.search(r"\bor\b", variation, re.I)
                    or re.search(r"or(?=[A-Z0-9\[])", compact)
                )
                if alternatives:
                    inherited = {}
                entries.append(
                    dict(
                        label=f"{locator} · Entry {entry}",
                        fields=inherited,
                        row_text=evidence,
                        group_only=alternatives,
                    )
                )
        # Schemes / image-only scopes are groups for admin review, never a fake reaction.
        page_scopes = re.findall(
            r"(?im)^\s*Table\s*\d+[^\n]*(?:scope|底物范围)[^\n]*",
            pdf[page - 1].get_text(),
        )
        scope_box = crop or ([0, 0, 1, 1] if len(page_scopes) == 1 else None)
        if (
            not entries
            and re.search(r"\bscope\b|底物范围", plain(match[0]), re.I)
            and scope_box
        ):
            labels = {}
            for m in molecules:
                box = m.bbox
                if m.page != page or not box or len(box) != 4:
                    continue
                x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
                if (
                    scope_box[0] <= x <= scope_box[2]
                    and scope_box[1] <= y <= scope_box[3]
                    and re.fullmatch(r"\d+[a-z]+", m.label or "", re.I)
                ):
                    labels.setdefault(m.label, []).append(m.id)
            for label, ids in labels.items():
                entries.append(
                    dict(
                        label=f"{locator} · 编号 {label}（待核对反应）",
                        fields={},
                        row_text=f"图中编号 {label}；请确认其为独立反应产物，再补齐底物、条件、脚注和产率。",
                        group_only=False,
                        molecule_candidates=ids,
                        scope_candidate=True,
                    )
                )
        if not entries:
            entries = [dict(label=f"{locator} · 待拆分", fields={}, row_text="")]
        for entry in entries:
            entry.update(
                locator=locator,
                page=page,
                source=region[:16000],
                crop=crop,
                group_only=entry.get("group_only", not bool(entry["row_text"])),
            )
            found.append(entry)
    return found


def candidates(md, pdf, molecules=()):
    """One task per caption; annotators add or copy reaction rows themselves."""
    groups = {}
    hints = caption_hints(md)
    for item in entry_candidates(md, pdf, molecules):
        key = item["locator"].lower()
        if key not in groups:
            groups[key] = dict(
                item,
                label=item["locator"],
                fields={},
                row_text="",
                group_only=False,
                scope_candidate=False,
                records=[],
            )
        # Preserve extracted tables as source evidence, without pre-creating
        # annotation rows. Copying a filled reaction appends a new child record.
    # Image-only scopes can be absent from Markdown. PDF captions are sufficient
    # to create a task; molecules and conditions remain human assignments.
    for pi, page in enumerate(pdf):
        for text, box, m in caption_lines(page, hints):
            locator = f"{m[1].rstrip('.').title()} {m[2]}"
            key = locator.lower()
            if key in groups:
                continue
            pattern = re.compile(
                r"^"
                + re.escape(m[1].rstrip("."))
                + r"\.?\s*"
                + re.escape(m[2])
                + r"\b",
                re.I,
            )
            groups[key] = dict(
                label=locator,
                locator=locator,
                page=pi + 1,
                source=text,
                fields={},
                row_text="",
                group_only=False,
                records=[],
                crop=illustration(page, pattern, hints),
            )
    return sorted(groups.values(), key=lambda item: (item["page"], item["locator"]))
