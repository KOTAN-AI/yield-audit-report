"""``AuditInputs``: the file locations and options describing one audit's inputs."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from kotan_audit.schema import FxRates

__all__ = ["SOURCE_ROLES", "AuditInputs"]

SOURCE_ROLES = ("auctions", "bids", "impressions", "bid_requests", "prebid", "gam", "ctv_log")
"""Every log input role across the built-in adapters."""


class AuditInputs(BaseModel):
    """Where an audit's logs and reference files live, and how to read them.

    Only the roles used by the chosen ``adapter`` need to be set:

    * ``canonical``: ``auctions``, ``bids``, ``impressions`` (+ optional ``bid_requests``)
    * ``prebid-gam``: ``prebid``, ``gam``
    * ``ctv``: ``ctv_log``

    Paths may be files, globs, or directories, and are resolved through the
    configured ``StorageBackend``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: str = "canonical"
    auctions: str | None = None
    bids: str | None = None
    impressions: str | None = None
    bid_requests: str | None = None
    prebid: str | None = None
    gam: str | None = None
    ctv_log: str | None = None
    ssp_fees: str | None = None
    reported_revenue: str | None = None
    fx_rates: FxRates = Field(default_factory=FxRates)

    def sources(self) -> dict[str, str]:
        """Log inputs that were provided, keyed by role."""
        return {role: value for role in SOURCE_ROLES if (value := getattr(self, role)) is not None}
