"""Deterministic synthetic log generator (``kotan-audit generate-sample``).

Produces realistic, fully fictional Open Web and CTV/FAST logs that exercise
every report section: floor rejections, floor-pegged bid shading by
first-price DSP seats, the same seats clearing at different prices across SSPs,
SSP timeouts, PMP deals blocked by open-auction floors, direct and PG
inventory, null floors, a mid-period floor change, post-auction losses, CTV pod
duration and competitive-separation blocks, SSAI stitch failures, coarse GAM
price granularity (truncation), gross-reporting SSPs, an SSP missing from the
fee schedule, and an ad-server revenue export with a small variance.

Two layouts are available:

* ``canonical``: ``auctions`` / ``bids`` / ``impressions`` / ``bid_requests`` tables
  ready for the ``canonical`` adapter.
* ``native``: vendor-style raw logs (Prebid analytics events + GAM Data Transfer
  for ``open-web``; a single SpringServe-style log for ``ctv``) that exercise the
  ``prebid-gam`` and ``ctv`` adapters.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import random
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, Literal

import duckdb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotan_audit.context import ExecutionContext, resolve_context
from kotan_audit.errors import ConfigurationError
from kotan_audit.inputs import AuditInputs
from kotan_audit.schema import AUCTIONS, BID_REQUESTS, BIDS, IMPRESSIONS, TableSpec
from kotan_audit.services import AuditServices
from kotan_audit.synthetic import _world as w
from kotan_audit.synthetic._model import SimAuction, SimBid, Simulation, simulate

__all__ = ["SyntheticConfig", "SyntheticDataset", "generate_sample"]

InventoryScope = Literal["open-web", "ctv", "hybrid"]
Layout = Literal["canonical", "native"]
OutputFormat = Literal["parquet", "csv", "jsonl"]

_EXT = {"parquet": ".parquet", "csv": ".csv", "jsonl": ".jsonl"}
_ADAPTER = {
    ("canonical", "open-web"): "canonical",
    ("canonical", "ctv"): "canonical",
    ("canonical", "hybrid"): "canonical",
    ("native", "open-web"): "prebid-gam",
    ("native", "ctv"): "ctv",
}


class SyntheticConfig(BaseModel):
    """Parameters for :func:`generate_sample`. The same config always yields the same data."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    inventory: InventoryScope = "hybrid"
    days: int = Field(default=30, ge=1, le=366)
    seed: int = 42
    start_date: dt.date = dt.date(2026, 9, 1)
    web_auctions_per_day: int = Field(default=1200, ge=1)
    ctv_pods_per_day: int = Field(default=200, ge=1)
    gap_days: tuple[int, ...] = Field(
        default=(), description="Zero-based day indexes with no log data (to test gap checks)."
    )
    file_format: OutputFormat = "parquet"
    layout: Layout = "canonical"

    @model_validator(mode="after")
    def _check(self) -> SyntheticConfig:
        if any(d < 0 or d >= self.days for d in self.gap_days):
            raise ValueError("gap_days must be within [0, days)")
        if len(set(self.gap_days)) >= self.days:
            raise ValueError("gap_days cannot cover every day")
        if self.layout == "native" and self.inventory == "hybrid":
            raise ValueError(
                "native layout supports 'open-web' (prebid-gam) or 'ctv'; use the canonical "
                "layout for hybrid inventory"
            )
        return self


class SyntheticDataset(BaseModel):
    """Description of a generated dataset; also written as ``manifest.json``."""

    model_config = ConfigDict(frozen=True)

    output_dir: str
    config: SyntheticConfig
    adapter: str
    files: dict[str, str]
    ssp_fees: str
    reported_revenue: str
    row_counts: dict[str, int]

    def to_inputs(self) -> AuditInputs:
        """``AuditInputs`` that audit this dataset with the matching adapter."""
        return AuditInputs.model_validate(
            {
                "adapter": self.adapter,
                "ssp_fees": self.ssp_fees,
                "reported_revenue": self.reported_revenue,
                **self.files,
            }
        )


