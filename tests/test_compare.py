import pytest
from pathlib import Path

from sec_agent.compare import (
    build_cell_timeseries,
    build_concept_timeseries,
    compute_cross_filing_diff,
    load_all_filing_cells,
    load_all_filing_facts,
)
from sec_agent.table_extractor import extract_tables
from sec_agent.utils import write_json, write_jsonl


# ---------------------------------------------------------------------------
# build_concept_timeseries
# ---------------------------------------------------------------------------

FACTS_TWO_PERIODS = [
    {
        "fact_id": "f1",
        "concept": "us-gaap:Revenues",
        "unit": "USD",
        "value": 8598000.0,
        "period_end": "2025-03-31",
        "period_start": "2025-01-01",
        "period_type": "duration",
        "dimensions": [],
        "accession": "a1",
        "form": "10-Q",
        "filing_date": "2025-05-01",
        "source": "edgar_companyfacts",
    },
    {
        "fact_id": "f2",
        "concept": "us-gaap:Revenues",
        "unit": "USD",
        "value": 9200000.0,
        "period_end": "2026-03-31",
        "period_start": "2026-01-01",
        "period_type": "duration",
        "dimensions": [],
        "accession": "a2",
        "form": "10-Q",
        "filing_date": "2026-05-01",
        "source": "edgar_companyfacts",
    },
]


def test_build_concept_timeseries_basic():
    ts = build_concept_timeseries(FACTS_TWO_PERIODS)
    assert len(ts) == 1
    entry = ts[0]
    assert entry["concept"] == "us-gaap:Revenues"
    assert entry["unit"] == "USD"
    assert len(entry["periods"]) == 2
    assert len(entry["trend"]) == 1


def test_build_concept_timeseries_trend_values():
    ts = build_concept_timeseries(FACTS_TWO_PERIODS)
    trend = ts[0]["trend"][0]
    assert trend["from_period_end"] == "2025-03-31"
    assert trend["to_period_end"] == "2026-03-31"
    assert trend["from_value"] == 8598000.0
    assert trend["to_value"] == 9200000.0
    assert abs(trend["change"] - 602000.0) < 0.01
    assert trend["change_pct"] is not None
    assert abs(trend["change_pct"] - (602000.0 / 8598000.0 * 100)) < 0.01
    # Both periods are Q1 (Jan–Mar, 3 months), 12 months apart → YoY
    assert trend["change_type"] == "YoY"


def test_build_concept_timeseries_dedup_keeps_latest():
    # Same period_end appears in two filings (restatement): later filing_date wins
    facts = [
        {**FACTS_TWO_PERIODS[0], "fact_id": "fa", "value": 8000000.0, "filing_date": "2025-05-01"},
        {**FACTS_TWO_PERIODS[0], "fact_id": "fb", "value": 8598000.0, "filing_date": "2025-08-01"},  # later
    ]
    ts = build_concept_timeseries(facts)
    assert len(ts[0]["periods"]) == 1
    assert ts[0]["periods"][0]["value"] == 8598000.0


def test_build_concept_timeseries_skips_none_value():
    facts = [{**FACTS_TWO_PERIODS[0], "value": None}]
    ts = build_concept_timeseries(facts)
    assert ts == []


def test_build_concept_timeseries_multi_concept():
    facts = FACTS_TWO_PERIODS + [
        {
            "fact_id": "g1",
            "concept": "us-gaap:Assets",
            "unit": "USD",
            "value": 50000000.0,
            "period_end": "2025-03-31",
            "period_start": None,
            "period_type": "instant",
            "dimensions": [],
            "accession": "a1",
            "form": "10-Q",
            "filing_date": "2025-05-01",
            "source": "edgar_companyfacts",
        }
    ]
    ts = build_concept_timeseries(facts)
    concepts = {e["concept"] for e in ts}
    assert "us-gaap:Revenues" in concepts
    assert "us-gaap:Assets" in concepts


def test_build_concept_timeseries_xbrl_period_fallback():
    # Facts with period dict (iXBRL style) instead of period_end/period_start
    facts = [
        {
            "fact_id": "h1",
            "concept": "us-gaap:Revenues",
            "unit": "USD",
            "value": 5000000.0,
            "period": {"startDate": "2024-01-01", "endDate": "2024-03-31"},
            "dimensions": [],
            "accession": "a0",
            "filing_date": "2024-05-01",
            "source": "xbrl_instance_xml",
        }
    ]
    ts = build_concept_timeseries(facts)
    assert ts[0]["periods"][0]["period_end"] == "2024-03-31"


# ---------------------------------------------------------------------------
# build_cell_timeseries
# ---------------------------------------------------------------------------

