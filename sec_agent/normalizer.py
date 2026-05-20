from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from .ixbrl import extract_facts_from_package
from .table_extractor import extract_tables
from .utils import ensure_dir, read_json, sha256_text, slugify, write_json, write_jsonl

ITEM_RE = re.compile(
    r"\bItem\s+(1A|1B|1C|2|3|4|5|6|7A|7|8|9A|9B|9C|10|11|12|13|14|15|16|1|2|3)\.?\s*[:.\-–]?\s*(.*)",
    re.I,
)


def clean_text(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    text = text.replace("\xa0", " ")
    return text


def html_to_text_soup(html: str) -> BeautifulSoup:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return soup


def extract_paragraphs(html: str, accession: str = "", form: str = "", filing_date: str = "") -> list[dict[str, Any]]:
    soup = html_to_text_soup(html)
    paragraphs: list[dict[str, Any]] = []
    candidates = soup.find_all(["p", "div", "span"])
    seen = set()
    idx = 0
    for tag in candidates:
        # Avoid harvesting massive container divs.
        if tag.find(["p", "div", "table"]):
            continue
        txt = clean_text(tag.get_text(" ", strip=True))
        if len(txt) < 30:
            continue
        h = sha256_text(txt)
        if h in seen:
            continue
        seen.add(h)
        idx += 1
        paragraphs.append(
            {
                "paragraph_id": f"P{idx:06d}",
                "accession": accession,
                "form": form,
                "filing_date": filing_date,
                "text": txt,
                "text_sha256": h,
            }
        )
    return paragraphs


def extract_sections(paragraphs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for p in paragraphs:
        text = p["text"]
        m = ITEM_RE.search(text[:250])
        if m:
            if current:
                sections.append(current)
            item = f"Item {m.group(1).upper()}"
            title = clean_text(m.group(2))[:200]
            current = {
                "section_id": slugify(f"{item}_{title or p['paragraph_id']}"),
                "item": item,
                "title": title,
                "paragraph_ids": [p["paragraph_id"]],
                "text": text,
                "text_sha256": "",
            }
        elif current:
            current["paragraph_ids"].append(p["paragraph_id"])
            current["text"] += "\n\n" + text
        else:
            # preamble section
            current = {
                "section_id": "preamble",
                "item": None,
                "title": "Preamble",
                "paragraph_ids": [p["paragraph_id"]],
                "text": text,
                "text_sha256": "",
            }
    if current:
        sections.append(current)
    for s in sections:
        s["text_sha256"] = sha256_text(s["text"])
    return sections


def chunk_sections(sections: list[dict[str, Any]], target_chars: int = 4500, overlap_chars: int = 500) -> list[dict[str, Any]]:
    chunks = []
    for s in sections:
        text = s.get("text", "")
        if not text:
            continue
        start = 0
        idx = 0
        while start < len(text):
            end = min(len(text), start + target_chars)
            chunk_text = text[start:end]
            idx += 1
            chunks.append(
                {
                    "chunk_id": f"{s['section_id']}_CHUNK_{idx:03d}",
                    "section_id": s["section_id"],
                    "item": s.get("item"),
                    "title": s.get("title"),
                    "start_char": start,
                    "end_char": end,
                    "text": chunk_text,
                    "text_sha256": sha256_text(chunk_text),
                }
            )
            if end >= len(text):
                break
            start = max(0, end - overlap_chars)
    return chunks


def _load_manifest(package_dir: Path) -> dict[str, Any]:
    path = package_dir / "manifest.json"
    return read_json(path) if path.exists() else {}


def normalize_package(package_dir: str | Path, out_dir: str | Path) -> dict[str, Any]:
    package = Path(package_dir)
    out = Path(out_dir)
    ensure_dir(out)
    manifest = _load_manifest(package)
    filing = manifest.get("filing", {})
    accession = filing.get("accession", "")
    form = filing.get("form", "")
    filing_date = filing.get("filing_date", "")
    html_path = package / "primary.html"
    if not html_path.exists():
        raise FileNotFoundError(f"Missing primary.html in {package}")
    html = html_path.read_text(encoding="utf-8", errors="replace")

    paragraphs = extract_paragraphs(html, accession=accession, form=form, filing_date=filing_date)
    sections = extract_sections(paragraphs)
    chunks = chunk_sections(sections)
    tables, table_cells, markdowns = extract_tables(html, accession=accession, form=form, filing_date=filing_date)
    facts = extract_facts_from_package(package, accession=accession)

    filing_meta = {
        "package_dir": str(package),
        "accession": accession,
        "form": form,
        "filing_date": filing_date,
        "report_date": filing.get("report_date"),
        "primary_document": filing.get("primary_document"),
        "html_sha256": sha256_text(html),
        "counts": {
            "paragraphs": len(paragraphs),
            "sections": len(sections),
            "chunks": len(chunks),
            "tables": len(tables),
            "table_cells": len(table_cells),
            "facts": len(facts),
        },
    }

    write_json(out / "filing_meta.json", filing_meta)
    write_jsonl(out / "paragraphs.jsonl", paragraphs)
    write_jsonl(out / "sections.jsonl", sections)
    write_jsonl(out / "chunks.jsonl", chunks)
    write_jsonl(out / "tables.jsonl", tables)
    write_jsonl(out / "table_cells.jsonl", table_cells)
    write_jsonl(out / "facts.jsonl", facts)
    md_dir = ensure_dir(out / "table_markdown")
    for table_id, md in markdowns.items():
        (md_dir / f"{table_id}.md").write_text(md, encoding="utf-8")
    # A simple review-friendly section markdown.
    sections_md = []
    for s in sections:
        title = f"{s.get('item') or ''} {s.get('title') or ''}".strip() or s["section_id"]
        sections_md.append(f"# {title}\n\n{s.get('text','')}\n")
    (out / "sections.md").write_text("\n".join(sections_md), encoding="utf-8")
    return filing_meta


def normalize_ticker_workspace(ticker: str, workspace: str | Path) -> list[dict[str, Any]]:
    root = Path(workspace) / ticker.upper()
    source_filings = root / "source" / "filings"
    normalized_root = root / "normalized"
    ensure_dir(normalized_root)
    if not source_filings.exists():
        raise FileNotFoundError(f"No source filings found: {source_filings}")
    outputs = []
    for package in sorted(source_filings.iterdir()):
        if not package.is_dir() or not (package / "primary.html").exists():
            continue
        out = normalized_root / package.name
        outputs.append(normalize_package(package, out))
    return outputs
