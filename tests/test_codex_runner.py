"""Tests for codex_runner — mocks all external API calls."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from sec_agent.codex_runner import (
    _API_MODE_PREAMBLE,
    _build_review_context,
    _extract_json,
    _is_openai_model,
    run_codex_review,
    run_openai_review,
)
from sec_agent.utils import write_json, write_jsonl


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _make_workspace(tmp_path: Path, ticker: str = "TEST") -> Path:
    root = tmp_path / ticker
    artifact_dir = root / "artifacts"
    artifact_dir.mkdir(parents=True)
    norm = root / "normalized" / "2025-03-31_10-Q_0001234"
    norm.mkdir(parents=True)
    write_json(norm / "filing_meta.json", {
        "form": "10-Q", "filing_date": "2025-05-01",
        "report_date": "2025-03-31", "accession": "0001234",
    })
    (norm / "sections.md").write_text("# MD&A\nRevenue grew 20%.")
    write_jsonl(norm / "table_cells.jsonl", [
        {"cell_id": "c1", "table_id": "t1", "row_path": ["Revenue"], "col_path": ["Q1"],
         "normalized_value": 1_000_000, "unit": "USD", "col_period_end": "2025-03-31"},
    ])
    return tmp_path


def _prompt_file(tmp_path: Path) -> Path:
    p = tmp_path / "prompt.md"
    p.write_text("You are a financial analyst. Review the filing.")
    return p


# ---------------------------------------------------------------------------
# _extract_json
# ---------------------------------------------------------------------------

def test_extract_json_clean():
    assert _extract_json('{"a": 1}') == {"a": 1}


def test_extract_json_fenced():
    assert _extract_json('```json\n{"a": 1}\n```') == {"a": 1}


def test_extract_json_rightmost_wins():
    """Model emits command blobs then the real answer — rightmost valid JSON wins."""
    junk = '{"cmd": "ls"}{"cmd": "find ."}'
    answer = '{"ticker": "NVTS", "summary": "ok"}'
    result = _extract_json(junk + "\n" + answer)
    assert result["ticker"] == "NVTS"


def test_extract_json_no_braces():
    assert _extract_json("No JSON here at all.") == {}


def test_extract_json_invalid_only():
    assert _extract_json("{broken json{{") == {}


# ---------------------------------------------------------------------------
# _API_MODE_PREAMBLE present in instructions
# ---------------------------------------------------------------------------

def test_api_mode_preamble_injected_openai(tmp_path: Path):
    _make_workspace(tmp_path)
    prompt = _prompt_file(tmp_path)

    mock_client = MagicMock()
    mock_client.responses.create.return_value = _fake_openai_response('{"ok": true}')
    mock_openai = MagicMock()
    mock_openai.OpenAI.return_value = mock_client

    import sec_agent.codex_runner as cr
    with patch.dict("sys.modules", {"openai": mock_openai}):
        cr.run_openai_review(
            ticker="TEST", workspace=tmp_path, prompt_path=str(prompt), model="gpt-5.5",
        )

    call_kwargs = mock_client.responses.create.call_args.kwargs
    assert call_kwargs["instructions"].startswith(_API_MODE_PREAMBLE)


# ---------------------------------------------------------------------------
# _is_openai_model
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("model,expected", [
    ("gpt-5.5",           True),
    ("gpt-4o",            True),
    ("o1-preview",        True),
    ("o3-mini",           True),
    ("claude-sonnet-4-6", False),
    ("claude-opus-4-7",   False),
])
def test_is_openai_model(model, expected):
    assert _is_openai_model(model) is expected


# ---------------------------------------------------------------------------
# _build_review_context
# ---------------------------------------------------------------------------

def test_build_review_context_empty(tmp_path: Path):
    root = tmp_path / "EMPTY"
    root.mkdir()
    ctx = _build_review_context(root, None)
    assert ctx == ""


def test_build_review_context_includes_sections(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    root = tmp_path / "TEST"
    ctx = _build_review_context(root, None)
    assert "MD&A" in ctx
    assert "Revenue grew" in ctx


def test_build_review_context_includes_spend(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    root = tmp_path / "TEST"
    spend = {
        "ticker": "TEST",
        "reports": [{
            "filing": {"form": "10-Q", "filing_date": "2025-05-01", "accession": "0001234"},
            "features": {"rd_intensity_pct": 150.0},
            "flags": [{"flag": "R&D extreme", "severity": "high", "interpretation": "Very high R&D."}],
        }],
    }
    write_json(root / "artifacts" / "spending_anomaly_report.json", spend)
    ctx = _build_review_context(root, None)
    assert "R&D extreme" in ctx
    assert "rd_intensity_pct" in ctx


def test_build_review_context_truncates_sections(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    root = tmp_path / "TEST"
    norm = root / "normalized" / "2025-03-31_10-Q_0001234"
    long_text = "A" * 20_000
    (norm / "sections.md").write_text(long_text)
    ctx = _build_review_context(root, None)
    assert "truncated" in ctx


# ---------------------------------------------------------------------------
# run_openai_review — mocked
# ---------------------------------------------------------------------------

def _fake_openai_response(text: str) -> SimpleNamespace:
    usage = SimpleNamespace(input_tokens=100, output_tokens=50)
    return SimpleNamespace(output_text=text, usage=usage)


def test_run_openai_review_parses_json(tmp_path: Path):
    _make_workspace(tmp_path)
    prompt = _prompt_file(tmp_path)

    review_json = json.dumps({"summary": "Revenue up 20%.", "risk": "low"})
    mock_client = MagicMock()
    mock_client.responses.create.return_value = _fake_openai_response(f"```json\n{review_json}\n```")
    mock_openai = MagicMock()
    mock_openai.OpenAI.return_value = mock_client

    import sec_agent.codex_runner as cr
    with patch.dict("sys.modules", {"openai": mock_openai}):
        result = cr.run_openai_review(
            ticker="TEST", workspace=tmp_path, prompt_path=str(prompt), model="gpt-5.5",
        )

    assert result["status"] == "ok"
    assert result["model"] == "gpt-5.5"
    assert result["review"]["summary"] == "Revenue up 20%."
    assert Path(result["output_path"]).name == "openai_review.json"
    assert result["usage"]["input_tokens"] == 100


def test_run_openai_review_bad_json_stored_as_raw(tmp_path: Path):
    _make_workspace(tmp_path)
    prompt = _prompt_file(tmp_path)

    mock_client = MagicMock()
    # No braces at all → should land in raw_text
    mock_client.responses.create.return_value = _fake_openai_response("Not valid JSON at all.")
    mock_openai = MagicMock()
    mock_openai.OpenAI.return_value = mock_client

    import sec_agent.codex_runner as cr
    with patch.dict("sys.modules", {"openai": mock_openai}):
        result = cr.run_openai_review(
            ticker="TEST", workspace=tmp_path, prompt_path=str(prompt), model="gpt-5.5",
        )

    assert result["status"] == "ok"
    assert "raw_text" in result["review"]


def test_run_openai_review_schema_validation_error(tmp_path: Path):
    _make_workspace(tmp_path)
    prompt = _prompt_file(tmp_path)
    schema_path = tmp_path / "schema.json"
    schema_path.write_text(json.dumps({
        "type": "object",
        "required": ["must_have_this"],
        "properties": {"must_have_this": {"type": "string"}},
    }))

    mock_client = MagicMock()
    mock_client.responses.create.return_value = _fake_openai_response('{"other_key": "value"}')
    mock_openai = MagicMock()
    mock_openai.OpenAI.return_value = mock_client

    import sec_agent.codex_runner as cr
    with patch.dict("sys.modules", {"openai": mock_openai}):
        result = cr.run_openai_review(
            ticker="TEST", workspace=tmp_path, prompt_path=str(prompt),
            schema_path=str(schema_path), model="gpt-5.5",
        )

    assert result["status"] == "ok"
    assert len(result["validation_errors"]) > 0


def test_run_openai_review_writes_artifact(tmp_path: Path):
    _make_workspace(tmp_path)
    prompt = _prompt_file(tmp_path)

    mock_client = MagicMock()
    mock_client.responses.create.return_value = _fake_openai_response('{"ok": true}')
    mock_openai = MagicMock()
    mock_openai.OpenAI.return_value = mock_client

    import sec_agent.codex_runner as cr
    with patch.dict("sys.modules", {"openai": mock_openai}):
        result = cr.run_openai_review(
            ticker="TEST", workspace=tmp_path, prompt_path=str(prompt), model="gpt-5.5",
        )

    artifact = Path(result["output_path"])
    assert artifact.exists()
    saved = json.loads(artifact.read_text())
    assert saved["model"] == "gpt-5.5"


# ---------------------------------------------------------------------------
# run_codex_review routing — dry_run, no external calls
# ---------------------------------------------------------------------------

def test_run_codex_review_dry_run_openai(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    prompt = _prompt_file(tmp_path)
    result = run_codex_review(
        ticker="TEST", workspace=tmp_path, prompt_path=str(prompt),
        model="gpt-5.5", dry_run=True,
    )
    assert result["status"] == "dry_run"
    assert result["provider"] == "openai_responses"
    assert result["model"] == "gpt-5.5"


def test_run_codex_review_dry_run_anthropic(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    prompt = _prompt_file(tmp_path)
    result = run_codex_review(
        ticker="TEST", workspace=tmp_path, prompt_path=str(prompt),
        model="claude-sonnet-4-6", dry_run=True, use_sdk=True,
    )
    assert result["status"] == "dry_run"
    assert result["provider"] == "anthropic_sdk"


def test_run_codex_review_routes_to_openai(tmp_path: Path):
    _make_workspace(tmp_path)
    prompt = _prompt_file(tmp_path)

    mock_client = MagicMock()
    mock_client.responses.create.return_value = _fake_openai_response('{"result": "ok"}')
    mock_openai = MagicMock()
    mock_openai.OpenAI.return_value = mock_client

    import sec_agent.codex_runner as cr
    with patch.dict("sys.modules", {"openai": mock_openai}):
        result = cr.run_codex_review(
            ticker="TEST", workspace=tmp_path, prompt_path=str(prompt),
            model="gpt-5.5", use_sdk=True,
        )

    assert result["status"] == "ok"
    assert result["model"] == "gpt-5.5"
    assert Path(result["output_path"]).name == "openai_review.json"
    mock_client.responses.create.assert_called_once()