# ---------------------------------------------------------------------------
# File writing
# ---------------------------------------------------------------------------
Columns = Sequence[tuple[str, str]]


def _fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dt.datetime):
        return value.isoformat(sep=" ", timespec="milliseconds")
    if isinstance(value, float):
        return repr(round(value, 8))
    return str(value)


def _write(path: Path, columns: Columns, rows: Iterable[Sequence[Any]], fmt: OutputFormat) -> int:
    """Write rows with explicit column types; returns the row count."""
    tmp = path.with_name(f".{path.name}.tmp.csv")
    count = 0
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow([c for c, _ in columns])
        for row in rows:
            writer.writerow([_fmt(v) for v in row])
            count += 1
    if fmt == "csv":
        tmp.replace(path)
        return count
    spec = ", ".join(f"'{name}': '{typ}'" for name, typ in columns)
    target = str(path).replace("'", "''")
    source = str(tmp).replace("'", "''")
    out_fmt = "parquet" if fmt == "parquet" else "json"
    con = duckdb.connect()
    try:
        con.execute("SET TimeZone = 'UTC'")
        con.execute(
            f"COPY (SELECT * FROM read_csv('{source}', header = true, auto_detect = false, "
            f"nullstr = '', columns = {{{spec}}})) TO '{target}' (FORMAT {out_fmt})"
        )
    finally:
        con.close()
        tmp.unlink(missing_ok=True)
    return count


def _cols(spec: TableSpec) -> Columns:
    return [(c.name, c.sql_type) for c in spec.columns]


# ---------------------------------------------------------------------------
# Canonical layout
# ---------------------------------------------------------------------------
def _net_column(b: SimBid) -> float | None:
    return None if b.is_gross else b.raw


def _canonical_auctions(sim: Simulation) -> Iterator[tuple[Any, ...]]:
    for a in sim.auctions:
        yield (
            a.auction_id,
            a.ts,
            a.inventory_type,
            a.property_id,
            a.placement_id,
            a.device_type,
            a.geo_country,
            a.floor,
            "USD",
            a.floor_rule_id,
            a.deal_type,
            a.deal_id,
            a.pod_id,
            a.slot_position,
            a.pod_seconds,
        )


def _canonical_bids(sim: Simulation) -> Iterator[tuple[Any, ...]]:
    for a in sim.auctions:
        for b in a.bids:
            yield (
                b.bid_id,
                a.auction_id,
                b.ssp,
                b.seat,
                b.status,
                b.raw,
                b.is_gross,
                _net_column(b),
                b.latency_ms,
                b.duration,
                b.adomain,
            )


def _canonical_impressions(sim: Simulation) -> Iterator[tuple[Any, ...]]:
    for a in sim.auctions:
        i = a.impression
        assert i is not None
        yield (
            a.auction_id,
            i.winning_ssp,
            i.clearing,
            i.rendered,
            i.gam_line_item_cpm,
            i.is_gross_clearing,
        )


def _canonical_requests(sim: Simulation) -> Iterator[tuple[Any, ...]]:
    for a in sim.auctions:
        for ssp in a.requests:
            yield (a.auction_id, ssp)


