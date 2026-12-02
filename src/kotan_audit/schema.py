"""Canonical schema: enums, column specifications, and Pydantic record models.

Incoming logs are normalized into three canonical tables joined on
``auction_id`` (``pod_id`` + ``slot_position`` further identify CTV/FAST
slots, and each CTV slot carries its own ``auction_id``):

* ``auctions``    - auction and floor context, one row per impression opportunity or pod slot
* ``bids``        - one row per bid response, rejection, or timeout
* ``impressions`` - ad server outcome per auction (``unfilled`` when nothing served)

plus one optional table:

* ``bid_requests`` - one row per (auction, SSP) bid request, including no-bids.
  Needed for an exact bid rate; when absent, requests are inferred from ``bids``.

The ``ColumnSpec`` registry below is the single source of truth used by the
ingestion layer (casting, aliases, defaults) and by validation.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

__all__ = [
    "AUCTIONS",
    "BIDS",
    "BID_REQUESTS",
    "CANONICAL_TABLES",
    "IMPRESSIONS",
    "NON_PRICE_REJECTIONS",
    "OPTIONAL_TABLES",
    "REQUIRED_TABLES",
    "UNFILLED_SSP",
    "AuctionRecord",
    "BidRecord",
    "BidRequestRecord",
    "BidStatus",
    "ColumnSpec",
    "DealType",
    "FxRates",
    "ImpressionRecord",
    "InventoryType",
    "ReportedRevenueRecord",
    "SqlType",
    "SspFeeRecord",
    "TableSpec",
]

UNFILLED_SSP = "unfilled"
"""``impressions.winning_ssp`` sentinel for opportunities that served nothing (or slate)."""


class InventoryType(str, Enum):
    OPEN_WEB = "OPEN_WEB"
    CTV_POD = "CTV_POD"
    HYBRID = "HYBRID"


class DealType(str, Enum):
    OPEN = "OPEN"
    PMP = "PMP"
    PG = "PG"
    DIRECT = "DIRECT"


class BidStatus(str, Enum):
    VALID_WIN = "VALID_WIN"
    VALID_LOSS = "VALID_LOSS"
    REJECTED_FLOOR = "REJECTED_FLOOR"
    REJECTED_POD_DURATION = "REJECTED_POD_DURATION"
    REJECTED_DEDUP = "REJECTED_DEDUP"
    REJECTED_CREATIVE = "REJECTED_CREATIVE"
    TIMEOUT = "TIMEOUT"


NON_PRICE_REJECTIONS: frozenset[BidStatus] = frozenset(
    {BidStatus.REJECTED_POD_DURATION, BidStatus.REJECTED_DEDUP, BidStatus.REJECTED_CREATIVE}
)
"""Rejections excluded from floor-leakage totals but reported in Sections 6 and 9."""

SqlType = Literal["VARCHAR", "TIMESTAMP", "DOUBLE", "BIGINT", "BOOLEAN"]


@dataclass(frozen=True, slots=True)
class ColumnSpec:
    """One canonical column.

    Attributes:
        name: Canonical column name.
        sql_type: Target SQL type.
        required: Ingestion fails if the source lacks this column (or an alias).
        nullable: Whether NULL values are acceptable after ingestion.
        scope: ``"ctv"`` / ``"web"`` columns only matter for that inventory.
        aliases: Alternative source column names accepted (case-insensitive).
        enum: Allowed values (stored upper-case).
        default_sql: SQL literal used when an optional column is absent.
        warn_if_missing: Emit an ingestion warning when the default is used.
        lowercase: Normalize string values to lower case (e.g. SSP names).
        description: Human description, also used in documentation.
    """

    name: str
    sql_type: SqlType
    required: bool = True
    nullable: bool = False
    scope: Literal["all", "ctv", "web"] = "all"
    aliases: tuple[str, ...] = ()
    enum: type[Enum] | None = None
    default_sql: str = "NULL"
    warn_if_missing: bool = False
    lowercase: bool = False
    description: str = ""


@dataclass(frozen=True, slots=True)
class TableSpec:
    name: str
    columns: tuple[ColumnSpec, ...]
    description: str

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.columns)

    def column(self, name: str) -> ColumnSpec:
        for c in self.columns:
            if c.name == name:
                return c
        raise KeyError(name)


AUCTIONS = TableSpec(
    "auctions",
    (
        ColumnSpec("auction_id", "VARCHAR", description="Primary join key."),
        ColumnSpec("timestamp_utc", "TIMESTAMP", aliases=("timestamp", "event_time", "ts")),
        ColumnSpec("inventory_type", "VARCHAR", enum=InventoryType),
        ColumnSpec("property_id", "VARCHAR", aliases=("app_bundle", "domain", "channel")),
        ColumnSpec("placement_id", "VARCHAR", aliases=("ad_unit", "ad_unit_code")),
        ColumnSpec("device_type", "VARCHAR", aliases=("device",)),
        ColumnSpec("geo_country", "VARCHAR", aliases=("country", "geo")),
        ColumnSpec(
            "floor_price_cpm",
            "DOUBLE",
            nullable=True,
            aliases=("floor_cpm", "floor"),
            description="Applied floor. CTV floors are 30-second-equivalent (eCPM30).",
        ),
        ColumnSpec(
            "floor_currency", "VARCHAR", required=False, default_sql="'USD'", warn_if_missing=True
        ),
        ColumnSpec("floor_rule_id", "VARCHAR", required=False, nullable=True, warn_if_missing=True),
        ColumnSpec(
            "deal_type",
            "VARCHAR",
            required=False,
            enum=DealType,
            default_sql="'OPEN'",
            warn_if_missing=True,
        ),
        ColumnSpec("deal_id", "VARCHAR", required=False, nullable=True),
        ColumnSpec(
            "pod_id", "VARCHAR", required=False, nullable=True, scope="ctv", aliases=("break_id",)
        ),
        ColumnSpec(
            "slot_position",
            "BIGINT",
            required=False,
            nullable=True,
            scope="ctv",
            aliases=("pod_position",),
        ),
        ColumnSpec(
            "pod_available_seconds",
            "BIGINT",
            required=False,
            nullable=True,
            scope="ctv",
            aliases=("pod_duration", "pod_max_duration"),
        ),
    ),
    "Auction and floor context, one row per impression opportunity or CTV pod slot.",
)

BIDS = TableSpec(
    "bids",
    (
        ColumnSpec("bid_id", "VARCHAR"),
        ColumnSpec("auction_id", "VARCHAR"),
        ColumnSpec("ssp_name", "VARCHAR", aliases=("bidder", "demand_partner"), lowercase=True),
        ColumnSpec("dsp_seat_id", "VARCHAR", aliases=("buyer_id", "seat_id", "buyer_seat")),
        ColumnSpec("bid_status", "VARCHAR", enum=BidStatus, aliases=("status",)),
        ColumnSpec("raw_bid_cpm", "DOUBLE", aliases=("bid_cpm",)),
        ColumnSpec(
            "is_gross_bid",
            "BOOLEAN",
            required=False,
            default_sql="FALSE",
            warn_if_missing=True,
            aliases=("is_gross",),
        ),
        ColumnSpec(
            "net_bid_cpm",
            "DOUBLE",
            required=False,
            nullable=True,
            description="Net CPM; computed from ssp_fees when NULL.",
        ),
        ColumnSpec(
            "response_latency_ms",
            "BIGINT",
            required=False,
            nullable=True,
            warn_if_missing=True,
            aliases=("latency_ms",),
        ),
        ColumnSpec(
            "creative_duration_sec",
            "BIGINT",
            required=False,
            nullable=True,
            scope="ctv",
            aliases=("creative_duration",),
        ),
        ColumnSpec(
            "advertiser_domain",
            "VARCHAR",
            required=False,
            nullable=True,
            aliases=("adomain",),
            lowercase=True,
        ),
    ),
    "Bid responses, rejections, and timeouts.",
)

IMPRESSIONS = TableSpec(
    "impressions",
    (
        ColumnSpec("auction_id", "VARCHAR"),
        ColumnSpec("winning_ssp", "VARCHAR", lowercase=True),
        ColumnSpec("net_clearing_cpm", "DOUBLE", aliases=("clearing_cpm",)),
        ColumnSpec("is_rendered", "BOOLEAN", aliases=("is_stitched",)),
        ColumnSpec("gam_line_item_cpm", "DOUBLE", required=False, nullable=True, scope="web"),
        ColumnSpec(
            "is_gross_clearing",
            "BOOLEAN",
            required=False,
            default_sql="FALSE",
            description="Extension: TRUE when net_clearing_cpm still includes the SSP fee.",
        ),
    ),
    "Ad server clearing and render/stitch outcome per auction.",
)

BID_REQUESTS = TableSpec(
    "bid_requests",
    (
        ColumnSpec("auction_id", "VARCHAR"),
        ColumnSpec("ssp_name", "VARCHAR", aliases=("bidder", "demand_partner"), lowercase=True),
    ),
    "Optional extension: one row per bid request sent to an SSP, including no-bids.",
)

REQUIRED_TABLES: tuple[TableSpec, ...] = (AUCTIONS, BIDS, IMPRESSIONS)
OPTIONAL_TABLES: tuple[TableSpec, ...] = (BID_REQUESTS,)
CANONICAL_TABLES: dict[str, TableSpec] = {t.name: t for t in REQUIRED_TABLES + OPTIONAL_TABLES}


# ---------------------------------------------------------------------------
# Pydantic record models (row-level contracts, JSON Schema, small-data validation)
# ---------------------------------------------------------------------------
class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore", use_enum_values=False)


class AuctionRecord(_Record):
    auction_id: str = Field(min_length=1)
    timestamp_utc: dt.datetime
    inventory_type: InventoryType
    property_id: str
    placement_id: str
    device_type: str
    geo_country: str
    floor_price_cpm: float | None = Field(default=None, ge=0)
    floor_currency: str = "USD"
    floor_rule_id: str | None = None
    deal_type: DealType = DealType.OPEN
    deal_id: str | None = None
    pod_id: str | None = None
    slot_position: int | None = Field(default=None, ge=1)
    pod_available_seconds: int | None = Field(default=None, ge=0)


class BidRecord(_Record):
    bid_id: str = Field(min_length=1)
    auction_id: str = Field(min_length=1)
    ssp_name: str
    dsp_seat_id: str
    bid_status: BidStatus
    raw_bid_cpm: float = Field(ge=0)
    is_gross_bid: bool = False
    net_bid_cpm: float | None = Field(default=None, ge=0)
    response_latency_ms: int | None = Field(default=None, ge=0)
    creative_duration_sec: int | None = Field(default=None, ge=0)
    advertiser_domain: str | None = None


class ImpressionRecord(_Record):
    auction_id: str = Field(min_length=1)
    winning_ssp: str
    net_clearing_cpm: float = Field(ge=0)
    is_rendered: bool
    gam_line_item_cpm: float | None = Field(default=None, ge=0)
    is_gross_clearing: bool = False


class BidRequestRecord(_Record):
    auction_id: str = Field(min_length=1)
    ssp_name: str


class SspFeeRecord(_Record):
    """A row of ``ssp_fees.csv``. ``rev_share_pct`` is a fraction (0.15 = 15%)."""

    ssp_name: str
    rev_share_pct: float = Field(ge=0, lt=1)
    reports_gross: bool


class ReportedRevenueRecord(_Record):
    """A row of ``reported_revenue.csv`` exported from the ad server UI."""

    date: dt.date
    reported_net_revenue_usd: float


class FxRates(BaseModel):
    """Currency conversion to USD: ``rates[code]`` is USD per one unit of ``code``."""

    model_config = ConfigDict(frozen=True)

    rates: dict[str, float] = Field(default_factory=lambda: {"USD": 1.0})

    @field_validator("rates")
    @classmethod
    def _normalize(cls, value: dict[str, float]) -> dict[str, float]:
        out = {k.strip().upper(): float(v) for k, v in value.items()}
        for code, rate in out.items():
            if len(code) != 3 or not code.isalpha():
                raise ValueError(f"invalid ISO currency code {code!r}")
            if rate <= 0:
                raise ValueError(f"FX rate for {code} must be positive")
        out.setdefault("USD", 1.0)
        if out["USD"] != 1.0:
            raise ValueError("USD rate must be 1.0")
        return dict(sorted(out.items()))
