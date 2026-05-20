"""Tests for the pure data helpers in sec_agent.viz (no streamlit/plotly required)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from sec_agent.viz import (
    all_flags,
    find_concept_series,
    load_frames_artifacts,
    load_narrative_artifacts,
    load_ticker_cik,
    load_workspace_artifacts,
    parse_frames_data,
    period_duration_months,
    spend_trend_rows,
)

# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

_FACTS_TS = [
    {
        "concept": "us-gaap:Revenues",
        "unit": "USD",
        "dimensions": [],
        "periods": [
            {"period_end": "2025-03-31", "period_start": "2025-01-01", "value": 1000.0, "form": "10-Q"},
            {"period_end": "2025-06-30", "period_start": "2025-04-01", "value": 1200.0, "form": "10-Q"},
            {"period_end": "2025-12-31", "period_start": "2025-01-01", "value": 4500.0, "form": "10-K"},
        ],
        "trend": [
            {"from_period_end": "2025-03-31", "to_period_end": "2025-06-30",
             "from_value": 1000.0, "to_value": 1200.0, "change": 200.0, "change_pct": 20.0, "change_type": "QoQ"},
        ],
    },
    {
        "concept": "us-gaap:NetIncomeLoss",
        "unit": "USD",
        "dimensions": [],
        "periods": [],
        "trend": [],
    },
]

_SPEND = {
    "ticker": "TEST",
    "reports": [
        {
            "filing": {"form": "10-Q", "filing_date": "2025-05-01", "report_date": "2025-03-31", "accession": "001"},
            "features": {"rd_intensity_pct": 120.0, "sga_intensity_pct": 80.0, "sbc_intensity_pct": 40.0,
                         "gross_margin_pct": 35.0, "rough_cash_runway_periods": 6.0},
            "flags": [
                {"flag": "R&D intensity extreme", "metric": "R&D / revenue", "value": 120.0,
                 "threshold": 100.0, "severity": "high", "interpretation": "High growth burden."},
            ],
        },
        {
            "filing": {"form": "10-Q", "filing_date": "2025-08-01", "report_date": "2025-06-30", "accession": "002"},
            "features": {},
            "flags": [],
        },
    ],
}


# ---------------------------------------------------------------------------
# load_workspace_artifacts
# ---------------------------------------------------------------------------

def test_load_workspace_missing_dir(tmp_path: Path):
    data = load_workspace_artifacts(tmp_path, "FAKE")
    assert data["ticker"] == "FAKE"
    assert data["facts_ts"] == []
    assert data["spend"] == {}


def test_load_workspace_reads_files(tmp_path: Path):
    artifacts = tmp_path / "TEST" / "artifacts"
    artifacts.mkdir(parents=True)
    (artifacts / "cross_filing_facts.jsonl").write_text(
        "\n".join(json.dumps(r) for r in _FACTS_TS)
    )
    (artifacts / "spending_anomaly_report.json").write_text(json.dumps(_SPEND))

    data = load_workspace_artifacts(tmp_path, "TEST")
    assert data["ticker"] == "TEST"
    assert len(data["facts_ts"]) == 2
    assert data["spend"]["ticker"] == "TEST"


# ---------------------------------------------------------------------------
# find_concept_series
# ---------------------------------------------------------------------------

def test_find_concept_series_found():
    series = find_concept_series(_FACTS_TS, "Revenue")
    assert series is not None
    assert "Revenues" in series["concept"]


def test_find_concept_series_case_insensitive():
    series = find_concept_series(_FACTS_TS, "revenues")
    assert series is not None


def test_find_concept_series_not_found():
    assert find_concept_series(_FACTS_TS, "OperatingExpenses") is None


def test_find_concept_series_empty():
    assert find_concept_series([], "Revenue") is None


# ---------------------------------------------------------------------------
# period_duration_months
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ps, pe, expected", [
    ("2025-01-01", "2025-03-31", 3),
    ("2025-01-01", "2025-12-31", 12),
    ("2025-04-01", "2025-06-30", 3),
    ("2025-07-01", "2025-09-30", 3),
])
def test_period_duration_months(ps, pe, expected):
    assert period_duration_months({"period_start": ps, "period_end": pe}) == expected


def test_period_duration_months_missing_start():
    assert period_duration_months({"period_end": "2025-03-31"}) is None


def test_period_duration_months_missing_end():
    assert period_duration_months({"period_start": "2025-01-01"}) is None


# ---------------------------------------------------------------------------
# spend_trend_rows
# ---------------------------------------------------------------------------

def test_spend_trend_rows_basic():
    rows = spend_trend_rows(_SPEND)
    assert len(rows) == 2
    assert rows[0]["filing_date"] == "2025-05-01"
    assert rows[0]["rd_intensity_pct"] == 120.0
    assert rows[0]["flag_count"] == 1
    assert rows[1]["flag_count"] == 0
    assert "period_end" in rows[0]


def test_spend_trend_rows_sorted():
    rows = spend_trend_rows(_SPEND)
    dates = [r["filing_date"] for r in rows]
    assert dates == sorted(dates)


def test_spend_trend_rows_missing_filing_date():
    spend = {"reports": [{"filing": {}, "features": {"rd_intensity_pct": 10.0}, "flags": []}]}
    rows = spend_trend_rows(spend)
    assert rows == []


def test_spend_trend_rows_empty():
    assert spend_trend_rows({}) == []


# ---------------------------------------------------------------------------
# all_flags
# ---------------------------------------------------------------------------

def test_all_flags_collects_all():
    flags = all_flags(_SPEND)
    assert len(flags) == 1
    assert flags[0]["flag"] == "R&D intensity extreme"
    assert flags[0]["filing_date"] == "2025-05-01"


def test_all_flags_sorted_descending():
    spend = {
        "reports": [
            {"filing": {"filing_date": "2024-01-01", "form": "10-K"},
             "flags": [{"flag": "A", "metric": "x"}]},
            {"filing": {"filing_date": "2025-01-01", "form": "10-K"},
             "flags": [{"flag": "B", "metric": "y"}]},
        ]
    }
    flags = all_flags(spend)
    assert flags[0]["filing_date"] == "2025-01-01"
    assert flags[1]["filing_date"] == "2024-01-01"


def test_all_flags_empty():
    assert all_flags({}) == []


# ---------------------------------------------------------------------------
# load_frames_artifacts
# ---------------------------------------------------------------------------

_FRAMES_RAW = {
    "taxonomy": "us-gaap",
    "tag": "Revenues",
    "ccp": "CY2024",
    "uom": "USD",
    "label": "Revenues",
    "pts": 3,
    "data": [
        [1000, "Alpha Corp", "US-CA", "0001000-24-000001", 5_000_000],
        [2000, "Beta Inc",   "US-NY", "0002000-24-000001", 3_000_000],
        [3000, "Gamma LLC",  "US-TX", "0003000-24-000001", 1_000_000],
    ],
}


def test_load_frames_artifacts_empty(tmp_path: Path):
    result = load_frames_artifacts(tmp_path, "FAKE")
    assert result == []


def test_load_frames_artifacts_reads_files(tmp_path: Path):
    artifacts = tmp_path / "MYCO" / "artifacts"
    artifacts.mkdir(parents=True)
    (artifacts / "frames_Revenues_USD_CY2024.json").write_text(json.dumps(_FRAMES_RAW))
    (artifacts / "frames_ResearchAndDevelopmentExpense_USD_CY2024.json").write_text(
        json.dumps({**_FRAMES_RAW, "tag": "ResearchAndDevelopmentExpense"})
    )
    result = load_frames_artifacts(tmp_path, "MYCO")
    assert len(result) == 2
    tags = {r["tag"] for r in result}
    assert tags == {"Revenues", "ResearchAndDevelopmentExpense"}
    assert all(r["_filename"].startswith("frames_") for r in result)


def test_load_frames_artifacts_no_artifacts_dir(tmp_path: Path):
    assert load_frames_artifacts(tmp_path, "NODIR") == []


# ---------------------------------------------------------------------------
# load_ticker_cik
# ---------------------------------------------------------------------------

def test_load_ticker_cik_reads_json(tmp_path: Path):
    source = tmp_path / "MYCO" / "source"
    source.mkdir(parents=True)
    (source / "ticker.json").write_text(json.dumps({"ticker": "MYCO", "cik": "0001234567"}))
    assert load_ticker_cik(tmp_path, "MYCO") == 1234567


def test_load_ticker_cik_integer_cik(tmp_path: Path):
    source = tmp_path / "ABC" / "source"
    source.mkdir(parents=True)
    (source / "ticker.json").write_text(json.dumps({"cik": 999}))
    assert load_ticker_cik(tmp_path, "ABC") == 999


def test_load_ticker_cik_missing_file(tmp_path: Path):
    assert load_ticker_cik(tmp_path, "MISSING") is None


# ---------------------------------------------------------------------------
# parse_frames_data
# ---------------------------------------------------------------------------

def test_parse_frames_data_list_of_lists():
    rows = parse_frames_data(_FRAMES_RAW)
    assert len(rows) == 3
    assert rows[0]["entity_name"] == "Alpha Corp"
    assert rows[0]["val"] == 5_000_000
    assert rows[0]["cik"] == 1000


def test_parse_frames_data_list_of_dicts():
    raw = {"data": [
        {"cik": 1, "entity_name": "X Corp", "loc": "US-CA", "accn": "001", "val": 100},
    ]}
    rows = parse_frames_data(raw)
    assert len(rows) == 1
    assert rows[0]["entity_name"] == "X Corp"


def test_parse_frames_data_empty():
    assert parse_frames_data({}) == []
    assert parse_frames_data({"data": []}) == []


def test_parse_frames_data_sorts_correctly():
    rows = parse_frames_data(_FRAMES_RAW)
    sorted_rows = sorted(rows, key=lambda r: r["val"], reverse=True)
    assert sorted_rows[0]["entity_name"] == "Alpha Corp"
    assert sorted_rows[-1]["entity_name"] == "Gamma LLC"


# ---------------------------------------------------------------------------
# load_narrative_artifacts
# ---------------------------------------------------------------------------

def test_load_narrative_artifacts_empty(tmp_path: Path):
    result = load_narrative_artifacts(tmp_path, "FAKE")
    assert result == []


def test_load_narrative_artifacts_reads_filings(tmp_path: Path):
    norm = tmp_path / "MYCO" / "normalized" / "2025-03-31_10-Q_0001234"
    norm.mkdir(parents=True)
    (norm / "filing_meta.json").write_text(
        json.dumps({"filing_date": "2025-05-01", "form": "10-Q", "accession": "0001234", "report_date": "2025-03-31"})
    )
    (norm / "sections.md").write_text("# MD&A\nSome narrative text.")
    result = load_narrative_artifacts(tmp_path, "MYCO")
    assert len(result) == 1
    assert result[0]["form"] == "10-Q"
    assert "MD&A" in result[0]["sections_md"]


def test_load_narrative_artifacts_sorted_newest_first(tmp_path: Path):
    norm = tmp_path / "MYCO" / "normalized"
    for date, acc in [("2024-01-01_10-K_000A", "000A"), ("2025-01-01_10-K_000B", "000B")]:
        d = norm / date
        d.mkdir(parents=True)
        (d / "filing_meta.json").write_text(json.dumps({"filing_date": date[:10], "form": "10-K", "accession": acc}))
    result = load_narrative_artifacts(tmp_path, "MYCO")
    assert len(result) == 2
    assert result[0]["accession"] == "000B"  # 2025 first
