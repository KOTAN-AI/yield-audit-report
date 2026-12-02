from __future__ import annotations

import pydantic
import pytest
from typer.testing import CliRunner

import kotan_audit
from kotan_audit.cli import app
from kotan_audit.settings import Settings


def test_settings_defaults() -> None:
    s = Settings.from_env({})
    assert s.plugins_enabled
    assert s.execution_backend == "duckdb"
    assert s.telemetry_hooks == ("noop",)


def test_settings_from_env() -> None:
    s = Settings.from_env(
        {
            "KOTAN_AUDIT_DISABLE_PLUGINS": "true",
            "KOTAN_AUDIT_TELEMETRY_HOOKS": "logging, noop,logging,",
            "KOTAN_AUDIT_DUCKDB_THREADS": "2",
            "KOTAN_AUDIT_DUCKDB_MEMORY_LIMIT": "1GB",
            "KOTAN_AUDIT_LOG_LEVEL": "debug",
            "UNRELATED": "x",
        }
    )
    assert not s.plugins_enabled
    assert s.telemetry_hooks == ("logging", "noop")
    assert s.duckdb_threads == 2
    assert s.duckdb_memory_limit == "1GB"
    assert s.log_level == "DEBUG"


@pytest.mark.parametrize(
    "env",
    [
        {"KOTAN_AUDIT_DISABLE_PLUGINS": "maybe"},
        {"KOTAN_AUDIT_DUCKDB_THREADS": "0"},
        {"KOTAN_AUDIT_LOG_LEVEL": "LOUD"},
    ],
)
def test_settings_invalid(env: dict[str, str]) -> None:
    with pytest.raises((ValueError, pydantic.ValidationError)):
        Settings.from_env(env)


def test_settings_frozen() -> None:
    with pytest.raises(pydantic.ValidationError):
        Settings().execution_backend = "spark"


def test_public_api_exports_resolve() -> None:
    for name in kotan_audit.__all__:
        assert hasattr(kotan_audit, name), name


def test_cli_version() -> None:
    result = CliRunner().invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.startswith("kotan-audit ")


def test_cli_plugins_lists_builtins() -> None:
    result = CliRunner().invoke(app, ["plugins"])
    assert result.exit_code == 0
    assert "execution_backend:" in result.stdout
    assert "duckdb" in result.stdout
    assert "ingestion_adapter:" in result.stdout
