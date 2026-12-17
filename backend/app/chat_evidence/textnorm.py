"""Small text helpers shared by the chat parsers."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

# WhatsApp exports carry invisible direction marks and narrow no-break spaces
# (Android puts U+202F before AM/PM).
_INVISIBLE = dict.fromkeys(map(ord, "‎‏⁨⁩﻿"), None)

# Tanzania is UTC+3 all year (no daylight saving).
EAT = timezone(timedelta(hours=3), name="EAT")

TRUCK_RE = re.compile(
    r"\b(T[ -]?\d{3}[ -]?[A-Z]{3}|MC[ -]?\d{3}[ -]?[A-Z]{3}|K[A-Z]{2}[ -]?\d{3}[ -]?[A-Z]?)\b"
)


def clean(text: str) -> str:
    return (text or "").replace(" ", " ").replace(" ", " ").translate(_INVISIBLE)


def squash(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def to_number(raw: str | float | int) -> float:
    return float(str(raw).replace(",", "").strip().rstrip("."))


def norm_phone(raw: str | None) -> str | None:
    """Tanzanian mobile number as its 9 national digits, or ``None``."""
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith("255"):
        digits = digits[3:]
    if digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 9 and digits[0] in "67":
        return digits
    return None


def trucks_in(text: str) -> list[str]:
    return sorted({re.sub(r"[ -]", "", t) for t in TRUCK_RE.findall((text or "").upper())})


def local_to_utc(value: datetime) -> datetime:
    """A naive EAT wall-clock time from an export, as an aware UTC datetime."""
    return value.replace(tzinfo=EAT).astimezone(timezone.utc)


def day_key(value: datetime) -> str:
    """``YYYY-MM-DD`` of a naive EAT time (the register day)."""
    return value.strftime("%Y-%m-%d")


def one_off(a: str, b: str) -> bool:
    return len(a) == len(b) and sum(x != y for x, y in zip(a, b)) == 1


def edit1(a: str, b: str) -> bool:
    """``a`` and ``b`` differ by at most one insert, delete or change."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return one_off(a, b)
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))
