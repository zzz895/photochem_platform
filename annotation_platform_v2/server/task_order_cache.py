"""Read-only, per-worker PDF caption cache. No database or upload writes."""

from functools import lru_cache
from pathlib import Path
import re
import fitz
from import_tasks import caption_lines


@lru_cache(maxsize=256)
def _orders(path, signature, entries):
    result = {rid: [page, 2, 10**9, 0] for rid, page, locator in entries}
    page_captions = {}
    try:
        with fitz.open(path) as pdf:
            for rid, page_number, locator in entries:
                match = re.match(
                    r"^(Table|Scheme|Fig(?:ure)?\.?)\s*(\d+[A-Za-z]?)\b", locator, re.I
                )
                if not match or not 1 <= page_number <= len(pdf):
                    continue
                kind = (
                    r"Fig(?:ure)?\.?"
                    if match[1].lower().startswith("fig")
                    else re.escape(match[1])
                )
                pattern = re.compile(
                    r"^" + kind + r"\s*" + re.escape(match[2]) + r"\b", re.I
                )
                if page_number not in page_captions:
                    page = pdf[page_number - 1]
                    page_captions[page_number] = (
                        page.rect.width,
                        page.rect.height,
                        list(caption_lines(page)),
                    )
                width, height, captions = page_captions[page_number]
                positions = []
                for text, box, _ in captions:
                    if pattern.match(text):
                        x, y, _, _ = box
                        positions.append(
                            [
                                page_number,
                                0 if x < width / 2 else 1,
                                y / height,
                                x / width,
                            ]
                        )
                if positions:
                    result[rid] = min(positions)
    except (OSError, RuntimeError, ValueError):
        # Bad PDFs must not prevent login or task listing. The fallback is cached too.
        from flask import current_app

        current_app.logger.warning(
            "PDF caption order unavailable: %s", Path(path).parent.name
        )
    return result


def task_orders(root, rows):
    grouped = {}
    for row in rows:
        grouped.setdefault(row.document_id, []).append((row.id, row.page, row.locator))
    result = {}
    for did, entries in grouped.items():
        path = Path(root) / did / "source.pdf"
        try:
            stat = path.stat()
            signature = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
        except OSError:
            signature = None
        # Page/locator changes and replaced PDFs automatically produce a new cache key.
        result.update(_orders(str(path), signature, tuple(sorted(entries))))
    return result