# ---------------------------------------------------------------------------
# Native layouts
# ---------------------------------------------------------------------------
PREBID_COLUMNS: Columns = [
    ("eventType", "VARCHAR"), ("auctionId", "VARCHAR"), ("timestamp", "BIGINT"),
    ("adUnitCode", "VARCHAR"), ("domain", "VARCHAR"), ("deviceType", "VARCHAR"),
    ("country", "VARCHAR"), ("floorValue", "DOUBLE"), ("floorCurrency", "VARCHAR"),
    ("floorRule", "VARCHAR"), ("dealType", "VARCHAR"), ("dealId", "VARCHAR"),
    ("bidder", "VARCHAR"), ("bidId", "VARCHAR"), ("cpm", "DOUBLE"), ("netRevenue", "BOOLEAN"),
    ("buyerId", "VARCHAR"), ("advertiserDomain", "VARCHAR"), ("timeToRespond", "BIGINT"),
    ("rejectionReason", "VARCHAR"),
]  # fmt: skip
GAM_COLUMNS: Columns = [
    ("Time", "VARCHAR"), ("CustomTargeting", "VARCHAR"), ("LineItemId", "VARCHAR"),
    ("Product", "VARCHAR"), ("EstimatedBackfillRevenue", "DOUBLE"), ("Rate", "DOUBLE"),
]  # fmt: skip
CTV_COLUMNS: Columns = [
    ("request_id", "VARCHAR"), ("timestamp", "VARCHAR"), ("channel", "VARCHAR"),
    ("supply_tag_id", "VARCHAR"), ("device_type", "VARCHAR"), ("country", "VARCHAR"),
    ("pod_id", "VARCHAR"), ("pod_position", "BIGINT"), ("pod_duration", "BIGINT"),
    ("floor_cpm", "DOUBLE"), ("floor_currency", "VARCHAR"), ("floor_rule_id", "VARCHAR"),
    ("deal_type", "VARCHAR"), ("deal_id", "VARCHAR"), ("bid_id", "VARCHAR"),
    ("demand_partner", "VARCHAR"), ("buyer_seat", "VARCHAR"), ("bid_cpm", "DOUBLE"),
    ("is_gross", "BOOLEAN"), ("outcome", "VARCHAR"), ("creative_duration", "BIGINT"),
    ("adomain", "VARCHAR"), ("latency_ms", "BIGINT"), ("is_stitched", "BOOLEAN"),
    ("clearing_cpm", "DOUBLE"),
]  # fmt: skip

_PREBID_REJECTION = {
    "REJECTED_FLOOR": "Bid does not meet price floor",
    "REJECTED_CREATIVE": "Invalid creative or unapproved advertiser domain",
}
_CTV_OUTCOME = {
    "VALID_WIN": "won",
    "VALID_LOSS": "lost",
    "REJECTED_FLOOR": "below_floor",
    "REJECTED_POD_DURATION": "pod_duration_exceeded",
    "REJECTED_DEDUP": "competitive_separation",
    "REJECTED_CREATIVE": "creative_rejected",
    "TIMEOUT": "timeout",
}


_EPOCH = dt.datetime(1970, 1, 1)


def _epoch_ms(ts: dt.datetime) -> int:
    return (ts - _EPOCH) // dt.timedelta(milliseconds=1)  # exact integer arithmetic


def _prebid_events(sim: Simulation) -> Iterator[tuple[Any, ...]]:
    for a in sim.auctions:
        t0 = _epoch_ms(a.ts)
        ctx = (
            a.placement_id,
            a.property_id,
            a.device_type,
            a.geo_country,
            a.floor,
            "USD",
            a.floor_rule_id,
            a.deal_type,
            a.deal_id,
        )

        def row(
            event: str,
            t: int,
            bidder: str | None = None,
            bid: SimBid | None = None,
            reason: str | None = None,
            ctx: tuple[Any, ...] = ctx,
            auction: SimAuction = a,
        ) -> tuple[Any, ...]:
            cpm = bid.raw if bid is not None and bid.status != "TIMEOUT" else None
            return (
                event,
                auction.auction_id,
                t,
                *ctx,
                bidder,
                bid.bid_id if bid else None,
                cpm,
                (not bid.is_gross) if bid else None,
                bid.seat if bid and bid.status != "TIMEOUT" else None,
                bid.adomain if bid else None,
                bid.latency_ms if bid else None,
                reason,
            )

        yield row("auctionInit", t0)
        for ssp in a.requests:
            yield row("bidRequested", t0 + 5, ssp)
        winner: SimBid | None = None
        for b in a.bids:
            t = t0 + b.latency_ms
            if b.status == "TIMEOUT":
                yield row("bidTimeout", t, b.ssp, b)
            elif b.status in _PREBID_REJECTION:
                yield row("bidRejected", t, b.ssp, b, _PREBID_REJECTION[b.status])
            else:
                yield row("bidResponse", t, b.ssp, b)
                if b.status == "VALID_WIN":
                    winner = b
        if winner is not None:
            yield row("setTargeting", t0 + w.TIMEOUT_MS + 10, winner.ssp, winner)
            if a.impression is not None and a.impression.rendered:
                yield row("bidWon", t0 + w.TIMEOUT_MS + 400, winner.ssp, winner)


