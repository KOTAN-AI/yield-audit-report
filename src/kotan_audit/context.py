"""Immutable execution context propagated through every SDK entry point.

The open-source edition runs as a single local tenant. Hosted or enterprise
deployments construct richer contexts (real tenant IDs, authenticated actors,
granted scopes) and pass them into the same SDK functions, so no core code
changes are needed to go multi-tenant.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

__all__ = [
    "DEFAULT_ACTOR_ID",
    "DEFAULT_TENANT_ID",
    "ExecutionContext",
    "new_trace_id",
    "resolve_context",
]

DEFAULT_TENANT_ID = "local"
DEFAULT_ACTOR_ID = "cli"


def new_trace_id() -> str:
    """Return a new random 32-character hexadecimal trace identifier."""
    return uuid.uuid4().hex


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    """Who is running an audit, on behalf of which tenant, with which permissions.

    Attributes:
        tenant_id: Tenant namespace. ``"local"`` for the open-source edition.
        actor_id: The user, service account, or tool initiating the call.
        scopes: Permission scopes granted to the actor. Interpreted by the
            configured ``AuthProvider``; the default no-op provider ignores them.
        trace_id: Correlation identifier for logs, telemetry, and report metadata.
    """

    tenant_id: str = DEFAULT_TENANT_ID
    actor_id: str = DEFAULT_ACTOR_ID
    scopes: frozenset[str] = frozenset()
    trace_id: str = field(default_factory=new_trace_id)

    def __post_init__(self) -> None:
        if not self.tenant_id or not self.tenant_id.strip():
            raise ValueError("ExecutionContext.tenant_id must be a non-empty string")
        if not self.actor_id or not self.actor_id.strip():
            raise ValueError("ExecutionContext.actor_id must be a non-empty string")
        if not self.trace_id or not self.trace_id.strip():
            raise ValueError("ExecutionContext.trace_id must be a non-empty string")
        # Accept any iterable of scopes at construction time but always store a frozenset.
        scopes: object = self.scopes
        if not isinstance(scopes, frozenset):
            object.__setattr__(self, "scopes", frozenset(self.scopes))

    @classmethod
    def local(cls, *, actor_id: str = DEFAULT_ACTOR_ID) -> ExecutionContext:
        """Return the default single-tenant local context."""
        return cls(tenant_id=DEFAULT_TENANT_ID, actor_id=actor_id)

    @property
    def is_local(self) -> bool:
        """True when running as the default open-source local tenant."""
        return self.tenant_id == DEFAULT_TENANT_ID

    def has_scope(self, scope: str) -> bool:
        """Return True if ``scope`` was granted to this context."""
        return scope in self.scopes

    def with_scopes(self, scopes: Iterable[str]) -> ExecutionContext:
        """Return a copy with ``scopes`` added to the existing scopes."""
        return replace(self, scopes=self.scopes | frozenset(scopes))

    def child(self) -> ExecutionContext:
        """Return a copy with a fresh trace ID, e.g. for a sub-operation."""
        return replace(self, trace_id=new_trace_id())


def resolve_context(context: ExecutionContext | None) -> ExecutionContext:
    """Return ``context`` or, if omitted, a new local single-tenant context."""
    return context if context is not None else ExecutionContext.local()
