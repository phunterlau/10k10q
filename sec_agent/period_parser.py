from __future__ import annotations

import re
from datetime import date
from typing import Any

MONTH_MAP: dict[str, int] = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7,
    "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_WORD_MONTHS: dict[str, int] = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}

# Quarter → (start_month, end_month, end_day)
_QUARTER_MAP: dict[int, tuple[int, int, int]] = {
    1: (1, 3, 31),
    2: (4, 6, 30),
    3: (7, 9, 30),
    4: (10, 12, 31),
}

# "Three Months Ended March 31, 2026" / "3 Months Ended March 31, 2026"
_RE_DURATION = re.compile(
    r"(\w+)\s+months?\s+ended\s+(\w+)\s+(\d{1,2}),?\s+(\d{4})",
    re.I,
)
# "Year Ended December 31, 2025" / "Fiscal Year Ended ..."
_RE_YEAR_ENDED = re.compile(
    r"(?:fiscal\s+)?year\s+ended\s+(\w+)\s+(\d{1,2}),?\s+(\d{4})",
    re.I,
)
# "As of March 31, 2026" / "At March 31, 2026"
_RE_AS_OF = re.compile(
    r"(?:as\s+of|at)\s+(\w+)\s+(\d{1,2}),?\s+(\d{4})",
    re.I,
)
# "Q1 2026", "Q2 FY2025", "Q3FY25"
_RE_QUARTER = re.compile(r"\bQ([1-4])\s*(?:FY\s*)?(\d{4}|\d{2})\b", re.I)
# "FY2025", "FY25"
_RE_FY = re.compile(r"\bFY\s*(\d{2,4})\b", re.I)
# Bare year "2026" alone
_RE_YEAR_ONLY = re.compile(r"^\s*(\d{4})\s*$")
# Bare month-day-year: must use long/short month name to avoid false matches
_MONTH_NAMES = (
    r"January|February|March|April|May|June|July|August|"
    r"September|October|November|December|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
)
_RE_BARE_DATE = re.compile(
    rf"\b({_MONTH_NAMES})\b\.?\s+(\d{{1,2}}),?\s+(\d{{4}})",
    re.I,
)


def _word_to_months(s: str) -> int | None:
    t = s.strip().lower()
    if t.isdigit():
        n = int(t)
        return n if 1 <= n <= 12 else None
    return _WORD_MONTHS.get(t)


def _parse_mdy(month: str, day: str, year: str) -> date | None:
    m = MONTH_MAP.get(month.lower().rstrip("."))
    if m is None:
        return None
    try:
        return date(int(year), m, int(day))
    except ValueError:
        return None


def _expand_year(yr: int) -> int:
    return 2000 + yr if yr < 100 else yr


def _period_start(end: date, n_months: int) -> date:
    """Return the first day of the month that begins an N-month period ending on *end*.

    SEC filings use the convention that "N Months Ended [last-day-of-month]" starts on
    the first day of the month (end.month - n_months + 1).  Using relativedelta would
    yield December 30 instead of January 1 for "Six Months Ended June 30" because June
    has 30 days and December has 31; this helper avoids that edge case.
    """
    start_month = end.month - n_months + 1
    start_year = end.year
    while start_month <= 0:
        start_month += 12
        start_year -= 1
    return date(start_year, start_month, 1)


def parse_period_string(text: str) -> dict[str, Any]:
    """Parse a period/date string from a SEC table column header.

    Returns a dict with:
      period_start    ISO date string or None (None for instants)
      period_end      ISO date string
      period_type     "duration" | "instant" | "year" | "quarter"
      duration_months int (only for duration/year/quarter)

    Returns {} if no period can be parsed.
    """
    s = text.strip()

    # "X Months Ended Month DD, YYYY"
    m = _RE_DURATION.search(s)
    if m:
        n = _word_to_months(m.group(1))
        end = _parse_mdy(m.group(2), m.group(3), m.group(4))
        if n and end:
            return {
                "period_start": _period_start(end, n).isoformat(),
                "period_end": end.isoformat(),
                "period_type": "duration",
                "duration_months": n,
            }

    # "Year Ended Month DD, YYYY"
    m = _RE_YEAR_ENDED.search(s)
    if m:
        end = _parse_mdy(m.group(1), m.group(2), m.group(3))
        if end:
            return {
                "period_start": _period_start(end, 12).isoformat(),
                "period_end": end.isoformat(),
                "period_type": "duration",
                "duration_months": 12,
            }

    # "As of / At Month DD, YYYY"
    m = _RE_AS_OF.search(s)
    if m:
        d = _parse_mdy(m.group(1), m.group(2), m.group(3))
        if d:
            return {"period_start": None, "period_end": d.isoformat(), "period_type": "instant"}

    # "Q1 2026" / "Q2 FY25"
    m = _RE_QUARTER.search(s)
    if m:
        q = int(m.group(1))
        yr = _expand_year(int(m.group(2)))
        sm, em, ed = _QUARTER_MAP[q]
        try:
            return {
                "period_start": date(yr, sm, 1).isoformat(),
                "period_end": date(yr, em, ed).isoformat(),
                "period_type": "quarter",
                "duration_months": 3,
            }
        except ValueError:
            pass

    # "FY2025" / "FY25"
    m = _RE_FY.search(s)
    if m:
        yr = _expand_year(int(m.group(1)))
        return {
            "period_start": date(yr, 1, 1).isoformat(),
            "period_end": date(yr, 12, 31).isoformat(),
            "period_type": "year",
            "duration_months": 12,
        }

    # "2026" alone
    m = _RE_YEAR_ONLY.match(s)
    if m:
        yr = int(m.group(1))
        return {
            "period_start": date(yr, 1, 1).isoformat(),
            "period_end": date(yr, 12, 31).isoformat(),
            "period_type": "year",
            "duration_months": 12,
        }

    # Bare date: "March 31, 2026" — treat as instant
    m = _RE_BARE_DATE.search(s)
    if m:
        d = _parse_mdy(m.group(1), m.group(2), m.group(3))
        if d:
            return {"period_start": None, "period_end": d.isoformat(), "period_type": "instant"}

    return {}


def parse_col_path_period(col_path: list[str]) -> dict[str, Any]:
    """Parse the period from a column header path (list of header row texts).

    Tries joined string first (handles "Three Months Ended" / "March 31, 2026" split
    across two header rows), then falls back to each part individually.
    Returns {} if no period can be parsed.
    """
    if not col_path:
        return {}
    joined = " ".join(col_path)
    result = parse_period_string(joined)
    if result:
        return result
    for part in col_path:
        result = parse_period_string(part)
        if result:
            return result
    return {}
