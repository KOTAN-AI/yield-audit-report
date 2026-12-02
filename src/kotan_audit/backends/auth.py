"""Default authorization provider for the open-source, single-tenant edition."""

from __future__ import annotations

from kotan_audit.context import ExecutionContext

__all__ = ["NoOpAuthProvider"]


class NoOpAuthProvider:
    """Allows every action. Suitable only for local, single-user execution.

    Hosted deployments should register an ``AuthProvider`` that checks
    ``context.scopes`` and ``context.tenant_id`` against an identity provider.
    """

    @property
    def name(self) -> str:
        return "noop"

    def authorize(
        self, context: ExecutionContext, action: str, resource: str | None = None
    ) -> None:
        return None
