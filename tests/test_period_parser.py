import pytest
from sec_agent.period_parser import parse_col_path_period, parse_period_string


# ---------------------------------------------------------------------------
# parse_period_string — duration patterns
# ---------------------------------------------------------------------------

def test_three_months_ended():
    r = parse_period_string("Three Months Ended March 31, 2026")
    assert r["period_end"] == "2026-03-31"
    assert r["period_start"] == "2026-01-01"
    assert r["period_type"] == "duration"
    assert r["duration_months"] == 3


def test_nine_months_ended():
    r = parse_period_string("Nine Months Ended September 30, 2025")
    assert r["period_end"] == "2025-09-30"
    assert r["period_start"] == "2025-01-01"
    assert r["duration_months"] == 9


def test_six_months_ended():
    r = parse_period_string("Six Months Ended June 30, 2025")
    assert r["period_end"] == "2025-06-30"
    assert r["period_start"] == "2025-01-01"
    assert r["duration_months"] == 6


def test_year_ended():
    r = parse_period_string("Year Ended December 31, 2024")
    assert r["period_end"] == "2024-12-31"
    assert r["period_start"] == "2024-01-01"
    assert r["period_type"] == "duration"
    assert r["duration_months"] == 12


def test_fiscal_year_ended_non_calendar():
    r = parse_period_string("Fiscal Year Ended June 30, 2025")
    assert r["period_end"] == "2025-06-30"
    assert r["period_start"] == "2024-07-01"
    assert r["duration_months"] == 12


def test_numeric_months():
    r = parse_period_string("3 Months Ended March 31, 2026")
    assert r["period_end"] == "2026-03-31"
    assert r["duration_months"] == 3


# ---------------------------------------------------------------------------
# Instant patterns
# ---------------------------------------------------------------------------

def test_as_of():
    r = parse_period_string("As of March 31, 2026")
    assert r["period_end"] == "2026-03-31"
    assert r["period_start"] is None
    assert r["period_type"] == "instant"


def test_bare_date():
    r = parse_period_string("December 31, 2025")
    assert r["period_end"] == "2025-12-31"
    assert r["period_type"] == "instant"


def test_bare_date_no_comma():
    r = parse_period_string("March 31 2026")
    assert r["period_end"] == "2026-03-31"


# ---------------------------------------------------------------------------
# Year / quarter labels
# ---------------------------------------------------------------------------

def test_year_only():
    r = parse_period_string("2026")
    assert r["period_start"] == "2026-01-01"
    assert r["period_end"] == "2026-12-31"
    assert r["period_type"] == "year"


def test_quarter_label():
    r = parse_period_string("Q1 2026")
    assert r["period_start"] == "2026-01-01"
    assert r["period_end"] == "2026-03-31"
    assert r["period_type"] == "quarter"
    assert r["duration_months"] == 3


def test_q4():
    r = parse_period_string("Q4 2025")
    assert r["period_start"] == "2025-10-01"
    assert r["period_end"] == "2025-12-31"


def test_fy_label():
    r = parse_period_string("FY2025")
    assert r["period_start"] == "2025-01-01"
    assert r["period_end"] == "2025-12-31"
    assert r["period_type"] == "year"


def test_fy_two_digit():
    r = parse_period_string("FY25")
    assert r["period_end"] == "2025-12-31"


# ---------------------------------------------------------------------------
# No match
# ---------------------------------------------------------------------------

def test_empty_string():
    assert parse_period_string("") == {}


def test_unrecognized():
    assert parse_period_string("Net revenues") == {}


def test_column_label_no_date():
    assert parse_period_string("Amount") == {}


# ---------------------------------------------------------------------------
# parse_col_path_period — list joining
# ---------------------------------------------------------------------------

def test_col_path_joined():
    # Common SEC pattern: two header rows
    r = parse_col_path_period(["Three Months Ended", "March 31, 2026"])
    assert r["period_end"] == "2026-03-31"
    assert r["period_start"] == "2026-01-01"


def test_col_path_single():
    r = parse_col_path_period(["Year Ended December 31, 2024"])
    assert r["period_end"] == "2024-12-31"


def test_col_path_bare_date_part():
    r = parse_col_path_period(["", "December 31, 2025"])
    assert r["period_end"] == "2025-12-31"


def test_col_path_empty():
    assert parse_col_path_period([]) == {}


def test_col_path_no_period():
    assert parse_col_path_period(["Net revenues", "Amount"]) == {}
