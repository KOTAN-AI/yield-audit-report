"""Number formatting and emoji enforcement shared by every renderer."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

from kotan_audit.errors import KotanAuditError

__all__ = [
    "DASH",
    "EmojiError",
    "assert_no_emoji",
    "fmt_cpm",
    "fmt_date",
    "fmt_int",
    "fmt_pct",
    "fmt_usd",
    "sanitize",
    "strip_emoji",
]

DASH = "—"  # em dash, used for "not applicable" cells

# Pictographs, symbols, dingbats, regional indicators, variation selectors, keycaps, ZWJ.
_EMOJI = re.compile(
    "["
    "\U0001f000-\U0001faff"  # mahjong .. symbols & pictographs extended-A
    "\U0001fc00-\U0001ffff"
    "☀-➿"  # misc symbols, dingbats
    "⬀-⯿"  # misc symbols and arrows (stars, squares)
    "⌀-⏿"  # misc technical (watch, hourglass)
    "︎️"  # variation selectors
    "⃣"  # combining enclosing keycap
    "‍"  # zero-width joiner
    "\U000e0020-\U000e007f"  # tag characters
    "]"
)


class EmojiError(KotanAuditError):
    """Raised if rendered output contains an emoji (reports must contain none)."""


def strip_emoji(text: str) -> str:
    """Remove emoji characters and collapse the whitespace they leave behind."""
    cleaned = _EMOJI.sub("", text)
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip() if cleaned != text else text


def sanitize(value: Any) -> Any:
    """Recursively strip emojis from every string in a JSON-like structure."""
    if isinstance(value, str):
        return strip_emoji(value)
    if isinstance(value, dict):
        return {k: sanitize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    return value


def assert_no_emoji(text: str, *, where: str) -> None:
    match = _EMOJI.search(text)
    if match:
        raise EmojiError(f"{where} contains a disallowed emoji character {match.group()!r}")


def fmt_usd(value: float | None) -> str:
    if value is None:
        return DASH
    if value != 0 and abs(value) < 0.01:
        return "< $0.01" if value > 0 else "> -$0.01"
    sign = "-" if value < 0 else ""
    return f"{sign}${abs(value):,.2f}"


def fmt_cpm(value: float | None) -> str:
    return DASH if value is None else f"${value:,.2f}"


def fmt_pct(value: float | None, digits: int = 1) -> str:
    return DASH if value is None else f"{value:,.{digits}f}%"


def fmt_int(value: int | float | None) -> str:
    return DASH if value is None else f"{value:,.0f}"


def fmt_date(value: dt.date | None) -> str:
    return DASH if value is None else value.isoformat()
