"""Filing review orchestration.

Primary path: headless Codex CLI (``codex exec …``).
Fallback path: direct Anthropic SDK call when Codex is not on PATH or
``--sdk`` is passed explicitly.  The fallback builds a structured context
from local workspace artifacts and submits it to the Claude API.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .utils import ensure_dir, read_json, read_jsonl, write_json


class CodexRunnerError(RuntimeError):
    pass


# Prepended to the system prompt when running via API (no filesystem access).
# Overrides the "use local files" instructions in review_runbook.md.
_API_MODE_PREAMBLE = """\
## API mode — pre-assembled context
This review runs as a direct API call, not an agentic file-browsing session.
All relevant filing content has been assembled and is provided in the user message.
Do NOT attempt to read files, list directories, or execute shell commands.
Work only from the content provided in the user message.

---

"""


def _extract_json(raw_text: str) -> dict[str, Any]:
    """Extract the rightmost valid JSON object from a response string.

    Strategy:
    1. Try ```json ... ``` fenced blocks (rightmost first).
    2. Try each '{' from right to left against the last '}' in the text.
    3. Return {} if nothing parses.

    Scanning from the right handles models that emit reasoning/command
    attempts before the final JSON output.
    """
    last_close = raw_text.rfind("}")
    if last_close == -1:
        return {}

    # 1. Fenced blocks
    for m in reversed(list(re.finditer(r"```(?:json)?\s*(\{)", raw_text, re.DOTALL))):
        start = m.start(1)
        try:
            return json.loads(raw_text[start:last_close + 1])
        except json.JSONDecodeError:
            continue

    # 2. Scan each '{' from right to left
    for start in (i for i in range(len(raw_text) - 1, -1, -1) if raw_text[i] == "{"):
        try:
            return json.loads(raw_text[start:last_close + 1])
        except json.JSONDecodeError:
            continue

    return {}


# ---------------------------------------------------------------------------
# Codex CLI path (unchanged from original)
# ---------------------------------------------------------------------------

def build_codex_command(
    workspace_dir: str | Path,
    prompt: str,
    output_path: str | Path,
    schema_path: str | Path | None = None,
    executable: str = "codex",
    sandbox: str = "workspace-write",
    ask_for_approval: str = "never",
    json_stream: bool = True,
) -> list[str]:
    cmd = [
        executable, "exec",
        "--cd", str(workspace_dir),
        "--sandbox", sandbox,
        "--ask-for-approval", ask_for_approval,
        "-o", str(output_path),
    ]
    if json_stream:
        cmd.append("--json")
    if schema_path:
        cmd.extend(["--output-schema", str(schema_path)])
    cmd.append(prompt)
    return cmd


# ---------------------------------------------------------------------------
# Anthropic SDK path
# ---------------------------------------------------------------------------

_MAX_SECTION_CHARS = 12_000
_MAX_CELLS_PER_TABLE = 40


def _build_review_context(ticker_root: Path, filing_dir: Path | None) -> str:
    """Assemble a structured context string from workspace artifacts.

    Reads from the most-recent normalized filing (or *filing_dir* if given),
    plus cross-filing artifacts.  Keeps token count manageable by truncating.
    """
    parts: list[str] = []

    # Cross-filing spend report
    spend_path = ticker_root / "artifacts" / "spending_anomaly_report.json"
    if spend_path.exists():
        spend = read_json(spend_path)
        reports = spend.get("reports", [])
        if reports:
            latest = next((r for r in reversed(reports) if r.get("features")), reports[-1])
            filing_meta = latest.get("filing", {})
            features = latest.get("features", {})
            flags = latest.get("flags", [])
            parts.append("## Spending Analysis (latest filing)")
            parts.append(f"Filing: {filing_meta.get('form')} {filing_meta.get('filing_date')} "
                         f"accession={filing_meta.get('accession')}")
            parts.append(f"Features: {json.dumps(features, indent=2)}")
            if flags:
                parts.append("Flags raised:")
                for f in flags:
                    parts.append(f"  - [{f.get('severity')}] {f.get('flag')}: {f.get('interpretation')}")

    # Cross-filing summary
    cf_summary_path = ticker_root / "artifacts" / "cross_filing_summary.json"
    if cf_summary_path.exists():
        summary = read_json(cf_summary_path)
        parts.append("\n## Cross-Filing Summary")
        parts.append(json.dumps(summary, indent=2))

    # Most-recent normalized filing narrative
    nd = filing_dir
    if nd is None:
        norm_root = ticker_root / "normalized"
        if norm_root.exists():
            dirs = sorted(d for d in norm_root.iterdir() if d.is_dir())
            nd = dirs[-1] if dirs else None

    if nd and nd.exists():
        parts.append(f"\n## Normalized filing: {nd.name}")

        # Filing metadata
        meta_path = nd / "filing_meta.json"
        if meta_path.exists():
            parts.append("### Filing metadata")
            parts.append(json.dumps(read_json(meta_path), indent=2))

        # Narrative sections (truncated)
        sec_md = nd / "sections.md"
        if sec_md.exists():
            text = sec_md.read_text(encoding="utf-8", errors="replace")
            if len(text) > _MAX_SECTION_CHARS:
                text = text[:_MAX_SECTION_CHARS] + "\n… [truncated]"
            parts.append("\n### Sections (MD&A, Risk Factors, etc.)")
            parts.append(text)

        # Key table cells: income statement, balance sheet (first 40 per table)
        cells_path = nd / "table_cells.jsonl"
        if cells_path.exists():
            cells = read_jsonl(cells_path)
            # Group by table, keep financially relevant tables
            by_table: dict[str, list[dict]] = {}
            for c in cells:
                if c.get("normalized_value") is None:
                    continue
                tid = c.get("table_id", "")
                by_table.setdefault(tid, []).append(c)
            parts.append("\n### Key table cells (numeric, up to 40 per table)")
            for tid, tbl_cells in list(by_table.items())[:12]:
                parts.append(f"\n#### {tid}")
                for c in tbl_cells[:_MAX_CELLS_PER_TABLE]:
                    row = " / ".join(c.get("row_path") or [])
                    col = " / ".join(c.get("col_path") or [])
                    pe = c.get("col_period_end") or ""
                    parts.append(f"  [{c.get('cell_id')}] {row} | {col} | "
                                 f"val={c.get('normalized_value')} pe={pe}")

    return "\n".join(parts)


def run_anthropic_review(
    ticker: str,
    workspace: str | Path,
    prompt_path: str | Path,
    schema_path: str | Path | None = None,
    model: str = "claude-sonnet-4-6",
    max_tokens: int = 4096,
    filing_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Run a filing review using the Anthropic SDK directly.

    Reads local workspace artifacts, builds a context, and submits to Claude.
    The response is validated against *schema_path* (if given) and written to
    ``artifacts/claude_review.json``.
    """
    try:
        import anthropic  # type: ignore[import]
    except ImportError as exc:
        raise CodexRunnerError(
            "anthropic SDK is not installed. Run: pip install 'sec-agent[review]'"
        ) from exc

    import jsonschema  # noqa: F401 — already a dep

    ticker_root = Path(workspace) / ticker.upper()
    artifact_dir = ensure_dir(ticker_root / "artifacts")
    system_prompt = Path(prompt_path).read_text(encoding="utf-8")
    schema = json.loads(Path(schema_path).read_text(encoding="utf-8")) if schema_path else None

    nd = Path(filing_dir) if filing_dir else None
    context = _build_review_context(ticker_root, nd)

    user_message = (
        f"Ticker: {ticker.upper()}\n\n"
        f"{context}\n\n"
        "Produce a JSON review conforming to the output schema."
        + (f"\n\nSchema:\n```json\n{json.dumps(schema, indent=2)}\n```" if schema else "")
    )

    client = anthropic.Anthropic()
    response = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=_API_MODE_PREAMBLE + system_prompt,
        messages=[{"role": "user", "content": user_message}],
    )
    raw_text = response.content[0].text if response.content else ""

    review = _extract_json(raw_text)
    if not review and raw_text:
        review = {"raw_text": raw_text}

    # Schema validation (warn, don't fail)
    validation_errors: list[str] = []
    if schema and review and "raw_text" not in review:
        try:
            import jsonschema
            jsonschema.validate(review, schema)
        except jsonschema.ValidationError as e:
            validation_errors.append(str(e.message))

    output_path = artifact_dir / "claude_review.json"
    result: dict[str, Any] = {
        "status": "ok",
        "ticker": ticker.upper(),
        "model": model,
        "output_path": str(output_path),
        "validation_errors": validation_errors,
        "review": review,
        "usage": {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
        },
    }
    write_json(output_path, result)
    return result