CELLS_TWO_PERIODS = [
    {
        "cell_id": "c1",
        "table_id": "T1",
        "row_path": ["Net revenues"],
        "col_path": ["Three Months Ended", "March 31, 2025"],
        "col_period_start": "2025-01-01",
        "col_period_end": "2025-03-31",
        "col_period_type": "duration",
        "col_duration_months": 3,
        "normalized_value": 8598000.0,
        "unit": "USD",
        "accession": "a1",
        "form": "10-Q",
    },
    {
        "cell_id": "c2",
        "table_id": "T1",
        "row_path": ["Net revenues"],
        "col_path": ["Three Months Ended", "March 31, 2026"],
        "col_period_start": "2026-01-01",
        "col_period_end": "2026-03-31",
        "col_period_type": "duration",
        "col_duration_months": 3,
        "normalized_value": 9200000.0,
        "unit": "USD",
        "accession": "a2",
        "form": "10-Q",
    },
]


def test_build_cell_timeseries_basic():
    ts = build_cell_timeseries(CELLS_TWO_PERIODS)
    assert len(ts) == 1
    entry = ts[0]
    assert entry["row_label"] == "Net revenues"
    assert len(entry["periods"]) == 2
    assert len(entry["trend"]) == 1


def test_build_cell_timeseries_trend():
    ts = build_cell_timeseries(CELLS_TWO_PERIODS)
    trend = ts[0]["trend"][0]
    assert trend["from_period_end"] == "2025-03-31"
    assert trend["to_period_end"] == "2026-03-31"
    assert abs(trend["change"] - 602000.0) < 0.01
    # Both periods are Q1 (3 months), 12 months apart → YoY
    assert trend["change_type"] == "YoY"


def test_build_cell_timeseries_skips_no_period_end():
    cells = [{"cell_id": "x", "row_path": ["Revenue"], "normalized_value": 100.0, "unit": "USD"}]
    ts = build_cell_timeseries(cells)
    assert ts == []


def test_build_cell_timeseries_skips_no_value():
    cells = [{**CELLS_TWO_PERIODS[0], "normalized_value": None, "display_value": None}]
    ts = build_cell_timeseries(cells)
    assert ts == []


def test_build_cell_timeseries_dedup_by_period():
    # Same row + same period_end from two filings: keep first seen
    dup = {**CELLS_TWO_PERIODS[0], "cell_id": "c1b", "normalized_value": 1000.0}
    ts = build_cell_timeseries([CELLS_TWO_PERIODS[0], dup])
    assert len(ts[0]["periods"]) == 1
    assert ts[0]["periods"][0]["value"] == 8598000.0


# ---------------------------------------------------------------------------
# load_all_filing_facts / cells
# ---------------------------------------------------------------------------

def test_load_all_filing_facts(tmp_path: Path):
    nd1 = tmp_path / "normalized" / "2025-05-01_10-Q_a1"
    nd1.mkdir(parents=True)
    write_jsonl(nd1 / "facts.jsonl", [FACTS_TWO_PERIODS[0]])
    nd2 = tmp_path / "normalized" / "2026-05-01_10-Q_a2"
    nd2.mkdir(parents=True)
    write_jsonl(nd2 / "facts.jsonl", [FACTS_TWO_PERIODS[1]])
    facts = load_all_filing_facts(tmp_path)
    assert len(facts) == 2


def test_load_all_filing_cells(tmp_path: Path):
    nd = tmp_path / "normalized" / "filing1"
    nd.mkdir(parents=True)
    write_jsonl(nd / "table_cells.jsonl", CELLS_TWO_PERIODS)
    cells = load_all_filing_cells(tmp_path)
    assert len(cells) == 2


def test_load_missing_dirs(tmp_path: Path):
    assert load_all_filing_facts(tmp_path) == []
    assert load_all_filing_cells(tmp_path) == []


# ---------------------------------------------------------------------------
# compute_cross_filing_diff — integration
# ---------------------------------------------------------------------------

def test_compute_cross_filing_diff_from_cells(tmp_path: Path):
    """End-to-end: writes cross_filing_cells.jsonl and summary with period-normalised cells."""
    nd = tmp_path / "ACME" / "normalized" / "filing1"
    nd.mkdir(parents=True)
    write_jsonl(nd / "table_cells.jsonl", CELLS_TWO_PERIODS)
    write_jsonl(nd / "facts.jsonl", [])

    result = compute_cross_filing_diff("ACME", tmp_path)

    artifact_dir = tmp_path / "ACME" / "artifacts"
    assert (artifact_dir / "cross_filing_cells.jsonl").exists()
    assert (artifact_dir / "cross_filing_facts.jsonl").exists()
    assert (artifact_dir / "cross_filing_summary.json").exists()
    assert result["cell_series_count"] == 1
    assert result["fact_source"] == "ixbrl_extraction"


