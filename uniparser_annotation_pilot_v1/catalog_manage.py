"""Update catalog metadata or attach main-text Markdown; source reactions unchanged."""

import argparse, json, hashlib
from pathlib import Path
from database_catalog import connect
from catalog_source import paper_id
from psycopg.types.json import Jsonb


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--doi", required=True)
    p.add_argument("--category")
    p.add_argument("--subcategory")
    p.add_argument("--markdown", type=Path)
    p.add_argument("--replace-markdown", action="store_true")
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    doi = a.doi.strip().lower().removeprefix("https://doi.org/")
    if all(x is None for x in (a.category, a.subcategory, a.markdown)):
        p.error("请指定分类或正文 Markdown")
    if a.category is not None and not a.category.strip():
        p.error("大类不能为空；重置可填 待分类")
    md = a.markdown.read_text(encoding="utf-8") if a.markdown else None
    if md is not None and not md.strip():
        raise ValueError("Markdown 为空")
    with connect() as c:
        row = c.execute(
            "SELECT payload,markdown FROM rag_demo.catalog_documents WHERE doi=%s FOR UPDATE",
            (doi,),
        ).fetchone()
        if not row:
            raise ValueError("未找到此 DOI")
        payload, oldmd = row
        if md is not None and oldmd.strip() and oldmd != md and not a.replace_markdown:
            raise ValueError("已存在正文；确认替换需 --replace-markdown")
        for key, value in [("category", a.category), ("subcategory", a.subcategory)]:
            if value is not None:
                payload[key] = value.strip()
        if md is not None:
            payload.update(
                markdown_status="provided",
                source_scope="main",
                sha256=hashlib.sha256(md.encode()).hexdigest(),
            )
        if a.apply:
            c.execute(
                "UPDATE rag_demo.catalog_documents SET payload=%s,markdown=%s WHERE doi=%s",
                (Jsonb(payload), md if md is not None else oldmd, doi),
            )
            if a.category is not None or a.subcategory is not None:
                fields = {k: payload.get(k, "") for k in ("category", "subcategory")}
                c.execute(
                    "UPDATE rag_search.documents SET metadata=metadata||%s WHERE paper=%s AND metadata->>'catalog_doi'=%s",
                    (Jsonb(fields), paper_id(doi), doi),
                )
    print(
        json.dumps(
            dict(
                doi=doi,
                applied=a.apply,
                category=payload.get("category"),
                subcategory=payload.get("subcategory"),
                markdown_changed=md is not None and md != oldmd,
                reindex_required=md is not None and md != oldmd,
            ),
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
