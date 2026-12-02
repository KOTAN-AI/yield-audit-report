"""Default execution backend: an in-process DuckDB connection.

DuckDB executes vectorized, out-of-core SQL directly over Parquet, CSV, and
JSON files, so multi-gigabyte log exports can be audited on a laptop without
loading them into Python memory. Beyond ``memory_limit`` DuckDB spills to
``temp_directory``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import TracebackType
from typing import Any

import duckdb

from kotan_audit.errors import ConfigurationError, IngestionError
from kotan_audit.ports import FileFormat
from kotan_audit.settings import Settings

__all__ = ["DuckDBExecutionBackend", "detect_file_format", "quote_identifier"]

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_EXTENSION_FORMATS: dict[str, FileFormat] = {
    ".parquet": "parquet",
    ".pq": "parquet",
    ".csv": "csv",
    ".tsv": "csv",
    ".jsonl": "jsonl",
    ".ndjson": "jsonl",
    ".json": "json",
}


def quote_identifier(name: str) -> str:
    """Validate ``name`` as a plain SQL identifier and return it double-quoted.

    Only ``[A-Za-z_][A-Za-z0-9_]*`` is accepted, which rules out injection via
    table or column names.
    """
    if not _IDENTIFIER.match(name):
        raise ConfigurationError(f"invalid SQL identifier: {name!r}")
    return f'"{name}"'


def _sql_literal(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    raise ConfigurationError(f"unsupported reader option value: {value!r}")


def detect_file_format(path: str) -> FileFormat:
    """Infer the tabular format of ``path`` from its extension (``.gz`` aware)."""
    suffixes = [s.lower() for s in Path(path).suffixes]
    if suffixes and suffixes[-1] in {".gz", ".zst"}:
        suffixes = suffixes[:-1]
    if suffixes and suffixes[-1] in _EXTENSION_FORMATS:
        return _EXTENSION_FORMATS[suffixes[-1]]
    raise IngestionError(
        f"cannot infer file format for {path!r}; expected one of "
        f"{', '.join(sorted(_EXTENSION_FORMATS))}"
    )


class DuckDBExecutionBackend:
    """``ExecutionBackend`` backed by an in-memory (spill-to-disk) DuckDB database.

    Args:
        database: DuckDB database path; ``":memory:"`` (default) keeps nothing on disk.
        memory_limit: Optional DuckDB memory limit, e.g. ``"4GB"``.
        threads: Optional worker thread count.
        temp_directory: Optional spill directory.
    """

    def __init__(
        self,
        database: str = ":memory:",
        *,
        memory_limit: str | None = None,
        threads: int | None = None,
        temp_directory: str | None = None,
    ) -> None:
        config: dict[str, str | bool | int | float | list[str]] = {}
        if memory_limit is not None:
            config["memory_limit"] = memory_limit
        if threads is not None:
            config["threads"] = threads
        if temp_directory is not None:
            config["temp_directory"] = temp_directory
        self._con = duckdb.connect(database=database, config=config)
        # Deterministic, timezone-independent results regardless of host locale.
        self._con.execute("SET TimeZone = 'UTC'")
        self._closed = False

    @classmethod
    def from_settings(cls, settings: Settings) -> DuckDBExecutionBackend:
        return cls(
            memory_limit=settings.duckdb_memory_limit,
            threads=settings.duckdb_threads,
            temp_directory=settings.duckdb_temp_directory,
        )

    # -- ExecutionBackend protocol -------------------------------------------------
    @property
    def name(self) -> str:
        return "duckdb"

    @property
    def connection(self) -> duckdb.DuckDBPyConnection:
        """The underlying DuckDB connection, for advanced in-process use."""
        return self._con

    def register_file(
        self,
        table: str,
        path: str,
        *,
        file_format: FileFormat | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> None:
        fmt = file_format or detect_file_format(path)
        reader_args = [_sql_literal(path)]
        merged: dict[str, Any] = {}
        if fmt == "csv":
            merged = {"header": True, "auto_detect": True}
        elif fmt == "jsonl":
            merged = {"format": "newline_delimited"}
        merged.update(options or {})
        for key, value in merged.items():
            if not _IDENTIFIER.match(key):
                raise ConfigurationError(f"invalid reader option name: {key!r}")
            reader_args.append(f"{key} = {_sql_literal(value)}")
        reader = {
            "parquet": "read_parquet",
            "csv": "read_csv",
            "jsonl": "read_json",
            "json": "read_json",
        }[fmt]
        sql = (
            f"CREATE OR REPLACE VIEW {quote_identifier(table)} AS "
            f"SELECT * FROM {reader}({', '.join(reader_args)})"
        )
        try:
            self._con.execute(sql)
        except duckdb.Error as exc:
            raise IngestionError(f"cannot read {path!r} as {fmt}: {exc}") from exc

    def execute(self, sql: str, parameters: Sequence[Any] | None = None) -> None:
        self._con.execute(sql, parameters)

    def fetch_all(self, sql: str, parameters: Sequence[Any] | None = None) -> list[dict[str, Any]]:
        cursor = self._con.execute(sql, parameters)
        description = cursor.description or []
        names = [col[0] for col in description]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    def table_exists(self, table: str) -> bool:
        rows = self._con.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = ? LIMIT 1", [table]
        ).fetchall()
        return bool(rows)

    def columns(self, table: str) -> list[str]:
        rows = self._con.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = ? ORDER BY ordinal_position",
            [table],
        ).fetchall()
        return [str(r[0]) for r in rows]

    def close(self) -> None:
        if not self._closed:
            self._con.close()
            self._closed = True

    # -- context manager -----------------------------------------------------------
    def __enter__(self) -> DuckDBExecutionBackend:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
