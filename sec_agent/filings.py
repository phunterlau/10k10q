from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

from .sec_client import SECClient
from .utils import ensure_dir, read_json, sha256_bytes, slugify, write_json

SEC_TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik10}.json"
SEC_ARCHIVE_BASE = "https://www.sec.gov/Archives/edgar/data"


@dataclass
class FilingRecord:
    form: str
    accession: str
    filing_date: str
    report_date: str | None
    primary_document: str
    primary_doc_description: str | None = None
    file_number: str | None = None
    film_number: str | None = None

    @property
    def accession_nodash(self) -> str:
        return self.accession.replace("-", "")

    def folder_name(self) -> str:
        return slugify(f"{self.filing_date}_{self.form}_{self.accession}")


def normalize_cik(cik: str | int) -> str:
    return str(int(cik)).zfill(10)


def cik_no_zeros(cik10: str) -> str:
    return str(int(cik10))


def ticker_to_cik(ticker: str, client: SECClient | None = None, cache_dir: str | Path | None = None) -> str:
    ticker = ticker.upper().strip()
    client = client or SECClient()
    cache_path = Path(cache_dir) / "company_tickers.json" if cache_dir else None
    if cache_path and cache_path.exists():
        data = read_json(cache_path)
    else:
        data = client.get_json(SEC_TICKER_MAP_URL)
        if cache_path:
            write_json(cache_path, data)
    for row in data.values():
        if row.get("ticker", "").upper() == ticker:
            return normalize_cik(row["cik_str"])
    raise ValueError(f"Ticker not found in SEC ticker map: {ticker}")


def get_submissions(cik10: str, client: SECClient | None = None) -> dict[str, Any]:
    client = client or SECClient()
    return client.get_json(SEC_SUBMISSIONS_URL.format(cik10=normalize_cik(cik10)))


SEC_SUBMISSIONS_FILES_URL = "https://data.sec.gov/submissions/{filename}"


def _idx(lst: list | None, i: int, default: Any = None) -> Any:
    """Safe list index: returns default if lst is None or i is out of range."""
    if not lst or i >= len(lst):
        return default
    return lst[i]


def _filings_from_block(
    block: dict[str, Any],
    forms: set[str],
    limit: int,
    seen: set[str],
    out: list[FilingRecord],
) -> None:
    """Append FilingRecord entries from a submissions recent/historical block into *out*.

    Mutates *seen* (set of accession numbers) to deduplicate across calls.
    Stops when len(out) >= limit.
    """
    form_list = block.get("form", [])
    for i, form in enumerate(form_list):
        if len(out) >= limit:
            return
        if form not in forms:
            continue
        accession = _idx(block.get("accessionNumber"), i)
        if not accession or accession in seen:
            continue
        seen.add(accession)
        out.append(
            FilingRecord(
                form=form,
                accession=accession,
                filing_date=_idx(block.get("filingDate"), i),
                report_date=_idx(block.get("reportDate"), i),
                primary_document=_idx(block.get("primaryDocument"), i, ""),
                primary_doc_description=_idx(block.get("primaryDocDescription"), i),
                file_number=_idx(block.get("fileNumber"), i),
                film_number=_idx(block.get("filmNumber"), i),
            )
        )


def extract_recent_filings(
    submissions: dict[str, Any],
    forms: set[str] | None = None,
    limit: int = 10,
) -> list[FilingRecord]:
    forms = forms or {"10-K", "10-Q", "10-K/A", "10-Q/A"}
    out: list[FilingRecord] = []
    seen: set[str] = set()
    recent = submissions.get("filings", {}).get("recent", {})
    _filings_from_block(recent, forms, limit, seen, out)
    return out


def extract_historical_filings(
    submissions: dict[str, Any],
    forms: set[str] | None = None,
    limit: int = 40,
    client: SECClient | None = None,
) -> list[FilingRecord]:
    """Fetch and merge recent + all historical filing pages for a company.

    EDGAR paginates old filings into submissions.files[].  Each entry has a
    {name} pointing to a JSON file with the same `recent`-shaped structure.
    Filings are deduplicated by accession number — a filing can appear in both
    the recent block and a historical page during the overlap window.
    """
    client = client or SECClient()
    forms = forms or {"10-K", "10-Q", "10-K/A", "10-Q/A"}
    out: list[FilingRecord] = []
    seen: set[str] = set()

    recent = submissions.get("filings", {}).get("recent", {})
    _filings_from_block(recent, forms, limit, seen, out)

    for file_entry in submissions.get("filings", {}).get("files", []):
        if len(out) >= limit:
            break
        filename = file_entry.get("name", "")
        if not filename:
            continue
        url = SEC_SUBMISSIONS_FILES_URL.format(filename=filename)
        try:
            page = client.get_json(url)
        except Exception:
            continue
        _filings_from_block(page, forms, limit, seen, out)

    return out


