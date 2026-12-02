"""Exception hierarchy for kotan-audit."""

from __future__ import annotations

__all__ = [
    "AuthorizationError",
    "ConfigurationError",
    "IngestionError",
    "KotanAuditError",
    "PluginError",
    "StorageError",
]


class KotanAuditError(Exception):
    """Base class for all errors raised by kotan-audit."""


class ConfigurationError(KotanAuditError):
    """Invalid settings, unknown backend names, or inconsistent options."""


class PluginError(KotanAuditError):
    """A plugin failed to load, register, or construct."""


class AuthorizationError(KotanAuditError):
    """The active ``AuthProvider`` denied an action for the current context."""


class StorageError(KotanAuditError):
    """A storage backend could not read, write, or resolve a location."""


class IngestionError(KotanAuditError):
    """Input logs could not be read or normalized into the canonical schema."""
