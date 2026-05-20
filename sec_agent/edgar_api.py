from __future__ import annotations

from pathlib import Path
from typing import Any

from .sec_client import SECClient
from .utils import ensure_dir, read_json, write_json, write_jsonl

COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik10}.json"
FRAMES_URL = "https://data.sec.gov/api/xbrl/frames/{taxonomy}/{tag}/{unit}/{period}.json"


def fetch_companyfacts(
    cik10: str,
    client: SECClient | None = None,
    cache_path: str | Path | None = None,
) -> dict[str, Any]:
    """Fetch EDGAR companyfacts JSON, optionally reading/writing a local cache."""
    client = client or SECClient()
    if cache_path and Path(cache_path).exists():
        return read_json(cache_path)
    url = COMPANYFACTS_URL.format(cik10=cik10)
    data = client.get_json(url)
    if cache_path:
        write_json(cache_path, data)
    return data


def companyfacts_to_timeseries(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten companyfacts JSON into a list of fact records.

    Output schema is compatible with facts.jsonl, plus added fields:
      concept_prefixed  "us-gaap:Revenues"
      taxonomy          "us-gaap" | "dei" | ...
      concept_name      "Revenues"
      label             human-readable label from taxonomy
      period_start      ISO date string or None (None for instants)
      period_end        ISO date string
      period_type       "duration" | "instant"
      fiscal_period     "Q1" | "Q2" | "Q3" | "Q4" | "FY"
      fiscal_year       int
      frame             "CY2025Q1" etc. (may be absent)
      source            "edgar_companyfacts"
    """
    facts: list[dict[str, Any]] = []
    entity_name = data.get("entityName", "")
    cik = data.get("cik")
    for taxonomy, concepts in (data.get("facts") or {}).items():
        for concept_name, concept_data in (concepts or {}).items():
            label = concept_data.get("label", "")
            for unit, unit_facts in (concept_data.get("units") or {}).items():
                for f in unit_facts or []:
                    accn = f.get("accn", "")
                    end = f.get("end", "")
                    start = f.get("start")  # absent for instants
                    val = f.get("val")
                    if not end:
                        continue
                    fact_id = f"cf_{taxonomy}_{concept_name}_{accn}_{unit}_{end}"
                    period: dict[str, Any] = (
                        {"startDate": start, "endDate": end} if start else {"instant": end}
                    )
                    facts.append(
                        {
                            "fact_id": fact_id,
                            "accession": accn,
                            "concept": f"{taxonomy}:{concept_name}",
                            "concept_prefixed": f"{taxonomy}:{concept_name}",
                            "taxonomy": taxonomy,
                            "concept_name": concept_name,
                            "label": label,
                            "unit": unit,
                            "unit_ref": None,
                            "decimals": None,
                            "raw_text": str(val) if val is not None else "",
                            "value": float(val) if val is not None else None,
                            "is_numeric": val is not None,
                            "period": period,
                            "period_start": start,
                            "period_end": end,
                            "period_type": "duration" if start else "instant",
                            "dimensions": [],
                            "form": f.get("form", ""),
                            "filing_date": f.get("filed", ""),
                            "fiscal_period": f.get("fp", ""),
                            "fiscal_year": f.get("fy"),
                            "frame": f.get("frame"),
                            "entity_name": entity_name,
                            "cik": cik,
                            "source": "edgar_companyfacts",
                        }
                    )
    return facts


def fetch_frames(
    taxonomy: str,
    tag: str,
    unit: str,
    period: str,
    client: SECClient | None = None,
) -> dict[str, Any]:
    """Fetch one XBRL concept across all filers for one period (peer benchmarking).

    period format examples:
      "CY2025Q1I"  — instant (balance sheet date)
      "CY2025Q1"   — 3-month duration ending Q1
      "CY2025"     — full-year duration

    Returns raw frames JSON: {taxonomy, tag, ccp, uom, label, description, pts, data}.
    data is a list of [cik, entityName, loc, accn, val].
    """
    client = client or SECClient()
    url = FRAMES_URL.format(taxonomy=taxonomy, tag=tag, unit=unit, period=period)
    return client.get_json(url)


def fetch_and_store_companyfacts(
    ticker: str,
    cik10: str,
    workspace: str | Path,
    client: SECClient | None = None,
) -> dict[str, Any]:
    """Fetch companyfacts, cache raw JSON, write companyfacts_timeseries.jsonl, return summary."""
    ticker_root = Path(workspace) / ticker.upper()
    source_dir = ensure_dir(ticker_root / "source")
    cache_path = source_dir / "companyfacts.json"
    data = fetch_companyfacts(cik10, client=client, cache_path=cache_path)
    facts = companyfacts_to_timeseries(data)
    ts_path = source_dir / "companyfacts_timeseries.jsonl"
    write_jsonl(ts_path, facts)
    return {
        "ticker": ticker.upper(),
        "cik": cik10,
        "entity_name": data.get("entityName"),
        "fact_count": len(facts),
        "timeseries_path": str(ts_path),
        "raw_cache_path": str(cache_path),
    }
