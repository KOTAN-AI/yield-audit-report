"""Shared state passed to every analysis module."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from kotan_audit.analytics.config import AnalysisConfig
from kotan_audit.ports import ExecutionBackend

__all__ = ["AnalysisContext", "Notes", "fmt_cpm", "fmt_pct", "fmt_usd", "num", "opt", "pct"]


@dataclass(slots=True)
class Notes:
    """Ordered, de-duplicated assumptions and warnings collected during analysis."""

    assumptions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def assume(self, text: str) -> None:
        if text not in self.assumptions:
            self.assumptions.append(text)

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)


@dataclass(slots=True)
class AnalysisContext:
    backend: ExecutionBackend
    config: AnalysisConfig
    notes: Notes = field(default_factory=Notes)
    has_ctv: bool = False
    requests_inferred: bool = False

    def rows(self, sql: str) -> list[dict[str, Any]]:
        return self.backend.fetch_all(sql)

    def one(self, sql: str) -> dict[str, Any]:
        rows = self.backend.fetch_all(sql)
        return rows[0] if rows else {}

    def value(self, sql: str) -> Any:
        row = self.one(sql)
        return next(iter(row.values())) if row else None


def num(value: Any, digits: int = 6) -> float:
    """Coerce a SQL numeric (possibly NULL/Decimal) to a rounded float; NULL becomes 0."""
    return round(float(value), digits) if value is not None else 0.0


def opt(value: Any, digits: int = 6) -> float | None:
    """Like :func:`num` but keeps NULL as ``None``."""
    return round(float(value), digits) if value is not None else None


def pct(part: float | int | None, whole: float | int | None) -> float:
    """``part / whole`` as a percentage rounded to 4 decimals; 0 when ``whole`` is 0."""
    if not whole or part is None:
        return 0.0
    return round(100.0 * float(part) / float(whole), 4)


def fmt_usd(value: float) -> str:
    return f"${value:,.2f}"


def fmt_cpm(value: float | None) -> str:
    return "n/a" if value is None else f"${value:,.2f}"


def fmt_pct(value: float | None, digits: int = 1) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}%"
