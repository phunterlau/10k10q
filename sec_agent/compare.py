from __future__ import annotations

from collections import defaultdict
from datetime import date as _date
from pathlib import Path
from typing import Any

from .utils import ensure_dir, pct_change, read_jsonl, safe_float, write_json, write_jsonl


# ---------------------------------------------------------------------------
# Period helpers
# ---------------------------------------------------------------------------

def _month_delta(d1: str, d2: str) -> int:
    """Integer month count between two ISO date strings (d2 - d1 in months)."""
    a = _date.fromisoformat(d1)
    b = _date.fromisoformat(d2)
    return (b.year - a.year) * 12 + (b.month - a.month)


def _classify_change_type(
    from_end: str,
    to_end: str,
    from_months: int | None,
    to_months: int | None,
) -> str:
    """Return 'QoQ', 'YoY', or 'cross_period' for a trend step.

    QoQ: same duration, consecutive periods 3 months apart.
    YoY: same duration, periods 12 months apart (same quarter, different year).
    cross_period: different durations or any other interval.
    """
    period_delta = _month_delta(from_end, to_end)
    if from_months is not None and to_months is not None and from_months == to_months:
        if period_delta == 3:
            return "QoQ"
        if period_delta == 12:
            return "YoY"
    return "cross_period"


def _duration_months(period_end: str | None, period_start: str | None) -> int | None:
    """Compute duration_months from ISO start/end strings.

    Uses the convention that SEC periods start on the 1st of a month and end on the
    last day: _month_delta(start, end) + 1 gives the correct count
    (e.g. Jan 1 → Mar 31 = month_delta 2 + 1 = 3).
    """
    if not period_end or not period_start:
        return None
    return _month_delta(period_start, period_end) + 1


# ---------------------------------------------------------------------------
# Helpers for extracting period keys from facts
# ---------------------------------------------------------------------------

def _period_end(fact: dict[str, Any]) -> str | None:
    pe = fact.get("period_end")
    if pe:
        return pe
    period = fact.get("period") or {}
    return period.get("endDate") or period.get("instant")


def _period_start(fact: dict[str, Any]) -> str | None:
    ps = fact.get("period_start")
    if ps:
        return ps
    period = fact.get("period") or {}
    return period.get("startDate")


def _dims_key(fact: dict[str, Any]) -> tuple:
    dims = fact.get("dimensions") or []
    return tuple(sorted((d.get("dimension", ""), d.get("value", "")) for d in dims))


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def load_all_filing_facts(ticker_root: str | Path) -> list[dict[str, Any]]:
    """Load facts.jsonl from every normalized filing directory."""
    root = Path(ticker_root) / "normalized"
    facts: list[dict[str, Any]] = []
    if not root.exists():
        return facts
    for nd in sorted(root.iterdir()):
        if nd.is_dir() and (nd / "facts.jsonl").exists():
            facts.extend(read_jsonl(nd / "facts.jsonl"))
    return facts


def load_all_filing_cells(ticker_root: str | Path) -> list[dict[str, Any]]:
    """Load table_cells.jsonl from every normalized filing directory."""
    root = Path(ticker_root) / "normalized"
    cells: list[dict[str, Any]] = []
    if not root.exists():
        return cells
    for nd in sorted(root.iterdir()):
        if nd.is_dir() and (nd / "table_cells.jsonl").exists():
            cells.extend(read_jsonl(nd / "table_cells.jsonl"))
    return cells


# ---------------------------------------------------------------------------
# Time-series builders
# ---------------------------------------------------------------------------

