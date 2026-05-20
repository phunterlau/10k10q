from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from .utils import read_jsonl, safe_float, write_json


def _row_label(cell: dict[str, Any]) -> str:
    return " / ".join(cell.get("row_path") or []).lower()


def _col_label(cell: dict[str, Any]) -> str:
    return " / ".join(cell.get("col_path") or []).lower()


def _find_cell(cells: list[dict[str, Any]], table_id: str, row_patterns: list[str], col_pattern: str | None = None) -> dict[str, Any] | None:
    pats = [re.compile(p, re.I) for p in row_patterns]
    col_re = re.compile(col_pattern, re.I) if col_pattern else None
    for c in cells:
        if c.get("table_id") != table_id:
            continue
        row = _row_label(c)
        col = _col_label(c)
        if all(p.search(row) for p in pats) and (col_re is None or col_re.search(col)):
            if safe_float(c.get("normalized_value")) is not None:
                return c
    return None


def validate_statement_of_operations(table: dict[str, Any], cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    tid = table["table_id"]
    checks: list[dict[str, Any]] = []
    # Group by apparent year/period column. We use full col_path strings instead of trying to infer dates.
    col_groups = defaultdict(list)
    for c in cells:
        if c.get("table_id") == tid and safe_float(c.get("normalized_value")) is not None:
            col_groups[_col_label(c)].append(c)
    for col in sorted(col_groups):
        revenue = _find_cell(cells, tid, [r"net\s+revenues?|revenue"], col)
        cost = _find_cell(cells, tid, [r"cost\s+of\s+revenues?"], col)
        rd = _find_cell(cells, tid, [r"research\s+and\s+development|r&d"], col)
        sga = _find_cell(cells, tid, [r"selling.*general.*administrative|sg&a"], col)
        amort = _find_cell(cells, tid, [r"amortization"], col)
        restruct = _find_cell(cells, tid, [r"restructur"], col)
        total_opex = _find_cell(cells, tid, [r"total\s+operating\s+expenses"], col)
        op_loss = _find_cell(cells, tid, [r"loss\s+from\s+operations|income\s+from\s+operations"], col)
        if revenue and cost:
            gross = revenue["normalized_value"] - cost["normalized_value"]
            checks.append(
                {
                    "check": "gross_profit_derived",
                    "table_id": tid,
                    "column": col,
                    "computed": gross,
                    "status": "derived_ok",
                    "inputs": [revenue["cell_id"], cost["cell_id"]],
                }
            )
        opex_parts = [x for x in [rd, sga, amort, restruct] if x]
        if total_opex and len(opex_parts) >= 2:
            computed = sum(x["normalized_value"] for x in opex_parts)
            reported = total_opex["normalized_value"]
            checks.append(
                {
                    "check": "total_operating_expenses",
                    "table_id": tid,
                    "column": col,
                    "computed": computed,
                    "reported": reported,
                    "diff": computed - reported,
                    "status": "pass" if abs(computed - reported) < 1e-6 else "fail",
                    "inputs": [x["cell_id"] for x in opex_parts] + [total_opex["cell_id"]],
                }
            )
        if revenue and cost and total_opex and op_loss:
            computed = revenue["normalized_value"] - cost["normalized_value"] - total_opex["normalized_value"]
            reported = op_loss["normalized_value"]
            checks.append(
                {
                    "check": "loss_from_operations",
                    "table_id": tid,
                    "column": col,
                    "computed": computed,
                    "reported": reported,
                    "diff": computed - reported,
                    "status": "pass" if abs(computed - reported) < 1e-6 else "fail",
                    "inputs": [revenue["cell_id"], cost["cell_id"], total_opex["cell_id"], op_loss["cell_id"]],
                }
            )
    return checks


def validate_zero_rows(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
    checks = []
    for c in cells:
        raw = (c.get("raw_text") or "").strip()
        value = safe_float(c.get("normalized_value"))
        if raw in {"0", "$0", "0%", "0.0"} or value == 0:
            checks.append(
                {
                    "check": "zero_row_retained",
                    "table_id": c.get("table_id"),
                    "cell_id": c.get("cell_id"),
                    "row_path": c.get("row_path"),
                    "col_path": c.get("col_path"),
                    "status": "pass",
                }
            )
    return checks


def validate_normalized_dir(normalized_dir: str | Path) -> dict[str, Any]:
    normalized = Path(normalized_dir)
    tables = read_jsonl(normalized / "tables.jsonl")
    cells = read_jsonl(normalized / "table_cells.jsonl")
    checks: list[dict[str, Any]] = []
    for table in tables:
        caption = " ".join([table.get("caption") or "", table.get("table_type") or ""]).lower()
        if "statement" in caption or "operations" in caption:
            checks.extend(validate_statement_of_operations(table, cells))
    checks.extend(validate_zero_rows(cells))
    summary = {
        "normalized_dir": str(normalized),
        "checks": checks,
        "counts": {
            "total": len(checks),
            "pass": sum(1 for c in checks if c.get("status") == "pass"),
            "fail": sum(1 for c in checks if c.get("status") == "fail"),
            "derived_ok": sum(1 for c in checks if c.get("status") == "derived_ok"),
        },
    }
    write_json(normalized / "table_reconciliation.json", summary)
    return summary


def validate_ticker_workspace(ticker: str, workspace: str | Path) -> dict[str, Any]:
    root = Path(workspace) / ticker.upper() / "normalized"
    reports = []
    for nd in sorted(root.iterdir()) if root.exists() else []:
        if nd.is_dir() and (nd / "tables.jsonl").exists():
            reports.append(validate_normalized_dir(nd))
    out = {"ticker": ticker.upper(), "reports": reports}
    artifact_dir = Path(workspace) / ticker.upper() / "artifacts"
    write_json(artifact_dir / "validation_report.json", out)
    return out
