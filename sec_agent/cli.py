from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .codex_runner import run_codex_review
from .compare import compute_cross_filing_diff
from .edgar_api import fetch_and_store_companyfacts, fetch_frames
from .filings import discover_and_fetch, ticker_to_cik
from .normalizer import normalize_ticker_workspace
from .sec_client import SECClient
from .spend import compute_ticker_spend_report
from .utils import ensure_dir, write_json
from .validation import validate_ticker_workspace


def _forms(value: str) -> set[str]:
    return {v.strip().upper() for v in value.split(",") if v.strip()}


def cmd_fetch(args: argparse.Namespace) -> None:
    client = SECClient(user_agent=args.user_agent, rate_per_second=args.rate)
    result = discover_and_fetch(
        ticker=args.ticker,
        workspace=args.workspace,
        forms=_forms(args.forms),
        limit=args.limit,
        historical=args.historical,
        client=client,
    )
    print(result)


def cmd_normalize(args: argparse.Namespace) -> None:
    outputs = normalize_ticker_workspace(args.ticker, args.workspace)
    print({"ticker": args.ticker.upper(), "normalized": outputs})


def cmd_validate(args: argparse.Namespace) -> None:
    report = validate_ticker_workspace(args.ticker, args.workspace)
    print(report)


def cmd_spend(args: argparse.Namespace) -> None:
    report = compute_ticker_spend_report(args.ticker, args.workspace)
    print(report)


def cmd_companyfacts(args: argparse.Namespace) -> None:
    client = SECClient(user_agent=args.user_agent, rate_per_second=args.rate)
    from pathlib import Path
    root = Path(args.workspace) / args.ticker.upper() / "source"
    ticker_json = root / "ticker.json"
    if ticker_json.exists():
        from .utils import read_json
        cik10 = read_json(ticker_json)["cik"]
    else:
        cik10 = ticker_to_cik(args.ticker, client=client, cache_dir=root)
    result = fetch_and_store_companyfacts(args.ticker, cik10, args.workspace, client=client)
    print(result)


def cmd_frames(args: argparse.Namespace) -> None:
    client = SECClient(user_agent=args.user_agent, rate_per_second=args.rate)
    result = fetch_frames(
        taxonomy=args.taxonomy,
        tag=args.tag,
        unit=args.unit,
        period=args.period,
        client=client,
    )
    artifact_dir = ensure_dir(Path(args.workspace) / args.ticker.upper() / "artifacts")
    safe_period = args.period.replace("/", "_")
    artifact_path = artifact_dir / f"frames_{args.tag}_{args.unit}_{safe_period}.json"
    write_json(artifact_path, result)
    print({"saved": str(artifact_path), "data_points": len(result.get("data", []))})


def cmd_compare(args: argparse.Namespace) -> None:
    result = compute_cross_filing_diff(args.ticker, args.workspace)
    print(result)


def cmd_viz(args: argparse.Namespace) -> None:
    for pkg in ("streamlit", "plotly"):
        try:
            __import__(pkg)
        except ImportError:
            print(f"ERROR: {pkg} is not installed. Run: pip install 'sec-agent[viz]'", file=sys.stderr)
            return
    import os
    import subprocess
    env = os.environ.copy()
    env["SEC_VIZ_WORKSPACE"] = str(args.workspace)
    env["SEC_VIZ_TICKER"] = args.ticker.upper()
    viz_path = Path(__file__).parent / "viz.py"
    result = subprocess.run([sys.executable, "-m", "streamlit", "run", str(viz_path)], env=env)
    sys.exit(result.returncode)


def cmd_codex_review(args: argparse.Namespace) -> None:
    result = run_codex_review(
        ticker=args.ticker,
        workspace=args.workspace,
        prompt_path=args.prompt,
        schema_path=args.schema,
        executable=args.executable,
        dry_run=args.dry_run,
        use_sdk=args.sdk,
        model=args.model,
    )
    print(result)