def build_concept_timeseries(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group facts by (concept, unit, dimensions) and produce sorted time-series with trend.

    Duplicate period_ends are resolved by preferring the latest filing_date (most recent restatement).
    Concepts with fewer than 1 distinct period are omitted.
    """
    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for f in facts:
        concept = f.get("concept") or ""
        unit = f.get("unit") or ""
        dims = _dims_key(f)
        pe = _period_end(f)
        val = safe_float(f.get("value"))
        if not concept or not pe or val is None:
            continue
        groups[(concept, unit, dims)].append(f)

    result: list[dict[str, Any]] = []
    for (concept, unit, dims), entries in groups.items():
        # Deduplicate by period_end, keeping latest filing_date (most recent restatement wins)
        deduped: dict[str, dict[str, Any]] = {}
        for e in sorted(entries, key=lambda x: x.get("filing_date") or ""):
            k = _period_end(e) or ""
            deduped[k] = e

        period_list = sorted(deduped.values(), key=lambda x: _period_end(x) or "")

        trend: list[dict[str, Any]] = []
        for i in range(1, len(period_list)):
            prev, curr = period_list[i - 1], period_list[i]
            pv = safe_float(prev.get("value"))
            cv = safe_float(curr.get("value"))
            if pv is None or cv is None:
                continue
            prev_end = _period_end(prev) or ""
            curr_end = _period_end(curr) or ""
            from_m = _duration_months(prev_end, _period_start(prev))
            to_m = _duration_months(curr_end, _period_start(curr))
            trend.append(
                {
                    "from_period_end": prev_end,
                    "to_period_end": curr_end,
                    "from_value": pv,
                    "to_value": cv,
                    "change": cv - pv,
                    "change_pct": pct_change(cv, pv),
                    "change_type": _classify_change_type(prev_end, curr_end, from_m, to_m),
                    "from_accession": prev.get("accession"),
                    "to_accession": curr.get("accession"),
                    "from_source": prev.get("source"),
                    "to_source": curr.get("source"),
                }
            )

        result.append(
            {
                "concept": concept,
                "unit": unit,
                "dimensions": list(dims),
                "label": (period_list[-1].get("label") or ""),
                "periods": [
                    {
                        "period_end": _period_end(e),
                        "period_start": _period_start(e),
                        "period_type": e.get("period_type"),
                        "value": safe_float(e.get("value")),
                        "accession": e.get("accession"),
                        "form": e.get("form"),
                        "filing_date": e.get("filing_date"),
                        "source": e.get("source"),
                    }
                    for e in period_list
                ],
                "trend": trend,
            }
        )

    return result


def build_cell_timeseries(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group period-normalised table cells by (row_label, unit) and produce time-series.

    Only cells that have col_period_end (set by the updated table_extractor) are included.
    Dedup policy: first occurrence wins for a given period_end.  Since cells are loaded via
    sorted(root.iterdir()), the alphabetically earliest filing directory (format
    YYYY-MM-DD_form_accession, so the oldest filing by date) takes precedence over later
    restated filings.  This is intentional: prefer raw original observation, flag changes
    in trend rather than silently substituting restated values.
    """
    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for c in cells:
        pe = c.get("col_period_end")
        if not pe:
            continue
        row_key = " / ".join(c.get("row_path") or [])
        if not row_key:
            continue
        unit = c.get("unit") or ""
        nv = c.get("normalized_value")
        dv = c.get("display_value")
        val = safe_float(nv) if nv is not None else safe_float(dv)
        if val is None:
            continue
        groups[(row_key, unit)].append(
            {
                "row_label": row_key,
                "unit": unit,
                "period_end": pe,
                "period_start": c.get("col_period_start"),
                "period_type": c.get("col_period_type"),
                "duration_months": c.get("col_duration_months"),
                "value": val,
                "cell_id": c.get("cell_id"),
                "table_id": c.get("table_id"),
                "accession": c.get("accession"),
                "form": c.get("form"),
            }
        )

    result: list[dict[str, Any]] = []
    for (row_key, unit), entries in groups.items():
        # Deduplicate: earliest filing wins (later filings may restate, prefer first observation)
        deduped: dict[str, dict[str, Any]] = {}
        for e in sorted(entries, key=lambda x: x["period_end"]):
            if e["period_end"] not in deduped:
                deduped[e["period_end"]] = e
        period_list = sorted(deduped.values(), key=lambda x: x["period_end"])

        trend: list[dict[str, Any]] = []
        for i in range(1, len(period_list)):
            prev, curr = period_list[i - 1], period_list[i]
            trend.append(
                {
                    "from_period_end": prev["period_end"],
                    "to_period_end": curr["period_end"],
                    "from_value": prev["value"],
                    "to_value": curr["value"],
                    "change": curr["value"] - prev["value"],
                    "change_pct": pct_change(curr["value"], prev["value"]),
                    "change_type": _classify_change_type(
                        prev["period_end"], curr["period_end"],
                        prev.get("duration_months"), curr.get("duration_months"),
                    ),
                    "from_cell_id": prev.get("cell_id"),
                    "to_cell_id": curr.get("cell_id"),
                }
            )

        result.append(
            {
                "row_label": row_key,
                "unit": unit,
                "periods": period_list,
                "trend": trend,
            }
        )

    return result


# ---------------------------------------------------------------------------
# Top-level pipeline entry point
# ---------------------------------------------------------------------------

def compute_cross_filing_diff(
    ticker: str,
    workspace: str | Path,
) -> dict[str, Any]:
    """Pre-compute cross-filing time-series and write to artifacts/.

    Uses companyfacts_timeseries.jsonl (EDGAR API, taxonomy-aligned) when present;
    falls back to iXBRL-extracted facts.jsonl files from normalised dirs.

    Writes:
      artifacts/cross_filing_facts.jsonl   — per-concept time-series + trend
      artifacts/cross_filing_cells.jsonl   — per-row-label time-series + trend
      artifacts/cross_filing_summary.json  — counts and metadata
    """
    ticker_root = Path(workspace) / ticker.upper()
    artifact_dir = ensure_dir(ticker_root / "artifacts")

    cf_ts_path = ticker_root / "source" / "companyfacts_timeseries.jsonl"
    if cf_ts_path.exists():
        fact_records = read_jsonl(cf_ts_path)
        fact_source = "edgar_companyfacts"
    else:
        fact_records = load_all_filing_facts(ticker_root)
        fact_source = "ixbrl_extraction"

    fact_ts = build_concept_timeseries(fact_records)
    cells = load_all_filing_cells(ticker_root)
    cell_ts = build_cell_timeseries(cells)

    write_jsonl(artifact_dir / "cross_filing_facts.jsonl", fact_ts)
    write_jsonl(artifact_dir / "cross_filing_cells.jsonl", cell_ts)

    summary: dict[str, Any] = {
        "ticker": ticker.upper(),
        "fact_series_count": len(fact_ts),
        "cell_series_count": len(cell_ts),
        "input_fact_records": len(fact_records),
        "input_cell_records": len(cells),
        "fact_source": fact_source,
        "has_companyfacts": cf_ts_path.exists(),
    }
    write_json(artifact_dir / "cross_filing_summary.json", summary)
    return summary
