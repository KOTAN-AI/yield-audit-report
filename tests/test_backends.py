from __future__ import annotations

import logging
from pathlib import Path

import pytest

from kotan_audit.backends import (
    CompositeTelemetryHook,
    DuckDBExecutionBackend,
    LocalFileStorageBackend,
    LoggingTelemetryHook,
    NoOpAuthProvider,
    NoOpTelemetryHook,
)
from kotan_audit.backends.duckdb_backend import detect_file_format, quote_identifier
from kotan_audit.context import ExecutionContext
from kotan_audit.errors import ConfigurationError, IngestionError, StorageError
from kotan_audit.ports import (
    AuthProvider,
    ExecutionBackend,
    StorageBackend,
    TelemetryEvent,
    TelemetryHook,
)
from kotan_audit.services import AuditServices
from kotan_audit.settings import Settings

CTX = ExecutionContext()


def test_defaults_satisfy_protocols() -> None:
    with DuckDBExecutionBackend() as backend:
        assert isinstance(backend, ExecutionBackend)
    assert isinstance(LocalFileStorageBackend(), StorageBackend)
    assert isinstance(NoOpAuthProvider(), AuthProvider)
    assert isinstance(NoOpTelemetryHook(), TelemetryHook)
    assert isinstance(CompositeTelemetryHook([]), TelemetryHook)


# -- storage ---------------------------------------------------------------------
def test_local_storage_roundtrip(tmp_path: Path) -> None:
    storage = LocalFileStorageBackend(tmp_path)
    location = storage.write_bytes(CTX, "nested/report.json", b"{}")
    assert Path(location) == tmp_path / "nested" / "report.json"
    assert storage.exists(CTX, "nested/report.json")
    assert storage.read_bytes(CTX, "file://" + location) == b"{}"
    assert storage.local_path(CTX, "nested/report.json") == location


def test_local_storage_rejects_escape_from_root(tmp_path: Path) -> None:
    storage = LocalFileStorageBackend(tmp_path / "root")
    with pytest.raises(StorageError, match="outside storage root"):
        storage.write_bytes(CTX, "../escape.txt", b"x")
    with pytest.raises(StorageError, match="outside storage root"):
        storage.read_bytes(CTX, "/etc/hosts")


def test_local_storage_rejects_remote_and_empty() -> None:
    storage = LocalFileStorageBackend()
    with pytest.raises(StorageError, match="storage plugin"):
        storage.exists(CTX, "s3://bucket/key")
    with pytest.raises(StorageError, match="non-empty"):
        storage.exists(CTX, "")


def test_local_storage_missing_file(tmp_path: Path) -> None:
    with pytest.raises(StorageError, match="cannot read"):
        LocalFileStorageBackend(tmp_path).read_bytes(CTX, "nope.csv")


# -- telemetry -------------------------------------------------------------------
class _Recorder:
    def __init__(self) -> None:
        self.events: list[TelemetryEvent] = []

    @property
    def name(self) -> str:
        return "recorder"

    def emit(self, event: TelemetryEvent) -> None:
        self.events.append(event)


class _Exploding:
    @property
    def name(self) -> str:
        return "exploding"

    def emit(self, event: TelemetryEvent) -> None:
        raise RuntimeError("collector down")


def test_composite_isolates_failures(caplog: pytest.LogCaptureFixture) -> None:
    rec = _Recorder()
    hook = CompositeTelemetryHook([_Exploding(), rec])
    with caplog.at_level(logging.WARNING, logger="kotan_audit.telemetry"):
        hook.emit(TelemetryEvent(name="x", context=CTX))
    assert [e.name for e in rec.events] == ["x"]
    assert "collector down" in caplog.text
    assert hook.name == "composite(exploding,recorder)"


def test_logging_hook(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="kotan_audit.telemetry"):
        LoggingTelemetryHook().emit(
            TelemetryEvent(name="audit.run", context=CTX, attributes={"rows": 3}, duration_ms=1.5)
        )
    assert "event=audit.run" in caplog.text
    assert CTX.trace_id in caplog.text