def archive_base_url(cik10: str, accession: str) -> str:
    return f"{SEC_ARCHIVE_BASE}/{cik_no_zeros(cik10)}/{accession.replace('-', '')}"


def filing_index_url(cik10: str, accession: str) -> str:
    return f"{archive_base_url(cik10, accession)}/{accession}-index.html"


def primary_doc_url(cik10: str, filing: FilingRecord) -> str:
    return f"{archive_base_url(cik10, filing.accession)}/{filing.primary_document}"


def complete_submission_url(cik10: str, accession: str) -> str:
    return f"{archive_base_url(cik10, accession)}/{accession}.txt"


def candidate_xbrl_filenames(primary_document: str, report_date: str | None = None) -> list[str]:
    """Generate common extracted XBRL instance names from SEC primary document conventions.

    Example: nvts-20260331.htm -> nvts-20260331_htm.xml
    """
    stem = re.sub(r"\.(html?|xhtml)$", "", primary_document, flags=re.I)
    candidates = [f"{stem}_htm.xml", f"{stem}.xml"]
    if report_date:
        ymd = report_date.replace("-", "")
        # Some filers use ticker-YYYYMMDD naming.
        prefix = stem.split("-")[0]
        candidates.append(f"{prefix}-{ymd}_htm.xml")
        candidates.append(f"{prefix}-{ymd}.xml")
    seen = []
    for c in candidates:
        if c not in seen:
            seen.append(c)
    return seen


def _manifest_complete(manifest: dict[str, Any], root: Path) -> bool:
    """Return True if every download recorded in the manifest still exists with matching SHA-256."""
    downloads = manifest.get("downloads") or []
    if not downloads:
        return False
    for dl in downloads:
        path = Path(dl.get("path", ""))
        if not path.exists():
            return False
        expected_sha = dl.get("sha256")
        if expected_sha and sha256_bytes(path.read_bytes()) != expected_sha:
            return False
    return True


def download_filing_package(
    ticker: str,
    cik10: str,
    filing: FilingRecord,
    workspace: str | Path,
    client: SECClient | None = None,
) -> Path:
    client = client or SECClient()
    root = Path(workspace) / ticker.upper() / "source" / "filings" / filing.folder_name()
    ensure_dir(root)
    manifest_path = root / "manifest.json"
    if manifest_path.exists():
        existing = read_json(manifest_path)
        if _manifest_complete(existing, root):
            return root  # Already downloaded with all files intact — skip re-download.
    manifest: dict[str, Any] = {
        "ticker": ticker.upper(),
        "cik": cik10,
        "filing": asdict(filing),
        "archive_base_url": archive_base_url(cik10, filing.accession),
        "downloads": [],
    }

    # Primary HTML/iXBRL filing.
    manifest["downloads"].append(client.download(primary_doc_url(cik10, filing), root / "primary.html"))

    # Index page and complete submission are useful fallbacks. Do not fail whole package if missing.
    for name, url in [
        ("sec-index.html", filing_index_url(cik10, filing.accession)),
        ("complete-submission.txt", complete_submission_url(cik10, filing.accession)),
    ]:
        try:
            manifest["downloads"].append(client.download(url, root / name))
        except Exception as exc:  # noqa: BLE001 - keep package usable even if fallback fails.
            manifest.setdefault("download_warnings", []).append({"url": url, "error": str(exc)})

    # Try common extracted XBRL instance names.
    for filename in candidate_xbrl_filenames(filing.primary_document, filing.report_date):
        try:
            url = f"{archive_base_url(cik10, filing.accession)}/{filename}"
            manifest["downloads"].append(client.download(url, root / "xbrl-instance.xml"))
            manifest["xbrl_instance_filename"] = filename
            break
        except Exception as exc:  # noqa: BLE001
            manifest.setdefault("xbrl_probe_warnings", []).append({"filename": filename, "error": str(exc)})

    write_json(root / "manifest.json", manifest)
    return root


def discover_and_fetch(
    ticker: str,
    workspace: str | Path,
    forms: set[str] | None = None,
    limit: int = 6,
    historical: bool = False,
    client: SECClient | None = None,
) -> dict[str, Any]:
    client = client or SECClient()
    root = Path(workspace) / ticker.upper() / "source"
    ensure_dir(root)
    cik10 = ticker_to_cik(ticker, client=client, cache_dir=root)
    submissions = get_submissions(cik10, client=client)
    write_json(root / "ticker.json", {"ticker": ticker.upper(), "cik": cik10})
    write_json(root / "submissions.json", submissions)
    if historical:
        filings = extract_historical_filings(submissions, forms=forms, limit=limit, client=client)
    else:
        filings = extract_recent_filings(submissions, forms=forms, limit=limit)
    packages = []
    for filing in filings:
        package_path = download_filing_package(ticker, cik10, filing, workspace, client=client)
        packages.append(str(package_path))
    return {"ticker": ticker.upper(), "cik": cik10, "packages": packages, "historical": historical}
