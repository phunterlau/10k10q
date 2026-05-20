from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from sec_agent.filings import (
    _manifest_complete,
    extract_historical_filings,
    extract_recent_filings,
)
from sec_agent.utils import sha256_bytes


def _make_manifest(paths: list[Path]) -> dict:
    downloads = []
    for p in paths:
        data = p.read_bytes()
        downloads.append({"path": str(p), "sha256": sha256_bytes(data)})
    return {"downloads": downloads}


def test_manifest_complete_all_present(tmp_path: Path):
    f = tmp_path / "primary.html"
    f.write_bytes(b"<html>content</html>")
    manifest = _make_manifest([f])
    assert _manifest_complete(manifest, tmp_path) is True


def test_manifest_complete_missing_file(tmp_path: Path):
    manifest = {"downloads": [{"path": str(tmp_path / "primary.html"), "sha256": "abc123"}]}
    assert _manifest_complete(manifest, tmp_path) is False


def test_manifest_complete_wrong_sha(tmp_path: Path):
    f = tmp_path / "primary.html"
    f.write_bytes(b"<html>content</html>")
    manifest = {"downloads": [{"path": str(f), "sha256": "wrong_sha"}]}
    assert _manifest_complete(manifest, tmp_path) is False


def test_manifest_complete_empty_downloads():
    assert _manifest_complete({"downloads": []}, Path(".")) is False


def test_manifest_complete_no_sha_skips_check(tmp_path: Path):
    f = tmp_path / "primary.html"
    f.write_bytes(b"<html/>")
    # No sha256 key — existence check only
    manifest = {"downloads": [{"path": str(f)}]}
    assert _manifest_complete(manifest, tmp_path) is True


# ---------------------------------------------------------------------------
# extract_recent_filings / extract_historical_filings
# ---------------------------------------------------------------------------

_RECENT_BLOCK = {
    "form": ["10-Q", "10-Q"],
    "accessionNumber": ["0001-25-001", "0001-25-002"],
    "filingDate": ["2025-05-01", "2024-11-01"],
    "reportDate": ["2025-03-31", "2024-09-30"],
    "primaryDocument": ["filing1.htm", "filing2.htm"],
    "primaryDocDescription": [None, None],
    "fileNumber": [None, None],
    "filmNumber": [None, None],
}

_SUBMISSIONS = {
    "filings": {
        "recent": _RECENT_BLOCK,
        "files": [{"name": "CIK0001-submissions-001.json"}],
    }
}

_HISTORICAL_BLOCK = {
    "form": ["10-Q", "10-K"],
    "accessionNumber": ["0001-24-003", "0001-24-004"],
    "filingDate": ["2024-08-01", "2024-03-01"],
    "reportDate": ["2024-06-30", "2023-12-31"],
    "primaryDocument": ["filing3.htm", "filing4.htm"],
    "primaryDocDescription": [None, None],
    "fileNumber": [None, None],
    "filmNumber": [None, None],
}


def test_extract_recent_filings_basic():
    filings = extract_recent_filings(_SUBMISSIONS, forms={"10-Q", "10-K"}, limit=10)
    assert len(filings) == 2
    assert filings[0].accession == "0001-25-001"


def test_extract_recent_filings_limit():
    filings = extract_recent_filings(_SUBMISSIONS, forms={"10-Q", "10-K"}, limit=1)
    assert len(filings) == 1


def test_extract_historical_filings_paginates():
    client = MagicMock()
    client.get_json.return_value = _HISTORICAL_BLOCK
    filings = extract_historical_filings(_SUBMISSIONS, forms={"10-Q", "10-K"}, limit=10, client=client)
    # 2 from recent + 2 from historical page
    assert len(filings) == 4
    client.get_json.assert_called_once()


def test_extract_historical_filings_deduplicates():
    # Overlap: accession from recent also appears in historical page
    overlap_block = {
        **_HISTORICAL_BLOCK,
        "accessionNumber": ["0001-25-001", "0001-24-003"],  # first is duplicate
    }
    client = MagicMock()
    client.get_json.return_value = overlap_block
    filings = extract_historical_filings(_SUBMISSIONS, forms={"10-Q", "10-K"}, limit=10, client=client)
    accessions = [f.accession for f in filings]
    # "0001-25-001" should appear only once
    assert accessions.count("0001-25-001") == 1


def test_extract_historical_filings_respects_limit():
    client = MagicMock()
    client.get_json.return_value = _HISTORICAL_BLOCK
    filings = extract_historical_filings(_SUBMISSIONS, forms={"10-Q", "10-K"}, limit=3, client=client)
    assert len(filings) == 3
