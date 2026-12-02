"""Shared helpers that turn loosely-typed staging relations into canonical tables.

Adapters register raw files as views, build a *staging* view whose column
names match (or alias) the canonical names, and call :func:`materialize`,
which applies casts, enum normalization, defaults, and cast-failure accounting.
All SQL targets the DuckDB dialect.
"""

from __future__ import annotations

import glob
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from kotan_audit.backends.duckdb_backend import detect_file_format, quote_identifier
from kotan_audit.errors import IngestionError
from kotan_audit.ports import ExecutionBackend, FileFormat
from kotan_audit.schema import ColumnSpec, TableSpec

__all__ = [
    "MaterializeResult",
    "bool_expr",
    "describe",
    "find_column",
    "materialize",
    "register_source",
    "resolve_columns",
    "scalar",
    "sql_str",
]

_GLOB_CHARS = frozenset("*?[")
_NUMERIC_PREFIXES = (
    "TINYINT",
    "SMALLINT",
    "INTEGER",
    "BIGINT",
    "HUGEINT",
    "UTINYINT",
    "USMALLINT",
    "UINTEGER",
    "UBIGINT",
    "FLOAT",
    "DOUBLE",
    "DECIMAL",
    "REAL",
)


def sql_str(value: str) -> str:
    """Render ``value`` as a single-quoted SQL string literal."""
    return "'" + value.replace("'", "''") + "'"


def register_source(
    backend: ExecutionBackend,
    view: str,
    path: str,
    *,
    role: str,
    pin_csv_delimiter: bool = False,
) -> FileFormat:
    """Register a file, glob, or directory of files as view ``view``.

    ``pin_csv_delimiter`` disables delimiter sniffing (comma, or tab for ``.tsv``)
    for files whose values contain characters such as ``;`` that confuse it.

    Raises ``IngestionError`` with a clear message when nothing matches.
    """
    p = Path(path).expanduser()
    pattern = str(p)
    if p.is_dir():
        files = sorted(f for f in p.iterdir() if f.is_file() and not f.name.startswith("."))
        if not files:
            raise IngestionError(f"{role}: directory {p} contains no files")
        fmt = detect_file_format(str(files[0]))
        suffix = "".join(files[0].suffixes)
        pattern = str(p / f"*{suffix}")
    elif any(ch in pattern for ch in _GLOB_CHARS):
        if not glob.glob(pattern):
            raise IngestionError(f"{role}: no files match {pattern!r}")
        fmt = detect_file_format(pattern)
    else:
        if not p.is_file():
            raise IngestionError(f"{role}: file not found: {p}")
        fmt = detect_file_format(pattern)
    options: dict[str, str] = {}
    if fmt == "csv" and pin_csv_delimiter:
        options["delim"] = "\t" if ".tsv" in pattern.lower() else ","
    backend.register_file(view, pattern, file_format=fmt, options=options)
    return fmt


def describe(backend: ExecutionBackend, relation: str) -> dict[str, str]:
    """Return ``{lower-case column name: DuckDB type}`` for a relation."""
    rows = backend.fetch_all(f"DESCRIBE SELECT * FROM {quote_identifier(relation)}")
    return {str(r["column_name"]).lower(): str(r["column_type"]).upper() for r in rows}


def _actual_names(backend: ExecutionBackend, relation: str) -> dict[str, str]:
    return {c.lower(): c for c in backend.columns(relation)}


def find_column(names: Mapping[str, str], *candidates: str) -> str | None:
    """Return the actual column name for the first candidate present (case-insensitive)."""
    for cand in candidates:
        actual = names.get(cand.lower())
        if actual is not None:
            return actual
    return None


def _ident(name: str) -> str:
    # Source columns may contain characters outside the strict identifier pattern
    # (e.g. "meta.buyerId"); quote them safely instead of rejecting them.
    return '"' + name.replace('"', '""') + '"'


def bool_expr(src: str) -> str:
    """SQL that parses common boolean spellings in ``src``; NULL when unrecognized."""
    text = f"lower(NULLIF(trim(CAST({src} AS VARCHAR)), ''))"
    return (
        f"CASE WHEN {text} IN ('true','t','1','1.0','yes','y') THEN TRUE "
        f"WHEN {text} IN ('false','f','0','0.0','no','n') THEN FALSE END"
    )


def resolve_columns(
    backend: ExecutionBackend,
    relation: str,
    aliases: Mapping[str, tuple[str, ...]],
    *,
    required: tuple[str, ...],
    source_label: str,
) -> tuple[dict[str, str], list[str]]:
    """Map logical field names to quoted source columns (or ``NULL`` when absent).

    Returns the expression map and the list of logical fields that were absent.

    Raises:
        IngestionError: when any ``required`` logical field is missing.
    """
    names = _actual_names(backend, relation)
    exprs: dict[str, str] = {}
    absent: list[str] = []
    for logical, candidates in aliases.items():
        actual = find_column(names, *candidates)
        if actual is None:
            exprs[logical] = "NULL"
            absent.append(logical)
        else:
            exprs[logical] = _ident(actual)
    missing = [f"{f} ({' / '.join(aliases[f])})" for f in required if f in absent]
    if missing:
        available = ", ".join(sorted(names.values())) or "none"
        raise IngestionError(
            f"{source_label}: missing required column(s): {'; '.join(missing)}. "
            f"Available columns: {available}"
        )
    return exprs, absent