def cmd_pipeline(args: argparse.Namespace) -> None:
    client = SECClient(user_agent=args.user_agent, rate_per_second=args.rate)
    fetch_result = discover_and_fetch(
        ticker=args.ticker,
        workspace=args.workspace,
        forms=_forms(args.forms),
        limit=args.limit,
        historical=args.historical,
        client=client,
    )
    normalize_result = normalize_ticker_workspace(args.ticker, args.workspace)
    validate_result = validate_ticker_workspace(args.ticker, args.workspace)
    spend_result = compute_ticker_spend_report(args.ticker, args.workspace)
    compare_result = None
    if args.companyfacts:
        from pathlib import Path
        from .utils import read_json
        root = Path(args.workspace) / args.ticker.upper() / "source"
        cik10 = read_json(root / "ticker.json")["cik"]
        fetch_and_store_companyfacts(args.ticker, cik10, args.workspace, client=client)
        compare_result = compute_cross_filing_diff(args.ticker, args.workspace)
    result = {
        "fetch": fetch_result,
        "normalize": normalize_result,
        "validate": validate_result,
        "spend": spend_result,
        "compare": compare_result,
    }
    print(result)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sec-agent", description="SEC 10-K/10-Q Codex report pipeline")
    parser.add_argument("--workspace", default="workspace", help="Workspace root")
    parser.add_argument("--user-agent", default=None, help="SEC User-Agent string")
    parser.add_argument("--rate", type=float, default=8.0, help="Max SEC requests per second")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fetch", help="Fetch recent SEC filings")
    p.add_argument("ticker")
    p.add_argument("--forms", default="10-Q,10-K,10-Q/A,10-K/A")
    p.add_argument("--limit", type=int, default=6)
    p.add_argument("--historical", action="store_true",
                   help="Also paginate submissions.files[] to fetch older filings")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("normalize", help="Normalize downloaded filings")
    p.add_argument("ticker")
    p.set_defaults(func=cmd_normalize)

    p = sub.add_parser("validate", help="Validate table outputs")
    p.add_argument("ticker")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("spend", help="Generate spending anomaly report")
    p.add_argument("ticker")
    p.set_defaults(func=cmd_spend)

    p = sub.add_parser("codex-review", help="Run filing review via Codex CLI or Anthropic SDK")
    p.add_argument("ticker")
    p.add_argument("--prompt", default="examples/prompts/review_runbook.md")
    p.add_argument("--schema", default="schemas/filing_review.schema.json")
    p.add_argument("--executable", default="codex")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--sdk", action="store_true",
                   help="Use Anthropic SDK directly instead of Codex CLI (auto if codex not on PATH)")
    p.add_argument("--model", default="claude-sonnet-4-6",
                   help="Model for SDK path: claude-* uses Anthropic, gpt-* uses OpenAI Responses API (default: claude-sonnet-4-6)")
    p.set_defaults(func=cmd_codex_review)

    p = sub.add_parser("companyfacts", help="Fetch EDGAR companyfacts time-series for a ticker")
    p.add_argument("ticker")
    p.set_defaults(func=cmd_companyfacts)

    p = sub.add_parser("frames", help="Fetch EDGAR frames (one concept × all filers × one period)")
    p.add_argument("ticker")  # used to write artifact to workspace/{TICKER}/artifacts/
    p.add_argument("--taxonomy", default="us-gaap")
    p.add_argument("--tag", required=True, help="XBRL concept name, e.g. Revenues")
    p.add_argument("--unit", default="USD")
    p.add_argument("--period", required=True, help="e.g. CY2025Q1I, CY2025Q1, CY2025")
    p.set_defaults(func=cmd_frames)

    p = sub.add_parser("compare", help="Pre-compute cross-filing diffs for a ticker")
    p.add_argument("ticker")
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("viz", help="Launch interactive Streamlit dashboard for a ticker")
    p.add_argument("ticker")
    p.set_defaults(func=cmd_viz)

    p = sub.add_parser("pipeline", help="Run fetch + normalize + validate + spend [+ companyfacts + compare]")
    p.add_argument("ticker")
    p.add_argument("--forms", default="10-Q,10-K,10-Q/A,10-K/A")
    p.add_argument("--limit", type=int, default=6)
    p.add_argument("--historical", action="store_true",
                   help="Also paginate submissions.files[] to fetch older filings")
    p.add_argument("--companyfacts", action="store_true",
                   help="Also fetch EDGAR companyfacts and run cross-filing compare")
    p.set_defaults(func=cmd_pipeline)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
