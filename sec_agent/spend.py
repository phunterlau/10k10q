from __future__ import annotations

import re
from datetime import date as _date
from pathlib import Path
from typing import Any

from .config import load_config, spending_thresholds
from .utils import pct_change, read_json, read_jsonl, safe_float, write_json


def _label(row: dict[str, Any]) -> str:
    return " ".join(row.get("row_path") or []).lower()


def _col(row: dict[str, Any]) -> str:
    return " ".join(row.get("col_path") or []).lower()


def _match_any(text: str, patterns: list[str]) -> bool:
    return any(re.search(p, text, re.I) for p in patterns)


def pick_metric(cells: list[dict[str, Any]], patterns: list[str], avoid: list[str] | None = None) -> dict[str, Any] | None:
    avoid = avoid or []
    candidates = []
    for c in cells:
        val = safe_float(c.get("normalized_value"))
        if val is None:
            continue
        lab = _label(c)
        if avoid and _match_any(lab, avoid):
            continue
        if _match_any(lab, patterns):
            candidates.append(c)
    # Prefer non-percent USD-like values in statement tables.
    candidates.sort(key=lambda x: (x.get("unit") == "PERCENT", len(_label(x))))
    return candidates[0] if candidates else None


def pick_metrics_by_column(cells: list[dict[str, Any]], patterns: list[str]) -> list[dict[str, Any]]:
    return [c for c in cells if safe_float(c.get("normalized_value")) is not None and _match_any(_label(c), patterns)]


def _cell_period(cell: dict[str, Any] | None) -> str | None:
    """Return col_period_end from a selected cell, or None if absent."""
    return cell.get("col_period_end") if cell else None


# ---------------------------------------------------------------------------
# Cross-filing ratio trend helpers
# ---------------------------------------------------------------------------

_RATIO_KEYS: tuple[str, ...] = (
    "rd_intensity_pct",
    "sga_intensity_pct",
    "sbc_intensity_pct",
    "gross_margin_pct",
)


def _form_duration_months(form: str) -> int | None:
    """Infer period duration from form type. 10-KT (transition) is treated as 12m."""
    f = (form or "").upper()
    if "10-K" in f:
        return 12
    if "10-Q" in f:
        return 3
    return None


def _periods_apart_months(d1: str, d2: str) -> int:
    a = _date.fromisoformat(d1)
    b = _date.fromisoformat(d2)
    return (b.year - a.year) * 12 + (b.month - a.month)


def _classify_ratio_change_type(
    from_end: str, to_end: str,
    from_dur: int | None, to_dur: int | None,
) -> str:
    if from_dur and to_dur and from_dur == to_dur:
        delta = _periods_apart_months(from_end, to_end)
        if delta == 3:
            return "QoQ"
        if delta == 12:
            return "YoY"
    return "cross_period"


def _ratio_trend_steps(
    reports: list[dict[str, Any]],
    ratio_keys: tuple[str, ...] = _RATIO_KEYS,
) -> dict[str, list[dict[str, Any]]]:
    """Sequential QoQ/YoY deltas for each ratio across filings.

    period_end comes from features["period_end"] (Gap 2), falling back to
    filing["report_date"]. Dedup: latest filing_date wins per period_end
    (matches the restatement-preference policy of compare.build_concept_timeseries).
    """
    # Collect one observation per report
    observations: list[dict[str, Any]] = []
    for r in reports:
        filing = r.get("filing") or {}
        features = r.get("features") or {}
        period_end = features.get("period_end") or filing.get("report_date", "")
        if not period_end:
            continue
        observations.append({
            "period_end": period_end,
            "filing_date": filing.get("filing_date", ""),
            "form": filing.get("form", ""),
            "duration_months": _form_duration_months(filing.get("form", "")),
            **{k: features.get(k) for k in ratio_keys},
        })

    # Dedup by period_end: latest filing_date wins (most recent restatement)
    deduped: dict[str, dict[str, Any]] = {}
    for obs in sorted(observations, key=lambda x: x["filing_date"]):
        deduped[obs["period_end"]] = obs
    obs_sorted = sorted(deduped.values(), key=lambda x: x["period_end"])

    result: dict[str, list[dict[str, Any]]] = {k: [] for k in ratio_keys}
    for i in range(1, len(obs_sorted)):
        prev, curr = obs_sorted[i - 1], obs_sorted[i]
        change_type = _classify_ratio_change_type(
            prev["period_end"], curr["period_end"],
            prev["duration_months"], curr["duration_months"],
        )
        for k in ratio_keys:
            pv = safe_float(prev.get(k))
            cv = safe_float(curr.get(k))
            if pv is None or cv is None:
                continue
            result[k].append({
                "from_period_end": prev["period_end"],
                "to_period_end": curr["period_end"],
                "from_value": round(pv, 4),
                "to_value": round(cv, 4),
                "change": round(cv - pv, 4),
                "change_pct": pct_change(cv, pv),
                "change_type": change_type,
                "from_form": prev["form"],
                "to_form": curr["form"],
            })
    return result


