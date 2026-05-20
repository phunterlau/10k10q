from sec_agent.table_extractor import (
    _is_header_token,
    extract_tables,
    parse_number,
    reconstruct_table_grid,
)
from bs4 import BeautifulSoup


def test_parse_number_scale_and_parentheses():
    n = parse_number("$(33,785)", scale_hint=1000, unit_hint_text="$ in thousands")
    assert n.display_value == -33785
    assert n.normalized_value == -33785000
    assert n.unit == "USD"


# ---------------------------------------------------------------------------
# _is_header_token
# ---------------------------------------------------------------------------

def test_is_header_token_years():
    assert _is_header_token("2025") is True
    assert _is_header_token("2024") is True
    assert _is_header_token("1999") is True
    assert _is_header_token("2100") is True    # 21xx also matched
    assert _is_header_token("2200") is False   # outside 19xx/20xx/21xx range


def test_is_header_token_symbols():
    assert _is_header_token("$") is True
    assert _is_header_token("%") is True
    assert _is_header_token("—") is True


def test_is_header_token_data_values():
    assert _is_header_token("45,916") is False
    assert _is_header_token("8598") is False
    assert _is_header_token("Net revenues") is False


# ---------------------------------------------------------------------------
# Two-row column header: year in <td> must produce col_period_end
# ---------------------------------------------------------------------------

_INCOME_STMT_TWO_ROW = """
<p>in thousands</p>
<table>
  <tr><th></th><th colspan="2">Year Ended December 31,</th></tr>
  <tr><td></td><td>2025</td><td>2024</td></tr>
  <tr><td>Net revenues</td><td>45,916</td><td>83,302</td></tr>
  <tr><td>Cost of revenues</td><td>31,668</td><td>54,963</td></tr>
</table>
"""

def test_two_row_header_col_period_end():
    """Year row using <td> must still produce col_period_end on data cells."""
    _, cells, _ = extract_tables(_INCOME_STMT_TWO_ROW, accession="t1")
    rev = [c for c in cells if c["row_path"] == ["Net revenues"]]
    assert rev, "Expected Net revenues cells"
    period_ends = {c["col_period_end"] for c in rev if c["display_value"] is not None}
    assert "2025-12-31" in period_ends, f"Got {period_ends}"
    assert "2024-12-31" in period_ends, f"Got {period_ends}"


def test_two_row_header_duration_months():
    """Annual periods from 'Year Ended' header should have duration_months=12."""
    _, cells, _ = extract_tables(_INCOME_STMT_TWO_ROW, accession="t2")
    rev = [c for c in cells if c["row_path"] == ["Net revenues"] and c["col_period_end"] == "2025-12-31"]
    assert rev
    assert rev[0]["col_duration_months"] == 12


def test_two_row_header_values_intact():
    """Verifying multi-row header detection doesn't corrupt the numeric values."""
    _, cells, _ = extract_tables(_INCOME_STMT_TWO_ROW, accession="t3")
    rev_2025 = [c for c in cells if c["row_path"] == ["Net revenues"] and c["col_period_end"] == "2025-12-31"]
    assert rev_2025
    assert rev_2025[0]["display_value"] == 45916.0
    assert rev_2025[0]["normalized_value"] == 45916000.0  # scale=1000 from "in thousands"


def test_dollar_symbol_row_not_data():
    """A row of '$' symbols between header and data must not disrupt header detection."""
    html = """
    <p>in thousands</p>
    <table>
      <tr><th></th><th colspan="2">Three Months Ended March 31,</th></tr>
      <tr><td></td><td>2026</td><td>2025</td></tr>
      <tr><td></td><td>$</td><td>$</td></tr>
      <tr><td>Net revenues</td><td>8,598</td><td>14,018</td></tr>
    </table>
    """
    _, cells, _ = extract_tables(html, accession="t4")
    rev = [c for c in cells if c["row_path"] == ["Net revenues"] and c["display_value"] is not None]
    period_ends = {c["col_period_end"] for c in rev}
    assert "2026-03-31" in period_ends, f"Got: {period_ends}"
    assert "2025-03-31" in period_ends, f"Got: {period_ends}"


def test_reconstruct_colspan_rowspan():
    html = """
    <table>
      <tr><th></th><th colspan="2">Three Months Ended</th></tr>
      <tr><th>Metric</th><th>2026</th><th>2025</th></tr>
      <tr><td>Net revenues</td><td>$8,598</td><td>$14,018</td></tr>
    </table>
    """
    soup = BeautifulSoup(html, "lxml")
    grid = reconstruct_table_grid(soup.find("table"))
    assert len(grid[0]) == 3
    assert grid[2][1]["text"] == "$8,598"


def test_extract_tables_cells():
    html = """
    <p>Condensed Consolidated Statements of Operations ($ in thousands)</p>
    <table>
      <tr><th></th><th>2026</th><th>2025</th></tr>
      <tr><td>Net revenues</td><td>$8,598</td><td>$14,018</td></tr>
      <tr><td>Cost of revenues</td><td>5,361</td><td>8,076</td></tr>
      <tr><td>Loss from operations</td><td>(27,766)</td><td>(28,000)</td></tr>
    </table>
    """
    tables, cells, markdowns = extract_tables(html, accession="abc")
    assert len(tables) == 1
    assert markdowns["TABLE_0001"]
    rev_cells = [c for c in cells if c["row_path"] == ["Net revenues"] and c["display_value"] == 8598]
    assert rev_cells
    assert rev_cells[0]["normalized_value"] == 8598000
