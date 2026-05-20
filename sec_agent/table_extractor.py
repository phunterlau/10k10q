from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from bs4 import BeautifulSoup, Tag

from .period_parser import parse_col_path_period
from .utils import sha256_text


@dataclass
class ParsedNumber:
    raw_text: str
    display_value: float | None
    normalized_value: float | None
    unit: str | None
    scale: int
    is_negative: bool
    is_percent: bool


UNIT_PATTERNS = [
    (re.compile(r"\bin\s+thousands\b", re.I), 1000),
    (re.compile(r"\bin\s+millions\b", re.I), 1_000_000),
    (re.compile(r"\$\s*in\s+thousands\b", re.I), 1000),
    (re.compile(r"\$\s*in\s+millions\b", re.I), 1_000_000),
]


def infer_scale(text: str) -> int:
    for pat, scale in UNIT_PATTERNS:
        if pat.search(text or ""):
            return scale
    return 1


def infer_unit(text: str, raw: str = "") -> str | None:
    joined = f"{text} {raw}"
    if "$" in joined or re.search(r"\bUSD\b|dollars", joined, re.I):
        return "USD"
    if "%" in joined or re.search(r"percent|percentage", joined, re.I):
        return "PERCENT"
    if re.search(r"shares", joined, re.I):
        return "SHARES"
    return None


def parse_number(raw_text: str, scale_hint: int = 1, unit_hint_text: str = "") -> ParsedNumber:
    raw = (raw_text or "").strip()
    if not raw or raw in {"—", "–", "-", "n/a", "N/A"}:
        return ParsedNumber(raw, None, None, infer_unit(unit_hint_text, raw), scale_hint, False, False)
    is_percent = "%" in raw
    raw_no_currency = raw.replace("$", "").strip()
    is_negative = raw_no_currency.startswith("(") and raw_no_currency.endswith(")")
    text = raw_no_currency.replace(",", "").replace("%", "").strip()
    text = text.replace("(", "").replace(")", "")
    # Remove common footnote markers / superscripts at end.
    text = re.sub(r"(?<=\d)[A-Za-z†‡*]+$", "", text)
    try:
        val = float(text)
    except ValueError:
        return ParsedNumber(raw, None, None, infer_unit(unit_hint_text, raw), scale_hint, is_negative, is_percent)
    if is_negative:
        val = -abs(val)
    unit = "PERCENT" if is_percent else infer_unit(unit_hint_text, raw)
    normalized = val if is_percent else val * scale_hint
    return ParsedNumber(raw, val, normalized, unit, scale_hint, is_negative, is_percent)


def reconstruct_table_grid(table: Tag) -> list[list[dict[str, Any]]]:
    """Reconstruct an HTML table into a rectangular grid respecting rowspan/colspan."""
    grid: list[list[dict[str, Any] | None]] = []
    spans: dict[tuple[int, int], dict[str, Any]] = {}
    rows = table.find_all("tr")
    for r_idx, tr in enumerate(rows):
        row: list[dict[str, Any] | None] = []
        c_idx = 0
        while (r_idx, c_idx) in spans:
            row.append(spans.pop((r_idx, c_idx)))
            c_idx += 1
        for cell in tr.find_all(["td", "th"], recursive=False):
            while (r_idx, c_idx) in spans:
                row.append(spans.pop((r_idx, c_idx)))
                c_idx += 1
            rowspan = int(cell.get("rowspan", 1) or 1)
            colspan = int(cell.get("colspan", 1) or 1)
            text = cell.get_text(" ", strip=True)
            item = {
                "text": re.sub(r"\s+", " ", text).strip(),
                "tag": cell.name,
                "is_header": cell.name == "th" or "font-weight" in str(cell.get("style", "")).lower(),
                "rowspan": rowspan,
                "colspan": colspan,
                "html": str(cell),
            }
            for dc in range(colspan):
                row.append(item | {"span_origin": dc == 0})
            for dr in range(1, rowspan):
                for dc in range(colspan):
                    spans[(r_idx + dr, c_idx + dc)] = item | {"span_origin": False}
            c_idx += colspan
        grid.append(row)  # type: ignore[arg-type]
    width = max((len(r) for r in grid), default=0)
    rectangular: list[list[dict[str, Any]]] = []
    for row in grid:
        filled = []
        for cell in row:
            filled.append(cell or {"text": "", "tag": "td", "is_header": False})
        while len(filled) < width:
            filled.append({"text": "", "tag": "td", "is_header": False})
        rectangular.append(filled)
    return rectangular