def compute_spending_features(
    normalized_dir: str | Path,
    thresholds: dict[str, float] | None = None,
) -> dict[str, Any]:
    nd = Path(normalized_dir)
    t = thresholds or spending_thresholds()
    meta = read_json(nd / "filing_meta.json") if (nd / "filing_meta.json").exists() else {}
    cells = read_jsonl(nd / "table_cells.jsonl")
    facts = read_jsonl(nd / "facts.jsonl")

    # Heuristic current-period selection: the first matching cell from latest statement table.
    revenue = pick_metric(cells, [r"^net revenues?$", r"revenue"], avoid=[r"cost", r"deferred"])
    cogs = pick_metric(cells, [r"cost of revenues?"])
    rd = pick_metric(cells, [r"research and development", r"r&d"])
    sga = pick_metric(cells, [r"selling.*general.*administrative", r"sg&a"])
    net_loss = pick_metric(cells, [r"net loss", r"net income"])
    op_cash = pick_metric(cells, [r"net cash.*operating activities", r"operating activities"])
    capex = pick_metric(cells, [r"purchases of property", r"capital expenditures", r"property and equipment"])
    cash = pick_metric(cells, [r"cash and cash equivalents$", r"cash, cash equivalents"])
    inventory = pick_metric(cells, [r"inventor"])
    sbc = pick_metric(cells, [r"stock-based compensation", r"share-based compensation"])
    restructuring = pick_metric(cells, [r"restructur", r"impairment"])
    earnout = pick_metric(cells, [r"earnout", r"fair value"])

    def val(cell: dict[str, Any] | None) -> float | None:
        return safe_float(cell.get("normalized_value")) if cell else None

    revenue_v = val(revenue)
    cogs_v = val(cogs)
    rd_v = val(rd)
    sga_v = val(sga)
    sbc_v = val(sbc)
    op_cash_v = val(op_cash)
    capex_v = val(capex)
    cash_v = val(cash)

    features: dict[str, Any] = {
        "filing": meta,
        "selected_cells": {
            "revenue": revenue,
            "cost_of_revenue": cogs,
            "rd": rd,
            "sga": sga,
            "sbc": sbc,
            "net_loss": net_loss,
            "operating_cash_flow": op_cash,
            "capex": capex,
            "cash": cash,
            "inventory": inventory,
            "restructuring": restructuring,
            "earnout_or_fair_value": earnout,
        },
        "features": {},
        "flags": [],
        "facts_count": len(facts),
    }
    f = features["features"]
    if revenue_v:
        if cogs_v is not None:
            f["gross_margin_pct"] = (revenue_v - cogs_v) / revenue_v * 100.0
        if rd_v is not None:
            f["rd_intensity_pct"] = rd_v / revenue_v * 100.0
        if sga_v is not None:
            f["sga_intensity_pct"] = sga_v / revenue_v * 100.0
        if sbc_v is not None:
            f["sbc_intensity_pct"] = sbc_v / revenue_v * 100.0
    if cash_v is not None:
        burn = 0.0
        if op_cash_v is not None and op_cash_v < 0:
            burn += abs(op_cash_v)
        if capex_v is not None and capex_v < 0:
            burn += abs(capex_v)
        elif capex_v is not None:
            burn += abs(capex_v)
        if burn > 0:
            f["rough_cash_runway_periods"] = cash_v / burn
            f["cash_burn_plus_capex"] = burn

    # Period label: prefer col_period_end from the revenue cell (ratio anchor), then any other
    # selected cell, then filing report_date (always available after normalize).
    _selected_ordered = [revenue, rd, sga, sbc, cogs, op_cash, capex, cash, inventory, sbc, restructuring, earnout]
    f["period_end"] = next(
        (p for p in (_cell_period(c) for c in _selected_ordered) if p),
        meta.get("report_date"),
    )

    if f.get("rd_intensity_pct", 0) > t["high_rd_intensity_pct"]:
        features["flags"].append(
            {
                "flag": "R&D intensity extreme",
                "metric": "R&D / revenue",
                "value": f["rd_intensity_pct"],
                "threshold": t["high_rd_intensity_pct"],
                "severity": "high",
                "interpretation": "High growth investment burden relative to current revenue base.",
            }
        )
    if f.get("sga_intensity_pct", 0) > t["high_sga_intensity_pct"]:
        features["flags"].append(
            {
                "flag": "SG&A intensity high",
                "metric": "SG&A / revenue",
                "value": f["sga_intensity_pct"],
                "threshold": t["high_sga_intensity_pct"],
                "severity": "medium_high",
                "interpretation": "Potential negative operating leverage if revenue is not ramping.",
            }
        )
    if f.get("sbc_intensity_pct", 0) > t["high_sbc_intensity_pct"]:
        features["flags"].append(
            {
                "flag": "SBC economically material",
                "metric": "SBC / revenue",
                "value": f["sbc_intensity_pct"],
                "threshold": t["high_sbc_intensity_pct"],
                "severity": "high" if f["sbc_intensity_pct"] > 100 else "medium",
                "interpretation": "Non-cash expense but economically dilutive to owners.",
            }
        )
    if restructuring and safe_float(restructuring.get("normalized_value")) not in (None, 0):
        features["flags"].append(
            {
                "flag": "transition or anomaly spend present",
                "metric": "restructuring_or_impairment",
                "value": restructuring.get("normalized_value"),
                "severity": "medium",
                "interpretation": "Exclude from steady-state opex but monitor recurrence.",
            }
        )
    if earnout and safe_float(earnout.get("normalized_value")) not in (None, 0):
        features["flags"].append(
            {
                "flag": "non-operating fair-value volatility",
                "metric": "earnout_or_fair_value_change",
                "value": earnout.get("normalized_value"),
                "severity": "low_for_operations_high_for_net_income_noise",
                "interpretation": "Usually not core operating spend; route to dilution/contingent-liability analysis.",
            }
        )
    return features


