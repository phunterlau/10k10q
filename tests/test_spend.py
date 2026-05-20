from pathlib import Path

import pytest

from sec_agent.spend import _ratio_trend_steps, compute_spending_features
from sec_agent.utils import write_json, write_jsonl


def _make_nd(tmp_path: Path, meta: dict, cells: list) -> Path:
    nd = tmp_path / "normalized"
    nd.mkdir(exist_ok=True)
    write_json(nd / "filing_meta.json", meta)
    write_jsonl(nd / "table_cells.jsonl", cells)
    write_jsonl(nd / "facts.jsonl", [])
    return nd


_BASE_CELLS = [
    {"cell_id": "rev",  "table_id": "t", "row_path": ["Net revenues"],                        "col_path": ["2026"], "normalized_value": 8_598_000,  "unit": "USD"},
    {"cell_id": "cogs", "table_id": "t", "row_path": ["Cost of revenues"],                    "col_path": ["2026"], "normalized_value": 5_361_000,  "unit": "USD"},
    {"cell_id": "rd",   "table_id": "t", "row_path": ["Research and development"],            "col_path": ["2026"], "normalized_value": 14_567_000, "unit": "USD"},
    {"cell_id": "sga",  "table_id": "t", "row_path": ["Selling, general and administrative"], "col_path": ["2026"], "normalized_value": 11_252_000, "unit": "USD"},
    {"cell_id": "sbc",  "table_id": "t", "row_path": ["Stock-based compensation"],            "col_path": ["2026"], "normalized_value": 10_338_000, "unit": "USD"},
]


def test_spending_flags(tmp_path: Path):
    nd = _make_nd(tmp_path, {"form": "10-Q"}, _BASE_CELLS)
    result = compute_spending_features(nd)
    assert result["features"]["rd_intensity_pct"] > 100
    assert any(f["flag"] == "R&D intensity extreme" for f in result["flags"])
    assert any(f["flag"] == "SBC economically material" for f in result["flags"])


# ---------------------------------------------------------------------------
# period_end labeling (Gap 2)
# ---------------------------------------------------------------------------

def test_period_end_from_col_period_end(tmp_path: Path):
    """col_period_end on the revenue cell wins over report_date."""
    cells = [
        {**_BASE_CELLS[0], "col_period_end": "2025-03-31"},  # revenue cell has it
        *_BASE_CELLS[1:],
    ]
    nd = _make_nd(tmp_path, {"form": "10-Q", "report_date": "2024-12-31"}, cells)
    result = compute_spending_features(nd)
    assert result["features"]["period_end"] == "2025-03-31"


def test_period_end_falls_back_to_report_date(tmp_path: Path):
    """No col_period_end on any cell → fall back to report_date from meta."""
    nd = _make_nd(tmp_path, {"form": "10-Q", "report_date": "2025-03-31"}, _BASE_CELLS)
    result = compute_spending_features(nd)
    assert result["features"]["period_end"] == "2025-03-31"


def test_period_end_none_when_no_source(tmp_path: Path):
    """Neither col_period_end nor report_date → period_end is None, no crash."""
    nd = _make_nd(tmp_path, {"form": "10-Q"}, _BASE_CELLS)
    result = compute_spending_features(nd)
    assert result["features"]["period_end"] is None


def test_period_end_non_revenue_cell_fallback(tmp_path: Path):
    """Revenue cell absent but R&D cell has col_period_end → that wins over report_date."""
    cells = [
        # no revenue cell
        {**_BASE_CELLS[2], "col_period_end": "2025-06-30"},  # rd cell
    ]
    nd = _make_nd(tmp_path, {"form": "10-Q", "report_date": "2024-12-31"}, cells)
    result = compute_spending_features(nd)
    assert result["features"]["period_end"] == "2025-06-30"


# ---------------------------------------------------------------------------
# _ratio_trend_steps (Gap 3)
# ---------------------------------------------------------------------------