def _gam_rows(sim: Simulation) -> Iterator[tuple[Any, ...]]:
    for a in sim.auctions:
        i = a.impression
        if i is None or not i.rendered:
            continue
        time = (a.ts + dt.timedelta(seconds=1)).strftime("%Y-%m-%d-%H:%M:%S")
        if i.winner_bid_id is not None:
            targeting = (
                f"hb_auction_id={a.auction_id};hb_bidder={i.winning_ssp};"
                f"hb_pb={i.gam_line_item_cpm:.2f};hb_adid={i.winner_bid_id}"
            )
            yield (time, targeting, f"li-hb-{i.gam_line_item_cpm:.2f}", "Ad Server", 0.0, None)
        elif i.winning_ssp == "google_adx":
            yield (
                time,
                f"hb_auction_id={a.auction_id}",
                "li-adx",
                "Ad Exchange",
                i.clearing / 1000.0,
                None,
            )
        else:
            yield (
                time,
                f"hb_auction_id={a.auction_id}",
                "li-direct-sponsorship",
                "Ad Server",
                0.0,
                i.clearing,
            )


def _ctv_rows(sim: Simulation) -> Iterator[tuple[Any, ...]]:
    for a in sim.auctions:
        i = a.impression
        assert i is not None
        ts = a.ts.isoformat(timespec="milliseconds") + "Z"
        ctx = (
            a.auction_id,
            ts,
            a.property_id,
            a.placement_id,
            a.device_type,
            a.geo_country,
            a.pod_id,
            a.slot_position,
            a.pod_seconds,
            a.floor,
            "USD",
            a.floor_rule_id,
            a.deal_type,
            a.deal_id,
        )
        by_ssp = {b.ssp: b for b in a.bids}
        for ssp in a.requests:
            b = by_ssp.get(ssp)
            if b is None:
                yield (
                    *ctx,
                    None,
                    ssp,
                    None,
                    None,
                    None,
                    "no_bid",
                    None,
                    None,
                    None,
                    i.rendered,
                    i.clearing,
                )
                continue
            timeout = b.status == "TIMEOUT"
            yield (
                *ctx,
                b.bid_id,
                ssp,
                None if timeout else b.seat,
                None if timeout else b.raw,
                b.is_gross,
                _CTV_OUTCOME[b.status],
                b.duration,
                b.adomain,
                b.latency_ms,
                i.rendered,
                i.clearing,
            )


# ---------------------------------------------------------------------------
# Reference files
# ---------------------------------------------------------------------------
def _write_ssp_fees(path: Path, inventory: str) -> None:
    used = {p.name for p in (w.WEB_SSPS if inventory != "ctv" else ())}
    used |= {p.name for p in (w.CTV_SSPS if inventory != "open-web" else ())}
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["ssp_name", "rev_share_pct", "reports_gross"])
        for ssp in sorted(used):
            if ssp in w.SSP_FEES:
                fee, gross = w.SSP_FEES[ssp]
                writer.writerow([ssp, fee, "true" if gross else "false"])


