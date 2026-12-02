"""Runtime settings, loaded from keyword arguments or ``KOTAN_AUDIT_*`` environment variables.

kotan-audit needs no configuration to run locally. Every setting has a safe
default; environment variables exist for operators who want to tune DuckDB
resource limits or swap in plugin implementations.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator

__all__ = ["ENV_PREFIX", "Settings"]

ENV_PREFIX = "KOTAN_AUDIT_"

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off", ""})


def _parse_bool(raw: str, var: str) -> bool:
    value = raw.strip().lower()
    if value in _TRUTHY:
        return True
    if value in _FALSY:
        return False
    raise ValueError(f"{var} must be a boolean (true/false), got {raw!r}")


class Settings(BaseModel):
    """Process-level configuration.

    Attributes:
        plugins_enabled: Discover third-party plugins via entry points.
        execution_backend: Registered name of the ``ExecutionBackend`` to use.
        storage_backend: Registered name of the ``StorageBackend`` to use.
        auth_provider: Registered name of the ``AuthProvider`` to use.
        telemetry_hooks: Registered names of ``TelemetryHook`` implementations
            that all receive every event.
        duckdb_memory_limit: DuckDB ``memory_limit`` (e.g. ``"4GB"``); DuckDB
            spills to disk beyond it.
        duckdb_threads: DuckDB worker thread count; ``None`` uses all cores.
        duckdb_temp_directory: Spill directory for out-of-core execution.
        log_level: Python logging level name for the ``kotan_audit`` logger.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    plugins_enabled: bool = True
    execution_backend: str = "duckdb"
    storage_backend: str = "local"
    auth_provider: str = "noop"
    telemetry_hooks: tuple[str, ...] = ("noop",)
    duckdb_memory_limit: str | None = None
    duckdb_threads: int | None = Field(default=None, ge=1)
    duckdb_temp_directory: str | None = None
    log_level: str = "WARNING"

    @field_validator("execution_backend", "storage_backend", "auth_provider")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("backend names must be non-empty")
        return value

    @field_validator("telemetry_hooks")
    @classmethod
    def _clean_hooks(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(dict.fromkeys(v.strip() for v in value if v.strip()))
        return cleaned or ("noop",)

    @field_validator("log_level")
    @classmethod
    def _upper_level(cls, value: str) -> str:
        level = value.strip().upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"invalid log level {value!r}")
        return level

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Build settings from ``KOTAN_AUDIT_*`` variables, falling back to defaults."""
        env = os.environ if environ is None else environ
        data: dict[str, object] = {}

        def get(key: str) -> str | None:
            return env.get(ENV_PREFIX + key)

        if (raw := get("DISABLE_PLUGINS")) is not None:
            data["plugins_enabled"] = not _parse_bool(raw, ENV_PREFIX + "DISABLE_PLUGINS")
        for key, field_name in (
            ("EXECUTION_BACKEND", "execution_backend"),
            ("STORAGE_BACKEND", "storage_backend"),
            ("AUTH_PROVIDER", "auth_provider"),
            ("DUCKDB_MEMORY_LIMIT", "duckdb_memory_limit"),
            ("DUCKDB_TEMP_DIRECTORY", "duckdb_temp_directory"),
            ("LOG_LEVEL", "log_level"),
        ):
            if (raw := get(key)) is not None and raw.strip():
                data[field_name] = raw.strip()
        if (raw := get("TELEMETRY_HOOKS")) is not None:
            data["telemetry_hooks"] = tuple(raw.split(","))
        if (raw := get("DUCKDB_THREADS")) is not None and raw.strip():
            data["duckdb_threads"] = int(raw)
        return cls.model_validate(data)