def test_compute_cross_filing_diff_prefers_companyfacts(tmp_path: Path):
    """When companyfacts_timeseries.jsonl is present it should be used as fact source."""
    source_dir = tmp_path / "ACME" / "source"
    source_dir.mkdir(parents=True)
    (tmp_path / "ACME" / "normalized").mkdir(parents=True)
    write_jsonl(source_dir / "companyfacts_timeseries.jsonl", FACTS_TWO_PERIODS)

    result = compute_cross_filing_diff("ACME", tmp_path)

    assert result["fact_source"] == "edgar_companyfacts"
    assert result["has_companyfacts"] is True
    assert result["fact_series_count"] == 1  # one concept (Revenues)


# ---------------------------------------------------------------------------
# change_type classification tests
# ---------------------------------------------------------------------------

CELLS_CONSECUTIVE_QUARTERS = [
    {
        "cell_id": "q1",
        "table_id": "T1",
        "row_path": ["Net revenues"],
        "col_path": ["Three Months Ended", "March 31, 2026"],
        "col_period_start": "2026-01-01",
        "col_period_end": "2026-03-31",
        "col_period_type": "duration",
        "col_duration_months": 3,
        "normalized_value": 9200000.0,
        "unit": "USD",
        "accession": "a2",
        "form": "10-Q",
    },
    {
        "cell_id": "q2",
        "table_id": "T1",
        "row_path": ["Net revenues"],
        "col_path": ["Three Months Ended", "June 30, 2026"],
        "col_period_start": "2026-04-01",
        "col_period_end": "2026-06-30",
        "col_period_type": "duration",
        "col_duration_months": 3,
        "normalized_value": 9800000.0,
        "unit": "USD",
        "accession": "a3",
        "form": "10-Q",
    },
]


def test_change_type_qoq():
    ts = build_cell_timeseries(CELLS_CONSECUTIVE_QUARTERS)
    assert ts[0]["trend"][0]["change_type"] == "QoQ"


def test_change_type_cross_period():
    # Mix a 3-month period with a 12-month period → cross_period
    annual_cell = {
        "cell_id": "ann",
        "table_id": "T1",
        "row_path": ["Net revenues"],
        "col_path": ["Year Ended", "December 31, 2025"],
        "col_period_start": "2025-01-01",
        "col_period_end": "2025-12-31",
        "col_period_type": "duration",
        "col_duration_months": 12,
        "normalized_value": 35000000.0,
        "unit": "USD",
        "accession": "a4",
        "form": "10-K",
    }
    cells = [CELLS_CONSECUTIVE_QUARTERS[0], annual_cell]  # Q1 2026 vs FY2025
    ts = build_cell_timeseries(cells)
    assert ts[0]["trend"][0]["change_type"] == "cross_period"


# ---------------------------------------------------------------------------
# Integration: HTML → extract_tables → build_cell_timeseries
# Locks the field-name contract between table_extractor and compare.
# ---------------------------------------------------------------------------

_SAMPLE_HTML = """
<html><body>
<p>In millions</p>
<table>
  <tr>
    <th></th>
    <th colspan="1">Three Months Ended March 31, 2025</th>
    <th colspan="1">Three Months Ended March 31, 2026</th>
  </tr>
  <tr>
    <td>Net revenues</td>
    <td>8,598</td>
    <td>9,200</td>
  </tr>
  <tr>
    <td>Cost of revenues</td>
    <td>4,200</td>
    <td>4,500</td>
  </tr>
</table>
</body></html>
"""


def test_html_to_extract_tables_to_cell_timeseries():
    """End-to-end: HTML with date column headers → extract_tables → build_cell_timeseries."""
    _tables, cells, _md = extract_tables(_SAMPLE_HTML, accession="acc1", form="10-Q")
    assert cells, "extract_tables must produce cells from a valid HTML table"

    # Only look at numeric cells in the "Net revenues" row (col 0 is the text label, skipped)
    revenue_cells = [
        c for c in cells
        if "Net revenues" in " ".join(c.get("row_path", []))
        and c.get("normalized_value") is not None
    ]
    assert revenue_cells, "Should find numeric Net revenues cells"
    assert len(revenue_cells) == 2  # one per period column

    # Period fields must be propagated from column headers to every numeric cell
    for cell in revenue_cells:
        assert cell["col_period_end"] is not None, "col_period_end must be set"
        assert cell["col_period_type"] == "duration"
        assert cell["col_duration_months"] == 3

    period_ends = {c["col_period_end"] for c in revenue_cells}
    assert "2025-03-31" in period_ends
    assert "2026-03-31" in period_ends

    ts = build_cell_timeseries(cells)
    rev_series = [s for s in ts if "Net revenues" in s["row_label"]]
    assert rev_series, "build_cell_timeseries must produce a series for Net revenues"
    series = rev_series[0]
    assert len(series["periods"]) == 2
    assert series["trend"][0]["change_type"] == "YoY"  # 2025-Q1 → 2026-Q1