def compute_ticker_spend_report(
    ticker: str,
    workspace: str | Path,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    t = spending_thresholds(load_config(config_path))
    root = Path(workspace) / ticker.upper() / "normalized"
    reports = []
    for nd in sorted(root.iterdir()) if root.exists() else []:
        if nd.is_dir() and (nd / "table_cells.jsonl").exists():
            reports.append(compute_spending_features(nd, thresholds=t))
    ratio_trends = _ratio_trend_steps(reports)
    output = {"ticker": ticker.upper(), "reports": reports, "ratio_trends": ratio_trends}
    artifact_dir = Path(workspace) / ticker.upper() / "artifacts"
    write_json(artifact_dir / "spending_anomaly_report.json", output)
    return output


def compare_metric_series(values: list[tuple[str, float]]) -> dict[str, Any]:
    values = [(p, v) for p, v in values if v is not None]
    if len(values) < 2:
        return {"status": "insufficient_data"}
    values = sorted(values)
    current_p, current_v = values[-1]
    prior_p, prior_v = values[-2]
    return {
        "current_period": current_p,
        "current_value": current_v,
        "prior_period": prior_p,
        "prior_value": prior_v,
        "change_pct": pct_change(current_v, prior_v),
    }


def compare_metric_series_from_cells(
    cells: list[dict[str, Any]],
    patterns: list[str],
    avoid: list[str] | None = None,
) -> dict[str, Any]:
    """Like compare_metric_series but uses col_period_end for ISO-date ordering.

    Selects cells matching patterns, groups by col_period_end, and returns the
    same structure as compare_metric_series. Only cells with col_period_end set
    (requires updated table_extractor) contribute to the series.
    """
    candidates = pick_metric(cells, patterns, avoid=avoid)
    if candidates is None:
        return {"status": "insufficient_data"}
    # Collect all matching cells with a period_end
    series_cells = []
    for c in cells:
        val = safe_float(c.get("normalized_value"))
        pe = c.get("col_period_end")
        if val is None or not pe:
            continue
        lab = _label(c)
        if avoid and _match_any(lab, avoid):
            continue
        if _match_any(lab, patterns):
            series_cells.append((pe, val))
    return compare_metric_series(series_cells)