def _report(period_end: str, form: str, filing_date: str, **ratios) -> dict:
    return {
        "filing": {"form": form, "filing_date": filing_date, "report_date": period_end},
        "features": {"period_end": period_end, **ratios},
        "flags": [],
    }


def test_ratio_trends_three_qoq(tmp_path: Path):
    """Three consecutive 10-Q quarters → two QoQ steps with correct change_pct."""
    reports = [
        _report("2024-03-31", "10-Q", "2024-05-01", rd_intensity_pct=120.0, gross_margin_pct=40.0),
        _report("2024-06-30", "10-Q", "2024-08-01", rd_intensity_pct=130.0, gross_margin_pct=38.0),
        _report("2024-09-30", "10-Q", "2024-11-01", rd_intensity_pct=110.0, gross_margin_pct=42.0),
    ]
    result = _ratio_trend_steps(reports)
    rd_steps = result["rd_intensity_pct"]
    assert len(rd_steps) == 2
    assert all(s["change_type"] == "QoQ" for s in rd_steps)
    assert rd_steps[0]["from_period_end"] == "2024-03-31"
    assert rd_steps[0]["to_period_end"] == "2024-06-30"
    assert rd_steps[0]["change_pct"] == pytest.approx(8.333, rel=1e-2)


def test_ratio_trends_yoy(tmp_path: Path):
    """Two 10-Q observations 12 months apart → one YoY step."""
    reports = [
        _report("2024-03-31", "10-Q", "2024-05-01", rd_intensity_pct=120.0),
        _report("2025-03-31", "10-Q", "2025-05-01", rd_intensity_pct=100.0),
    ]
    result = _ratio_trend_steps(reports)
    steps = result["rd_intensity_pct"]
    assert len(steps) == 1
    assert steps[0]["change_type"] == "YoY"
    assert steps[0]["change"] == pytest.approx(-20.0)


def test_ratio_trends_cross_period_10q_to_10k(tmp_path: Path):
    """10-Q followed by 10-K → cross_period (different durations)."""
    reports = [
        _report("2024-09-30", "10-Q", "2024-11-01", gross_margin_pct=40.0),
        _report("2024-12-31", "10-K", "2025-02-15", gross_margin_pct=38.0),
    ]
    result = _ratio_trend_steps(reports)
    steps = result["gross_margin_pct"]
    assert len(steps) == 1
    assert steps[0]["change_type"] == "cross_period"


def test_ratio_trends_none_skipped(tmp_path: Path):
    """If a ratio is None in one period, that ratio's step is skipped; others emit."""
    reports = [
        _report("2024-03-31", "10-Q", "2024-05-01", rd_intensity_pct=None, gross_margin_pct=40.0),
        _report("2024-06-30", "10-Q", "2024-08-01", rd_intensity_pct=130.0, gross_margin_pct=38.0),
    ]
    result = _ratio_trend_steps(reports)
    assert result["rd_intensity_pct"] == []
    assert len(result["gross_margin_pct"]) == 1


def test_ratio_trends_empty(tmp_path: Path):
    """Empty reports list returns empty lists for all keys, no crash."""
    result = _ratio_trend_steps([])
    assert all(result[k] == [] for k in result)


def test_ratio_trends_dedup_latest_filing_wins(tmp_path: Path):
    """Two reports for the same period_end → latest filing_date wins."""
    reports = [
        _report("2024-03-31", "10-Q", "2024-05-01", rd_intensity_pct=120.0),
        _report("2024-03-31", "10-Q/A", "2024-06-15", rd_intensity_pct=115.0),  # amendment, newer
        _report("2024-06-30", "10-Q",   "2024-08-01", rd_intensity_pct=110.0),
    ]
    result = _ratio_trend_steps(reports)
    steps = result["rd_intensity_pct"]
    assert len(steps) == 1
    assert steps[0]["from_value"] == 115.0  # amendment won, not the original 120.0