def run_openai_review(
    ticker: str,
    workspace: str | Path,
    prompt_path: str | Path,
    schema_path: str | Path | None = None,
    model: str = "gpt-5.5",
    filing_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Run a filing review using the OpenAI Responses API (GPT-5.5+).

    Uses ``client.responses.create`` with ``instructions`` + ``input``.
    Response text is extracted from ``response.output_text``.
    Writes result to ``artifacts/openai_review.json``.
    """
    try:
        from openai import OpenAI  # type: ignore[import]
    except ImportError as exc:
        raise CodexRunnerError(
            "openai SDK is not installed. Run: pip install 'sec-agent[openai]'"
        ) from exc

    ticker_root = Path(workspace) / ticker.upper()
    artifact_dir = ensure_dir(ticker_root / "artifacts")
    instructions = Path(prompt_path).read_text(encoding="utf-8")
    schema = json.loads(Path(schema_path).read_text(encoding="utf-8")) if schema_path else None

    nd = Path(filing_dir) if filing_dir else None
    context = _build_review_context(ticker_root, nd)

    user_input = (
        f"Ticker: {ticker.upper()}\n\n"
        f"{context}\n\n"
        "Produce a JSON review conforming to the output schema."
        + (f"\n\nSchema:\n```json\n{json.dumps(schema, indent=2)}\n```" if schema else "")
    )

    client = OpenAI()
    response = client.responses.create(
        model=model,
        instructions=_API_MODE_PREAMBLE + instructions,
        input=user_input,
    )
    raw_text = response.output_text or ""

    review = _extract_json(raw_text)
    if not review and raw_text:
        review = {"raw_text": raw_text}

    # Schema validation (warn, don't fail)
    validation_errors: list[str] = []
    if schema and review and "raw_text" not in review:
        try:
            import jsonschema
            jsonschema.validate(review, schema)
        except jsonschema.ValidationError as e:
            validation_errors.append(str(e.message))

    output_path = artifact_dir / "openai_review.json"
    usage = getattr(response, "usage", None)
    result: dict[str, Any] = {
        "status": "ok",
        "ticker": ticker.upper(),
        "model": model,
        "output_path": str(output_path),
        "validation_errors": validation_errors,
        "review": review,
        "usage": {
            "input_tokens": getattr(usage, "input_tokens", None),
            "output_tokens": getattr(usage, "output_tokens", None),
        },
    }
    write_json(output_path, result)
    return result


# ---------------------------------------------------------------------------
# Unified entry point
# ---------------------------------------------------------------------------

def _is_openai_model(model: str) -> bool:
    return model.startswith("gpt-") or model.startswith("o1") or model.startswith("o3")


def run_codex_review(
    ticker: str,
    workspace: str | Path,
    prompt_path: str | Path,
    schema_path: str | Path | None = None,
    executable: str = "codex",
    dry_run: bool = False,
    use_sdk: bool = False,
    model: str = "claude-sonnet-4-6",
) -> dict[str, Any]:
    """Run a filing review via Codex CLI, Anthropic SDK, or OpenAI Responses API.

    Routing:
    - model starts with ``gpt-`` / ``o1`` / ``o3`` → OpenAI Responses API
    - use_sdk or codex not on PATH → Anthropic SDK
    - otherwise → Codex CLI
    """
    ticker_root = Path(workspace) / ticker.upper()
    artifact_dir = ensure_dir(ticker_root / "artifacts")
    prompt = Path(prompt_path).read_text(encoding="utf-8")
    output_path = artifact_dir / "codex_review.json"

    codex_available = shutil.which(executable) is not None
    use_openai = _is_openai_model(model)

    if dry_run:
        if not use_openai and not use_sdk and codex_available:
            cmd = build_codex_command(
                workspace_dir=ticker_root,
                prompt=prompt,
                output_path=output_path,
                schema_path=schema_path,
                executable=executable,
            )
            cmd_obj = {"ticker": ticker.upper(), "command": cmd, "output_path": str(output_path)}
            write_json(artifact_dir / "codex_command.json", cmd_obj)
            return {"status": "dry_run", **cmd_obj}
        provider = "openai_responses" if use_openai else "anthropic_sdk"
        return {"status": "dry_run", "ticker": ticker.upper(), "provider": provider, "model": model}

    if not use_openai and not use_sdk and codex_available:
        # --- Codex CLI path ---
        cmd = build_codex_command(
            workspace_dir=ticker_root,
            prompt=prompt,
            output_path=output_path,
            schema_path=schema_path,
            executable=executable,
        )
        cmd_obj = {"ticker": ticker.upper(), "command": cmd, "output_path": str(output_path)}
        write_json(artifact_dir / "codex_command.json", cmd_obj)
        proc = subprocess.run(cmd, cwd=str(ticker_root), capture_output=True, text=True, check=False)
        (artifact_dir / "codex_stdout.jsonl").write_text(proc.stdout, encoding="utf-8")
        (artifact_dir / "codex_stderr.log").write_text(proc.stderr, encoding="utf-8")
        if proc.returncode != 0:
            raise CodexRunnerError(
                f"codex exec failed with exit code {proc.returncode}; "
                f"see artifacts/codex_stderr.log"
            )
        result: dict[str, Any] = {"status": "ok", **cmd_obj}
        if output_path.exists():
            try:
                result["review"] = json.loads(output_path.read_text(encoding="utf-8"))
            except Exception:
                result["review_path"] = str(output_path)
        return result

    if use_openai:
        return run_openai_review(
            ticker=ticker,
            workspace=workspace,
            prompt_path=prompt_path,
            schema_path=schema_path,
            model=model,
        )

    # --- Anthropic SDK path ---
    return run_anthropic_review(
        ticker=ticker,
        workspace=workspace,
        prompt_path=prompt_path,
        schema_path=schema_path,
        model=model,
    )
