import pytest
from sec_agent.edgar_api import companyfacts_to_timeseries, fetch_and_store_companyfacts


# ---------------------------------------------------------------------------
# Minimal companyfacts JSON fixture
# ---------------------------------------------------------------------------

SAMPLE_CF = {
    "cik": 12345,
    "entityName": "Test Corp",
    "facts": {
        "us-gaap": {
            "Revenues": {
                "label": "Revenues",
                "description": "Amount of revenue",
                "units": {
                    "USD": [
                        {
                            "accn": "0001234567-25-000001",
                            "end": "2025-03-31",
                            "start": "2025-01-01",
                            "val": 8598000,
                            "form": "10-Q",
                            "filed": "2025-05-01",
                            "fp": "Q1",
                            "fy": 2025,
                            "frame": "CY2025Q1",
                        },
                        {
                            "accn": "0001234567-26-000001",
                            "end": "2026-03-31",
                            "start": "2026-01-01",
                            "val": 9200000,
                            "form": "10-Q",
                            "filed": "2026-05-01",
                            "fp": "Q1",
                            "fy": 2026,
                            "frame": "CY2026Q1",
                        },
                    ]
                },
            },
            "Assets": {
                "label": "Assets",
                "description": "Total assets",
                "units": {
                    "USD": [
                        {
                            "accn": "0001234567-25-000001",
                            "end": "2025-03-31",
                            "val": 50000000,
                            "form": "10-Q",
                            "filed": "2025-05-01",
                            "fp": "Q1",
                            "fy": 2025,
                        }
                    ]
                },
            },
        },
        "dei": {
            "EntityCommonStockSharesOutstanding": {
                "label": "Shares Outstanding",
                "description": "",
                "units": {
                    "shares": [
                        {
                            "accn": "0001234567-25-000001",
                            "end": "2025-05-01",
                            "val": 100000000,
                            "form": "10-Q",
                            "filed": "2025-05-01",
                            "fp": "Q1",
                            "fy": 2025,
                        }
                    ]
                },
            }
        },
    },
}


def test_companyfacts_to_timeseries_count():
    facts = companyfacts_to_timeseries(SAMPLE_CF)
    assert len(facts) == 4  # 2 Revenues + 1 Assets + 1 Shares


def test_companyfacts_concept_prefixed():
    facts = companyfacts_to_timeseries(SAMPLE_CF)
    revenues = [f for f in facts if f["concept"] == "us-gaap:Revenues"]
    assert len(revenues) == 2
    assert all(f["concept_prefixed"] == "us-gaap:Revenues" for f in revenues)


def test_companyfacts_period_fields():
    facts = companyfacts_to_timeseries(SAMPLE_CF)
    revenues = sorted([f for f in facts if f["concept"] == "us-gaap:Revenues"], key=lambda x: x["period_end"])
    assert revenues[0]["period_start"] == "2025-01-01"
    assert revenues[0]["period_end"] == "2025-03-31"
    assert revenues[0]["period_type"] == "duration"
    assert revenues[0]["value"] == 8598000.0


def test_companyfacts_instant_fact():
    facts = companyfacts_to_timeseries(SAMPLE_CF)
    assets = [f for f in facts if f["concept"] == "us-gaap:Assets"][0]
    assert assets["period_start"] is None
    assert assets["period_type"] == "instant"
    assert assets["value"] == 50000000.0


def test_companyfacts_dei_taxonomy():
    facts = companyfacts_to_timeseries(SAMPLE_CF)
    shares = [f for f in facts if f["taxonomy"] == "dei"][0]
    assert shares["concept"] == "dei:EntityCommonStockSharesOutstanding"
    assert shares["unit"] == "shares"


def test_companyfacts_source_field():
    facts = companyfacts_to_timeseries(SAMPLE_CF)
    assert all(f["source"] == "edgar_companyfacts" for f in facts)


def test_companyfacts_fact_id_unique():
    facts = companyfacts_to_timeseries(SAMPLE_CF)
    ids = [f["fact_id"] for f in facts]
    assert len(ids) == len(set(ids))


def test_companyfacts_entity_name():
    facts = companyfacts_to_timeseries(SAMPLE_CF)
    assert all(f["entity_name"] == "Test Corp" for f in facts)


def test_companyfacts_skips_missing_end():
    cf = {
        "cik": 1,
        "entityName": "X",
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "label": "Rev",
                    "units": {
                        "USD": [
                            {"accn": "a", "val": 100},  # no end — should be skipped
                            {"accn": "b", "end": "2025-03-31", "val": 200},
                        ]
                    },
                }
            }
        },
    }
    facts = companyfacts_to_timeseries(cf)
    assert len(facts) == 1
    assert facts[0]["value"] == 200.0


def test_fetch_and_store_companyfacts(tmp_path, monkeypatch):
    """fetch_and_store_companyfacts writes JSONL and returns correct summary."""
    from sec_agent import edgar_api

    monkeypatch.setattr(edgar_api, "fetch_companyfacts", lambda cik10, client=None, cache_path=None: SAMPLE_CF)
    result = fetch_and_store_companyfacts("TEST", "0000012345", tmp_path)

    assert result["fact_count"] == 4
    assert result["entity_name"] == "Test Corp"
    ts_path = tmp_path / "TEST" / "source" / "companyfacts_timeseries.jsonl"
    assert ts_path.exists()
    lines = ts_path.read_text().strip().splitlines()
    assert len(lines) == 4
