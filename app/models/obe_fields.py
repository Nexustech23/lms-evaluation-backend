# ============================================================
# Validators for the optional OBE "By View" fields (batch years, course type, section, completion flag).
# Every field is optional: None / blank means "not set", so documents written before these fields existed stay valid.
# ============================================================

from typing import Any, Optional

MIN_YEAR, MAX_YEAR = 1900, 2200
MAX_LABEL_LENGTH = 40


def optional_year(value: Any, name: str) -> Optional[int]:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a year")
    try:
        year = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a year") from None
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise ValueError(f"{name} must be between {MIN_YEAR} and {MAX_YEAR}")
    return year


def year_range(start: Any, end: Any) -> tuple[Optional[int], Optional[int]]:
    start_year, end_year = optional_year(start, "start_year"), optional_year(end, "end_year")
    if start_year is not None and end_year is not None and end_year < start_year:
        raise ValueError("end_year cannot be before start_year")
    return start_year, end_year


def optional_label(value: Any, name: str) -> Optional[str]:
    """A short free-text label (course type, section); blank is None."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text")
    text = value.strip()
    if len(text) > MAX_LABEL_LENGTH:
        raise ValueError(f"{name} must be at most {MAX_LABEL_LENGTH} characters")
    return text or None


def optional_flag(value: Any, name: str) -> Optional[bool]:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be true or false")
    return value