def scalar(backend: ExecutionBackend, sql: str) -> int:
    """Run a single-value integer query (NULL becomes 0)."""
    rows = backend.fetch_all(sql)
    value = next(iter(rows[0].values())) if rows else None
    return int(value or 0)


def _cast(src: str, src_type: str, spec: ColumnSpec) -> str:
    text = f"NULLIF(trim(CAST({src} AS VARCHAR)), '')"
    if spec.sql_type == "VARCHAR":
        if spec.enum is not None:
            return f"replace(replace(upper({text}), ' ', '_'), '-', '_')"
        return f"lower({text})" if spec.lowercase else text
    if spec.sql_type == "DOUBLE":
        return f"TRY_CAST({text} AS DOUBLE)"
    if spec.sql_type == "BIGINT":
        return f"CAST(round(TRY_CAST({text} AS DOUBLE)) AS BIGINT)"
    if spec.sql_type == "BOOLEAN":
        return src if src_type == "BOOLEAN" else bool_expr(src)
    # TIMESTAMP: numeric epochs (s / ms / us), native timestamps, or ISO-8601 strings.
    if src_type.startswith(_NUMERIC_PREFIXES):
        return _epoch_to_timestamp(f"CAST({src} AS DOUBLE)")
    if src_type.startswith("TIMESTAMP") or src_type == "DATE":
        return f"CAST({src} AS TIMESTAMP)"
    # Text: epoch digits (common in JSON exports) or ISO-8601 with optional offset.
    return (
        f"CASE WHEN regexp_full_match({text}, '\\d{{9,17}}(\\.\\d+)?') "
        f"THEN {_epoch_to_timestamp(f'TRY_CAST({text} AS DOUBLE)')} "
        f"ELSE CAST(TRY_CAST({text} AS TIMESTAMPTZ) AS TIMESTAMP) END"
    )


def _epoch_to_timestamp(x: str) -> str:
    """Epoch seconds, milliseconds, or microseconds (by magnitude) to a UTC TIMESTAMP."""
    return (
        f"CAST(to_timestamp(CASE WHEN {x} > 1e14 THEN {x} / 1e6 "
        f"WHEN {x} > 1e11 THEN {x} / 1e3 ELSE {x} END) AS TIMESTAMP)"
    )


@dataclass(slots=True)
class MaterializeResult:
    table: str
    row_count: int
    warnings: list[str] = field(default_factory=list)


def materialize(
    backend: ExecutionBackend, spec: TableSpec, staging: str, *, source_label: str
) -> MaterializeResult:
    """Create canonical table ``spec.name`` from relation ``staging``.

    Raises:
        IngestionError: if required columns are missing from ``staging``.
    """
    types = describe(backend, staging)
    names = _actual_names(backend, staging)
    selects: list[str] = []
    failure_checks: list[tuple[str, str]] = []
    missing: list[str] = []
    warnings: list[str] = []

    for col in spec.columns:
        actual = find_column(names, col.name, *col.aliases)
        if actual is None:
            if col.required:
                missing.append(col.name)
                continue
            selects.append(f"CAST({col.default_sql} AS {col.sql_type}) AS {col.name}")
            if col.warn_if_missing:
                warnings.append(
                    f"{spec.name}: column '{col.name}' not provided by {source_label}; "
                    f"defaulted to {col.default_sql}."
                )
            continue
        src = _ident(actual)
        expr = _cast(src, types[actual.lower()], col)
        selects.append(f"{expr} AS {col.name}")
        if col.sql_type != "VARCHAR":
            failure_checks.append(
                (
                    col.name,
                    f"count(*) FILTER (WHERE {src} IS NOT NULL "
                    f"AND NULLIF(trim(CAST({src} AS VARCHAR)), '') "
                    f"IS NOT NULL AND ({expr}) IS NULL)",
                )
            )
    if missing:
        available = ", ".join(sorted(names.values())) or "none"
        raise IngestionError(
            f"{spec.name} ({source_label}): missing required column(s) "
            f"{', '.join(missing)}. Available columns: {available}"
        )

    table = quote_identifier(spec.name)
    backend.execute(
        f"CREATE OR REPLACE TABLE {table} AS SELECT {', '.join(selects)} "
        f"FROM {quote_identifier(staging)}"
    )

    if failure_checks:
        agg = ", ".join(f"{sql} AS {quote_identifier(name)}" for name, sql in failure_checks)
        row = backend.fetch_all(f"SELECT {agg} FROM {quote_identifier(staging)}")[0]
        for name, _ in failure_checks:
            n = int(row[name] or 0)
            if n:
                warnings.append(
                    f"{spec.name}: {n:,} value(s) in '{name}' could not be parsed and were "
                    "set to NULL."
                )

    count = int(backend.fetch_all(f"SELECT count(*) AS n FROM {table}")[0]["n"])
    return MaterializeResult(spec.name, count, warnings)