def _write_reported_revenue(path: Path, sim: Simulation, seed: int) -> None:
    daily: dict[dt.date, float] = defaultdict(float)
    for a in sim.auctions:
        if a.impression is not None:
            daily[a.ts.date()] += a.impression.net_revenue_usd
    observed = [daily[d] for d in sim.days if d not in sim.gap_days]
    mean = sum(observed) / len(observed) if observed else 0.0
    noise = random.Random(seed + 1)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["date", "reported_net_revenue_usd"])
        for d in sim.days:
            # The ad server UI still reports revenue on days missing from the logs.
            base = mean if d in sim.gap_days else daily[d]
            writer.writerow([d.isoformat(), f"{base * (1 + noise.uniform(-0.015, 0.02)):.2f}"])


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def generate_sample(
    output_dir: str | Path,
    config: SyntheticConfig | None = None,
    *,
    context: ExecutionContext | None = None,
    services: AuditServices | None = None,
) -> SyntheticDataset:
    """Generate a deterministic synthetic dataset into ``output_dir``.

    Existing files with the same names are overwritten. Returns a
    :class:`SyntheticDataset` whose :meth:`~SyntheticDataset.to_inputs` feeds
    straight into ingestion and the audit.
    """
    cfg = config or SyntheticConfig()
    ctx = resolve_context(context)
    svc = services if services is not None else AuditServices.create()
    svc.auth.authorize(ctx, "sample.generate", cfg.inventory)
    out = Path(svc.storage.local_path(ctx, str(output_dir)))
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigurationError(f"cannot create output directory {out}: {exc}") from exc

    with svc.span(
        ctx, "sample.generate", inventory=cfg.inventory, layout=cfg.layout, days=cfg.days
    ) as attrs:
        sim = simulate(
            inventory=cfg.inventory,
            days=cfg.days,
            seed=cfg.seed,
            start_date=cfg.start_date,
            web_auctions_per_day=cfg.web_auctions_per_day,
            ctv_pods_per_day=cfg.ctv_pods_per_day,
            gap_days=cfg.gap_days,
        )
        files: dict[str, str] = {}
        counts: dict[str, int] = {}

        def emit(
            role: str,
            name: str,
            columns: Columns,
            rows: Iterable[Sequence[Any]],
            fmt: OutputFormat = cfg.file_format,
        ) -> None:
            path = out / (name + _EXT[fmt])
            counts[role] = _write(path, columns, rows, fmt)
            files[role] = str(path)

        if cfg.layout == "canonical":
            emit("auctions", "auctions", _cols(AUCTIONS), _canonical_auctions(sim))
            emit("bids", "bids", _cols(BIDS), _canonical_bids(sim))
            emit("impressions", "impressions", _cols(IMPRESSIONS), _canonical_impressions(sim))
            emit("bid_requests", "bid_requests", _cols(BID_REQUESTS), _canonical_requests(sim))
        elif cfg.inventory == "open-web":
            emit("prebid", "prebid_events", PREBID_COLUMNS, _prebid_events(sim))
            emit("gam", "gam_network_impressions", GAM_COLUMNS, _gam_rows(sim), "csv")
        else:
            emit("ctv_log", "ctv_auction_log", CTV_COLUMNS, _ctv_rows(sim))

        fees = out / "ssp_fees.csv"
        _write_ssp_fees(fees, cfg.inventory)
        revenue = out / "reported_revenue.csv"
        _write_reported_revenue(revenue, sim, cfg.seed)

        dataset = SyntheticDataset(
            output_dir=str(out),
            config=cfg,
            adapter=_ADAPTER[(cfg.layout, cfg.inventory)],
            files=files,
            ssp_fees=str(fees),
            reported_revenue=str(revenue),
            row_counts=counts,
        )
        (out / "manifest.json").write_text(
            json.dumps(dataset.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8"
        )
        attrs.update({f"rows.{k}": v for k, v in counts.items()})
    return dataset