# -- duckdb ----------------------------------------------------------------------
def test_duckdb_register_and_query(tmp_path: Path) -> None:
    csv = tmp_path / "bids.csv"
    csv.write_text("bid_id,raw_bid_cpm\nb1,1.5\nb2,2.5\n")
    jsonl = tmp_path / "imps.jsonl"
    jsonl.write_text('{"auction_id": "a1", "cpm": 1.0}\n{"auction_id": "a2", "cpm": 2.0}\n')
    with DuckDBExecutionBackend(threads=1, memory_limit="256MB") as db:
        db.register_file("bids", str(csv))
        db.register_file("imps", str(jsonl))
        assert db.table_exists("bids")
        assert not db.table_exists("nope")
        assert db.columns("bids") == ["bid_id", "raw_bid_cpm"]
        rows = db.fetch_all("SELECT sum(raw_bid_cpm) AS total FROM bids WHERE bid_id <> ?", ["b0"])
        assert rows == [{"total": 4.0}]
        db.execute("CREATE TABLE t AS SELECT * FROM imps")
        assert db.fetch_all("SELECT count(*) AS n FROM t") == [{"n": 2}]
    db.close()  # idempotent


def test_duckdb_parquet_roundtrip(tmp_path: Path) -> None:
    out = tmp_path / "x.parquet"
    with DuckDBExecutionBackend() as db:
        db.execute(f"COPY (SELECT 1 AS a, 'q''uote' AS b) TO '{out}' (FORMAT parquet)")
        db.register_file("x", str(out))
        assert db.fetch_all("SELECT * FROM x") == [{"a": 1, "b": "q'uote"}]


def test_duckdb_bad_file_raises_ingestion_error(tmp_path: Path) -> None:
    with DuckDBExecutionBackend() as db, pytest.raises(IngestionError):
        db.register_file("missing", str(tmp_path / "missing.parquet"))


def test_duckdb_rejects_unsafe_identifiers() -> None:
    with pytest.raises(ConfigurationError):
        quote_identifier('bids"; DROP TABLE x; --')
    with DuckDBExecutionBackend() as db, pytest.raises(ConfigurationError):
        db.register_file("ok", "x.csv", options={"bad key": 1})


@pytest.mark.parametrize(
    ("path", "fmt"),
    [
        ("a.parquet", "parquet"),
        ("a.csv.gz", "csv"),
        ("logs/*.jsonl", "jsonl"),
        ("a.JSON", "json"),
    ],
)
def test_detect_file_format(path: str, fmt: str) -> None:
    assert detect_file_format(path) == fmt


def test_detect_file_format_unknown() -> None:
    with pytest.raises(IngestionError, match="cannot infer"):
        detect_file_format("a.xlsx")


# -- services --------------------------------------------------------------------
def test_services_default_wiring() -> None:
    services = AuditServices.create(Settings(plugins_enabled=False))
    assert services.storage.name == "local"
    assert services.auth.name == "noop"
    assert services.telemetry.name == "noop"
    backend = services.new_execution_backend()
    try:
        assert backend.name == "duckdb"
    finally:
        backend.close()


def test_services_span_emits_success_and_error() -> None:
    from kotan_audit.plugins import PluginRegistry

    reg = PluginRegistry()
    rec = _Recorder()
    reg.telemetry_hooks.register("rec", lambda _s: rec)
    reg.telemetry_hooks.register("boom", lambda _s: _Exploding())
    services = AuditServices.create(Settings(telemetry_hooks=("rec", "boom")), registry=reg)

    with services.span(CTX, "ingest", adapter="canonical") as attrs:
        attrs["rows"] = 10
    with pytest.raises(ValueError, match="bad"), services.span(CTX, "analyze"):
        raise ValueError("bad")
    services.emit(CTX, "point")

    assert [(e.name, e.status) for e in rec.events] == [
        ("ingest", "ok"),
        ("analyze", "error"),
        ("point", "ok"),
    ]
    assert rec.events[0].attributes == {"adapter": "canonical", "rows": 10}
    assert rec.events[0].duration_ms is not None
    assert rec.events[1].attributes["error_type"] == "ValueError"