def _find_caption(table: Tag) -> str:
    caption = table.find("caption")
    if caption:
        return caption.get_text(" ", strip=True)
    # SEC tables frequently have nearby bold/strong text rather than a caption.
    prev_texts = []
    node = table.previous_sibling
    steps = 0
    while node is not None and steps < 8:
        if isinstance(node, Tag):
            txt = node.get_text(" ", strip=True)
            if txt:
                prev_texts.append(txt)
        node = node.previous_sibling
        steps += 1
    return " | ".join(reversed(prev_texts[-2:]))[:300]


def _nearby_text(table: Tag) -> str:
    pieces = [_find_caption(table)]
    for node in [table.previous_sibling, table.next_sibling]:
        steps = 0
        while node is not None and steps < 4:
            if isinstance(node, Tag):
                txt = node.get_text(" ", strip=True)
                if txt:
                    pieces.append(txt)
                    break
            node = node.previous_sibling if steps < 2 else node.next_sibling
            steps += 1
    return " ".join(pieces)


_YEAR_RE = re.compile(r"^(19|20|21)\d{2}$")
_SYMBOL_ONLY = frozenset({"$", "€", "£", "¥", "¢", "%", "—", "-"})


def _is_header_token(text: str) -> bool:
    """Return True if *text* is a header marker rather than a data value.

    Standalone calendar years (1900-2149) and bare currency/percent symbols are
    column header labels, not numeric data, even though parse_number would succeed
    on them.  Treating them as non-numeric lets _header_rows extend past the year
    row in two-row column headers like 'Year Ended December 31,' / '2025'.
    """
    t = text.strip()
    return bool(_YEAR_RE.match(t)) or t in _SYMBOL_ONLY


def _header_rows(grid: list[list[dict[str, Any]]]) -> int:
    """Count leading header rows.

    A row is a header if it contains no unambiguous data values — i.e. no cells
    that parse as a number AND are not a year/symbol header token.  The old
    'header_like >= half-width' OR-path is intentionally removed: wide tables
    with many spacer columns would otherwise absorb real data rows (like
    'Net revenues') into the header section.
    """
    count = 0
    for row in grid[:6]:
        texts = [c.get("text", "") for c in row]
        numeric_like = sum(
            1 for t in texts
            if parse_number(t).display_value is not None and not _is_header_token(t)
        )
        if numeric_like == 0:
            count += 1
        else:
            break
    return max(1, count) if grid else 0


def _col_paths(grid: list[list[dict[str, Any]]], header_n: int) -> list[list[str]]:
    if not grid:
        return []
    width = len(grid[0])
    paths: list[list[str]] = []
    for c in range(width):
        parts = []
        for r in range(header_n):
            txt = grid[r][c].get("text", "").strip()
            if txt and txt not in parts:
                parts.append(txt)
        paths.append(parts or [f"Column {c+1}"])
    return paths


def table_to_markdown(grid: list[list[dict[str, Any]]], max_rows: int | None = None) -> str:
    rows = grid[: max_rows or len(grid)]
    if not rows:
        return ""
    width = len(rows[0])
    lines = []
    header = [rows[0][c].get("text", "") for c in range(width)]
    lines.append("| " + " | ".join(header) + " |")
    lines.append("| " + " | ".join(["---"] * width) + " |")
    for row in rows[1:]:
        lines.append("| " + " | ".join((c.get("text", "") or "").replace("|", " ") for c in row) + " |")
    return "\n".join(lines) + "\n"


