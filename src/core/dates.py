from __future__ import annotations

import calendar
import datetime as dt
import math
import re
from typing import Any

_MONTH_MAP = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_ROLLING_RE = re.compile(
    r"\b(rolling|ongoing|open\s+all\s+year|all\s+year\s+round|year[-\s]?round|any\s?time|continuous(?:ly)?|open\s+until\s+filled)\b",
    re.IGNORECASE,
)

_CLOSED_RE = re.compile(
    r"\b(closed|expired|applications?\s+(?:are\s+)?closed|no\s+longer\s+accepting|deadline\s+(?:has\s+)?passed)\b",
    re.IGNORECASE,
)

_ISO_RE = re.compile(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_DMY_WORD_RE = re.compile(r"(?<!\d)(\d{1,2})[\s,-]+([A-Za-z]{3,9})[\s,-]+(\d{4})(?!\d)")
_MDY_WORD_RE = re.compile(r"\b([A-Za-z]{3,9})[\s,-]+(\d{1,2})(?:[\s,]+|-)(\d{4})(?!\d)")
_NUMERIC_Y4_RE = re.compile(r"(?<!\d)(\d{1,2})([/.-])(\d{1,2})\2(\d{4})(?!\d)")
_NUMERIC_Y2_RE = re.compile(r"(?<!\d)(\d{1,2})([/.-])(\d{1,2})\2(\d{2})(?!\d)")
_MONTH_WINDOW_RE = re.compile(
    r"\b([A-Za-z]{3,9})\s*(?:-|/|to)\s*([A-Za-z]{3,9})(?:[,\s]+(\d{4}))?\b",
    re.IGNORECASE,
)
_MONTH_YEAR_RE = re.compile(r"\b([A-Za-z]{3,9})[,\s]+(\d{4})(?!\d)")
_DM_NO_YEAR_RE = re.compile(r"(?<!\d)(\d{1,2})\s+([A-Za-z]{3,9})\b(?!\s+\d{4})")
_MD_NO_YEAR_RE = re.compile(r"\b([A-Za-z]{3,9})\s+(\d{1,2})\b(?!\s*,?\s*\d{4})")


def _sane_date(d: dt.date) -> dt.date | None:
    return d if 2000 <= d.year <= 2100 else None


def _make_date(year: int, month: int, day: int) -> dt.date | None:
    if not (2000 <= year <= 2100):
        return None
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _infer_cycle_date(month: int, day: int | None, ref: dt.date) -> dt.date | None:
    target_day = day if day is not None else calendar.monthrange(ref.year, month)[1]
    clamped_day = min(target_day, calendar.monthrange(ref.year, month)[1])
    candidate = _make_date(ref.year, month, clamped_day)
    if candidate is None:
        return None
    if candidate < ref:
        next_year = ref.year + 1
        if next_year > 2100:
            return None
        next_target = day if day is not None else calendar.monthrange(next_year, month)[1]
        next_day = min(next_target, calendar.monthrange(next_year, month)[1])
        return _make_date(next_year, month, next_day)
    return candidate


def _preclean(raw_str: str) -> str:
    s = raw_str.replace("–", "-").replace("—", "-").replace("−", "-")
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s, flags=re.IGNORECASE)
    s = re.sub(r"\bSept\.?", "Sep", s, flags=re.IGNORECASE)
    s = re.sub(r"\b([A-Za-z]{3,9})\.", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _is_missing(raw: Any) -> bool:
    if raw is None:
        return True
    if type(raw).__name__ in ("NaTType", "NAType"):
        return True
    if isinstance(raw, float) and math.isnan(raw):
        return True
    return False


def parse_deadline(
    raw: Any,
    reference_date: dt.date | None = None,
    prefer_month_first: bool = False,
) -> dt.date | None:
    if _is_missing(raw):
        return None

    if hasattr(raw, "to_pydatetime"):
        try:
            raw = raw.to_pydatetime()
        except Exception:
            return None

    if isinstance(raw, dt.datetime):
        return _sane_date(raw.date())
    if isinstance(raw, dt.date):
        return _sane_date(raw)

    s = str(raw).strip()
    if not s or s.lower() in {"nan", "nat", "none", "null", "n/a", "na", "tba", "tbd", "unspecified"}:
        return None

    ref = reference_date or dt.date.today()
    cleaned = _preclean(s)

    for m in _ISO_RE.finditer(cleaned):
        d = _make_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d is not None:
            return d

    for m in _DMY_WORD_RE.finditer(cleaned):
        month = _MONTH_MAP.get(m.group(2).lower())
        if month is not None:
            d = _make_date(int(m.group(3)), month, int(m.group(1)))
            if d is not None:
                return d

    for m in _MDY_WORD_RE.finditer(cleaned):
        month = _MONTH_MAP.get(m.group(1).lower())
        if month is not None:
            d = _make_date(int(m.group(3)), month, int(m.group(2)))
            if d is not None:
                return d

    for m in _NUMERIC_Y4_RE.finditer(cleaned):
        a, b, y = int(m.group(1)), int(m.group(3)), int(m.group(4))
        if a > 12 and 1 <= b <= 12:
            day, month = a, b
        elif b > 12 and 1 <= a <= 12:
            month, day = a, b
        elif 1 <= a <= 12 and 1 <= b <= 12:
            if prefer_month_first:
                month, day = a, b
            else:
                day, month = a, b
        else:
            continue
        d = _make_date(y, month, day)
        if d is not None:
            return d

    for m in _NUMERIC_Y2_RE.finditer(cleaned):
        a, b, y = int(m.group(1)), int(m.group(3)), 2000 + int(m.group(4))
        if a > 12 and 1 <= b <= 12:
            day, month = a, b
        elif b > 12 and 1 <= a <= 12:
            month, day = a, b
        elif 1 <= a <= 12 and 1 <= b <= 12:
            if prefer_month_first:
                month, day = a, b
            else:
                day, month = a, b
        else:
            continue
        d = _make_date(y, month, day)
        if d is not None:
            return d

    for m in _MONTH_WINDOW_RE.finditer(cleaned):
        m1 = _MONTH_MAP.get(m.group(1).lower())
        m2 = _MONTH_MAP.get(m.group(2).lower())
        if m1 is not None and m2 is not None:
            if m.group(3):
                y = int(m.group(3))
                last_day = calendar.monthrange(y, m2)[1] if 2000 <= y <= 2100 else 0
                if last_day:
                    d = _make_date(y, m2, last_day)
                    if d is not None:
                        return d
            else:
                d = _infer_cycle_date(m2, None, ref)
                if d is not None:
                    return d

    for m in _MONTH_YEAR_RE.finditer(cleaned):
        month = _MONTH_MAP.get(m.group(1).lower())
        if month is not None:
            y = int(m.group(2))
            if 2000 <= y <= 2100:
                last_day = calendar.monthrange(y, month)[1]
                d = _make_date(y, month, last_day)
                if d is not None:
                    return d

    for m in _DM_NO_YEAR_RE.finditer(cleaned):
        month = _MONTH_MAP.get(m.group(2).lower())
        day = int(m.group(1))
        if month is not None and 1 <= day <= 31:
            d = _infer_cycle_date(month, day, ref)
            if d is not None:
                return d

    for m in _MD_NO_YEAR_RE.finditer(cleaned):
        month = _MONTH_MAP.get(m.group(1).lower())
        day = int(m.group(2))
        if month is not None and 1 <= day <= 31:
            d = _infer_cycle_date(month, day, ref)
            if d is not None:
                return d

    return None


def normalize_deadline(
    raw: Any,
    reference_date: dt.date | None = None,
    prefer_month_first: bool = False,
) -> str:
    if _is_missing(raw):
        return "Unspecified"

    if isinstance(raw, (dt.date, dt.datetime)) or hasattr(raw, "to_pydatetime"):
        parsed = parse_deadline(
            raw,
            reference_date=reference_date,
            prefer_month_first=prefer_month_first,
        )
        return parsed.isoformat() if parsed is not None else "Unspecified"

    s = str(raw).strip()
    if not s:
        return "Unspecified"

    ref = reference_date or dt.date.today()
    parsed = parse_deadline(
        raw,
        reference_date=ref,
        prefer_month_first=prefer_month_first,
    )

    if _CLOSED_RE.search(s):
        low = s.lower().lstrip()
        if parsed is None or parsed < ref or low.startswith(("closed", "expired", "applications closed", "applications are closed", "no longer accepting", "deadline has passed", "deadline passed")):
            return "Closed"

    if parsed is not None:
        if _CLOSED_RE.search(s) and _ROLLING_RE.search(s):
            return "Closed"
        return parsed.isoformat()

    if _CLOSED_RE.search(s):
        return "Closed"

    if _ROLLING_RE.search(s):
        return "Rolling"

    return "Unspecified"


def normalize_scraped_date(raw: Any, fallback: dt.date | None = None) -> str:
    fb = fallback or dt.date.today()
    parsed = parse_deadline(raw, reference_date=fb)
    if parsed is not None:
        if isinstance(raw, str) and not re.search(r"\b\d{4}\b", raw) and parsed > fb:
            candidate = _make_date(fb.year, parsed.month, parsed.day)
            if candidate is not None and candidate <= fb:
                return candidate.isoformat()
            prev = _make_date(fb.year - 1, parsed.month, parsed.day)
            if prev is not None:
                return prev.isoformat()
        return parsed.isoformat()
    return fb.isoformat()


def is_deadline_expired(raw: Any, today: dt.date | None = None) -> bool:
    ref = today or dt.date.today()
    if normalize_deadline(raw, reference_date=ref) == "Closed":
        return True
    parsed = parse_deadline(raw, reference_date=ref)
    if parsed is not None and parsed < ref:
        return True
    return False