def classify_table(caption: str, grid: list[list[dict[str, Any]]]) -> str:
    text = " ".join([caption] + [c.get("text", "") for row in grid[:6] for c in row]).lower()
    if any(k in text for k in ["statement of operations", "balance sheets", "cash flows", "stockholders"]):
        return "xbrl_backed_financial_statement"
    if any(k in text for k in ["revenue", "customer", "inventory", "debt", "lease", "compensation"]):
        return "footnote_schedule"
    return "narrative_or_other_table"


def extract_tables(html: str, accession: str = "", form: str = "", filing_date: str = "") -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    soup = BeautifulSoup(html, "lxml")
    tables: list[dict[str, Any]] = []
    cells: list[dict[str, Any]] = []
    markdowns: dict[str, str] = {}
    for idx, table in enumerate(soup.find_all("table")):
        grid = reconstruct_table_grid(table)
        if not grid or len(grid) < 2:
            continue
        caption = _find_caption(table)
        nearby = _nearby_text(table)
        scale = infer_scale(nearby + " " + caption)
        unit_hint = infer_unit(nearby)
        table_id = f"TABLE_{idx+1:04d}"
        header_n = _header_rows(grid)
        col_paths = _col_paths(grid, header_n)
        col_periods = [parse_col_path_period(cp) for cp in col_paths]
        table_type = classify_table(caption, grid)
        md = table_to_markdown(grid)
        markdowns[table_id] = md
        table_obj = {
            "table_id": table_id,
            "accession": accession,
            "form": form,
            "filing_date": filing_date,
            "caption": caption,
            "table_type": table_type,
            "unit_hint": unit_hint,
            "scale_hint": scale,
            "row_count": len(grid),
            "col_count": len(grid[0]),
            "header_rows": header_n,
            "markdown_path": f"table_markdown/{table_id}.md",
            "source_html_sha256": sha256_text(str(table)),
            "confidence": 0.85 if caption or table_type != "narrative_or_other_table" else 0.7,
        }
        tables.append(table_obj)
        for r_idx, row in enumerate(grid[header_n:], start=header_n):
            row_label_parts = []
            # Heuristic: first non-empty left-side cell is row label.
            for c in range(min(3, len(row))):
                txt = row[c].get("text", "").strip()
                if txt and parse_number(txt).display_value is None:
                    row_label_parts.append(txt)
                    break
            row_path = row_label_parts or [f"Row {r_idx+1}"]
            for c_idx, cell in enumerate(row):
                raw = cell.get("text", "").strip()
                parsed = parse_number(raw, scale_hint=scale, unit_hint_text=nearby)
                if parsed.display_value is None and not raw:
                    continue
                cell_id = f"{table_id}_R{r_idx+1:03d}_C{c_idx+1:03d}"
                col_period = col_periods[c_idx] if c_idx < len(col_periods) else {}
                cells.append(
                    {
                        "cell_id": cell_id,
                        "table_id": table_id,
                        "accession": accession,
                        "row_index": r_idx,
                        "col_index": c_idx,
                        "row_path": row_path,
                        "col_path": col_paths[c_idx] if c_idx < len(col_paths) else [f"Column {c_idx+1}"],
                        "col_period_start": col_period.get("period_start"),
                        "col_period_end": col_period.get("period_end"),
                        "col_period_type": col_period.get("period_type"),
                        "col_duration_months": col_period.get("duration_months"),
                        "raw_text": raw,
                        "display_value": parsed.display_value,
                        "normalized_value": parsed.normalized_value,
                        "unit": parsed.unit or unit_hint,
                        "scale": parsed.scale,
                        "is_negative": parsed.is_negative,
                        "is_percent": parsed.is_percent,
                        "source_html_sha256": sha256_text(cell.get("html", raw)),
                    }
                )
    return tables, cells, markdowns
