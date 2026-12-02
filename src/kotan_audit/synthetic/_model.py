"""In-memory simulation of auctions, bids, and ad-server outcomes.

The simulation is fully determined by ``SyntheticConfig.seed``. It uses only
lists and dicts with explicit ordering (never ``set`` iteration) so the same
seed yields byte-identical output on every platform and Python version.
"""

from __future__ import annotations

import datetime as dt
import math
import random
from dataclasses import dataclass, field

from kotan_audit.synthetic import _world as w

__all__ = ["SimAuction", "SimBid", "SimImpression", "Simulation", "simulate"]


@dataclass(slots=True)
class SimBid:
    bid_id: str
    ssp: str
    seat: str
    status: str
    net: float  # true net CPM (per spot for CTV)
    raw: float  # CPM as logged by the SSP (gross for gross-reporting SSPs)
    is_gross: bool
    latency_ms: int
    duration: int | None = None
    adomain: str | None = None

    @property
    def ecpm30(self) -> float:
        return self.net / self.duration * 30.0 if self.duration else self.net


@dataclass(slots=True)
class SimImpression:
    winning_ssp: str
    clearing: float  # as recorded by the ad server (may be gross, see is_gross_clearing)
    rendered: bool
    gam_line_item_cpm: float | None = None
    is_gross_clearing: bool = False
    net_revenue_usd: float = 0.0  # ground truth net revenue for reported_revenue
    winner_bid_id: str | None = None


@dataclass(slots=True)
class SimAuction:
    auction_id: str
    ts: dt.datetime
    inventory_type: str
    property_id: str
    placement_id: str
    device_type: str
    geo_country: str
    floor: float | None
    floor_rule_id: str | None
    deal_type: str
    deal_id: str | None
    pod_id: str | None = None
    slot_position: int | None = None
    pod_seconds: int | None = None
    requests: list[str] = field(default_factory=list)
    bids: list[SimBid] = field(default_factory=list)
    impression: SimImpression | None = None


@dataclass(slots=True)
class Simulation:
    auctions: list[SimAuction]
    days: list[dt.date]
    gap_days: list[dt.date]


def _weighted(rng: random.Random, items: list[tuple[str, float, float]]) -> tuple[str, float]:
    name, mult, _ = rng.choices(items, weights=[i[2] for i in items])[0]
    return name, mult


def _fee(ssp: str) -> tuple[float, bool]:
    return w.SSP_FEES.get(ssp, (w.UNLISTED_SSP_DEFAULT_FEE, False))


def _gross_up(net: float, ssp: str) -> tuple[float, bool]:
    fee, gross = _fee(ssp)
    return (round(net / (1.0 - fee), 4) if gross else net), gross


def _shade(rng: random.Random, value: float, floor: float | None) -> float:
    """First-price shading: bid just enough to clear a predictable floor."""
    shaded = value * 0.82
    if floor is not None and value >= floor * 1.03 and shaded < floor * 1.05:
        return floor * (1.0 + rng.uniform(0.0, 0.02))
    return shaded


def _line_item_bucket(cpm: float, coarse: bool) -> float:
    if coarse:
        inc, cap = 0.50, 5.0
    elif cpm < 3:
        inc, cap = 0.01, 20.0
    elif cpm < 8:
        inc, cap = 0.05, 20.0
    else:
        inc, cap = 0.50, 20.0
    return round(min(cap, math.floor(cpm / inc + 1e-9) * inc), 2)


class _World:
    def __init__(self, rng: random.Random, days: int) -> None:
        self.rng = rng
        self.change_day = days // 2
        seats = list(w.SEATS)
        ssps = sorted({p.name for p in w.WEB_SSPS + w.CTV_SSPS})
        # Supply-path pricing differences: the same seat clears differently per SSP.
        self.path_mult = {(s.seat_id, ssp): rng.uniform(0.85, 1.15) for s in seats for ssp in ssps}
        self.floors: dict[tuple[str, str, str], tuple[float, float | None]] = {}

    def floor_for(
        self,
        placement: w.Placement,
        device: tuple[str, float],
        geo: tuple[str, float],
        day_idx: int,
        ratio: tuple[float, float] = (0.70, 1.20),
    ) -> tuple[float, str]:
        key = (placement.placement_id, device[0], geo[0])
        if key not in self.floors:
            base = placement.base_cpm * device[1] * geo[1]
            floor = round(base * self.rng.uniform(*ratio), 2)
            raised = (
                round(floor * w.FLOOR_CHANGE_FACTOR, 2)
                if self.rng.random() < w.FLOOR_CHANGE_SHARE
                else None
            )
            self.floors[key] = (floor, raised)
        floor, raised = self.floors[key]
        prefix = f"fr-{key[0]}-{key[1]}-{key[2]}"
        if raised is not None and day_idx >= self.change_day:
            return raised, f"{prefix}-v2"
        return floor, f"{prefix}-v1"

    def pick_seat(self) -> w.Seat:
        return self.rng.choices(w.SEATS, weights=[s.weight for s in w.SEATS])[0]

    def latency(self, profile: w.SspProfile) -> int:
        return min(
            w.TIMEOUT_MS - 1,
            int(self.rng.lognormvariate(math.log(profile.latency_median_ms), 0.35)),
        )

    def timestamp(self, day: dt.date) -> tuple[dt.datetime, int]:
        hour = self.rng.choices(range(24), weights=w.HOUR_TRAFFIC)[0]
        ms = self.rng.randrange(3_600_000)
        ts = dt.datetime(day.year, day.month, day.day, hour) + dt.timedelta(milliseconds=ms)
        return ts, hour


def _choose_deal(rng: random.Random, mix: tuple[tuple[str, float], ...]) -> str:
    r = rng.random()
    acc = 0.0
    for name, p in mix:
        acc += p
        if r < acc:
            return name
    return "OPEN"


def _settle_winner(bids: list[SimBid], key: str = "net") -> SimBid | None:
    valid = [b for b in bids if b.status == "VALID"]
    if not valid:
        return None
    best = max(valid, key=lambda b: (b.ecpm30 if key == "ecpm30" else b.net, b.bid_id))
    for b in valid:
        b.status = "VALID_WIN" if b is best else "VALID_LOSS"
    return best


def _web_auction(world: _World, day: dt.date, day_idx: int, seq: int) -> SimAuction:
    rng = world.rng
    placement = rng.choices(w.WEB_PLACEMENTS, weights=[p.weight for p in w.WEB_PLACEMENTS])[0]
    device = _weighted(rng, list(w.WEB_DEVICES))
    geo = _weighted(rng, list(w.WEB_GEOS))
    ts, hour = world.timestamp(day)
    floor, rule = world.floor_for(placement, device, geo, day_idx)
    deal_type = _choose_deal(rng, w.WEB_DEAL_MIX)
    demand = placement.base_cpm * device[1] * geo[1] * w.HOUR_DEMAND[hour]
    floor_value: float | None = floor
    rule_value: str | None = rule
    if deal_type in ("OPEN", "PMP") and rng.random() < w.NULL_FLOOR_RATE_WEB:
        floor_value, rule_value = None, None
    auction = SimAuction(
        auction_id=f"web-{day_idx + 1:03d}-{seq:06d}",
        ts=ts,
        inventory_type="OPEN_WEB",
        property_id=placement.property_id,
        placement_id=placement.placement_id,
        device_type=device[0],
        geo_country=geo[0],
        floor=floor_value,
        floor_rule_id=rule_value,
        deal_type=deal_type,
        deal_id=None,
    )
    coarse = placement.property_id in w.COARSE_GRANULARITY_PROPERTIES

    if deal_type == "DIRECT":
        clearing = round(demand * 1.4, 4)
        auction.impression = SimImpression(
            "direct", clearing, True, net_revenue_usd=clearing / 1000.0
        )
        return auction

    if deal_type == "PG":
        auction.deal_id = "pg-autobrand-q4"
        net = round(demand * 1.2, 4)
        raw, gross = _gross_up(net, "magnite")
        bid = SimBid(
            f"{auction.auction_id}-magnite",
            "magnite",
            "amazon-3003",
            "VALID_WIN",
            net,
            raw,
            gross,
            world.latency(w.WEB_SSPS[0]),
            adomain="retail.example",
        )
        auction.requests.append("magnite")
        auction.bids.append(bid)
        auction.impression = SimImpression(
            "magnite",
            raw,
            True,
            _line_item_bucket(raw, coarse),
            gross,
            net / 1000.0,
            bid.bid_id,
        )
        return auction

    deal_seat: w.Seat | None = None
    deal_price = 0.0
    if deal_type == "PMP":
        deal_seat = world.pick_seat()
        auction.deal_id = f"pmp-{deal_seat.seat_id}"
        deal_price = floor * rng.uniform(0.70, 1.10)

    for profile in w.WEB_SSPS:
        auction.requests.append(profile.name)
        r = rng.random()
        bid_id = f"{auction.auction_id}-{profile.name}"
        if r < profile.timeout_prob:
            _, gross = _fee(profile.name)
            auction.bids.append(
                SimBid(
                    bid_id,
                    profile.name,
                    "unknown",
                    "TIMEOUT",
                    0.0,
                    0.0,
                    gross,
                    w.TIMEOUT_MS + rng.randrange(400),
                )
            )
            continue
        if r < profile.timeout_prob + (1.0 - profile.bid_prob):
            continue  # no bid
        if deal_seat is not None:
            seat, value = deal_seat, deal_price
            deal_seat = None  # the deal seat responds through the first SSP that bids
            net = value
        else:
            seat = world.pick_seat()
            value = (
                demand
                * seat.value_mult
                * world.path_mult[(seat.seat_id, profile.name)]
                * rng.lognormvariate(0.0, 0.35)
            )
            net = (
                _shade(rng, value, floor_value) if seat.shades else value * rng.uniform(0.88, 0.98)
            )
        net = round(net, 4)
        raw, gross = _gross_up(net, profile.name)
        if floor_value is not None and net < floor_value:
            status = "REJECTED_FLOOR"
        elif rng.random() < w.CREATIVE_REJECT_RATE:
            status = "REJECTED_CREATIVE"
        else:
            status = "VALID"
        auction.bids.append(
            SimBid(
                bid_id,
                profile.name,
                seat.seat_id,
                status,
                net,
                raw,
                gross,
                world.latency(profile),
                adomain=rng.choice(seat.advertisers),
            )
        )

    winner = _settle_winner(auction.bids)
    if winner is not None:
        if rng.random() >= w.POST_AUCTION_LOSS_RATE:
            auction.impression = SimImpression(
                winner.ssp,
                winner.raw,
                True,
                _line_item_bucket(winner.raw, coarse),
                winner.is_gross,
                winner.net / 1000.0,
                winner.bid_id,
            )
        else:
            auction.impression = SimImpression(winner.ssp, 0.0, False, winner_bid_id=winner.bid_id)
    elif rng.random() < w.ADX_BACKFILL_RATE:
        clearing = round(demand * rng.uniform(0.25, 0.70), 4)
        auction.impression = SimImpression(
            "google_adx", clearing, True, net_revenue_usd=clearing / 1000.0
        )
    else:
        auction.impression = SimImpression("unfilled", 0.0, False)
    return auction


_DURATIONS = [d for d, _ in w.CREATIVE_DURATIONS]
_DURATION_WEIGHTS = [p for _, p in w.CREATIVE_DURATIONS]


def _ctv_pod(world: _World, day: dt.date, day_idx: int, seq: int) -> list[SimAuction]:
    rng = world.rng
    placement = rng.choices(w.CTV_PLACEMENTS, weights=[p.weight for p in w.CTV_PLACEMENTS])[0]
    device = _weighted(rng, list(w.CTV_DEVICES))
    geo = _weighted(rng, list(w.CTV_GEOS))
    ts, hour = world.timestamp(day)
    floor, rule = world.floor_for(placement, device, geo, day_idx, ratio=(0.60, 1.00))
    pod_seconds = rng.choice(w.POD_SECONDS)
    n_slots = pod_seconds // 30
    deal_type = _choose_deal(rng, w.CTV_DEAL_MIX)
    floor_value: float | None = floor
    rule_value: str | None = rule
    if rng.random() < w.NULL_FLOOR_RATE_CTV:
        floor_value, rule_value = None, None
    pod_id = f"pod-{day_idx + 1:03d}-{seq:05d}"
    deal_seat = world.pick_seat() if deal_type == "PMP" else None
    remaining = pod_seconds
    used_adomains: list[str] = []
    slots: list[SimAuction] = []

    for pos in range(1, n_slots + 1):
        slot_mult = 1.20 if pos == 1 else (0.85 if pos == n_slots else 1.0)
        demand = placement.base_cpm * geo[1] * w.HOUR_DEMAND[hour] * slot_mult
        auction = SimAuction(
            auction_id=f"ctv-{day_idx + 1:03d}-{seq:05d}-{pos}",
            ts=ts + dt.timedelta(seconds=30 * (pos - 1)),
            inventory_type="CTV_POD",
            property_id=placement.property_id,
            placement_id=placement.placement_id,
            device_type=device[0],
            geo_country=geo[0],
            floor=floor_value,
            floor_rule_id=rule_value,
            deal_type=deal_type,
            deal_id=f"pmp-{deal_seat.seat_id}" if deal_seat else None,
            pod_id=pod_id,
            slot_position=pos,
            pod_seconds=pod_seconds,
        )
        for profile in w.CTV_SSPS:
            auction.requests.append(profile.name)
            r = rng.random()
            bid_id = f"{auction.auction_id}-{profile.name}"
            if r < profile.timeout_prob:
                _, gross = _fee(profile.name)
                auction.bids.append(
                    SimBid(
                        bid_id,
                        profile.name,
                        "unknown",
                        "TIMEOUT",
                        0.0,
                        0.0,
                        gross,
                        w.TIMEOUT_MS + rng.randrange(800),
                    )
                )
                continue
            if r < profile.timeout_prob + (1.0 - profile.bid_prob):
                continue
            duration = rng.choices(_DURATIONS, weights=_DURATION_WEIGHTS)[0]
            if deal_seat is not None and profile.name == "magnite" and floor_value:
                seat = deal_seat
                e30 = floor_value * rng.uniform(0.70, 1.10)
            else:
                seat = world.pick_seat()
                value30 = (
                    demand
                    * seat.value_mult
                    * world.path_mult[(seat.seat_id, profile.name)]
                    * rng.lognormvariate(0.0, 0.30)
                )
                e30 = (
                    _shade(rng, value30, floor_value)
                    if seat.shades
                    else value30 * rng.uniform(0.88, 0.98)
                )
            net = round(e30 * duration / 30.0, 4)
            raw, gross = _gross_up(net, profile.name)
            adomain = rng.choice(seat.advertisers)
            bid = SimBid(
                bid_id,
                profile.name,
                seat.seat_id,
                "VALID",
                net,
                raw,
                gross,
                world.latency(profile),
                duration,
                adomain,
            )
            if duration > remaining:
                bid.status = "REJECTED_POD_DURATION"
            elif adomain in used_adomains:
                bid.status = "REJECTED_DEDUP"
            elif rng.random() < 2 * w.CREATIVE_REJECT_RATE:
                bid.status = "REJECTED_CREATIVE"
            elif floor_value is not None and bid.ecpm30 < floor_value:
                bid.status = "REJECTED_FLOOR"
            auction.bids.append(bid)

        winner = _settle_winner(auction.bids, key="ecpm30")
        if winner is not None and winner.duration is not None:
            used_adomains.append(winner.adomain or "")
            remaining -= winner.duration
            stitched = rng.random() >= w.STITCH_FAILURE_RATE
            clearing = winner.net if stitched else 0.0
            auction.impression = SimImpression(
                winner.ssp,
                clearing,
                stitched,
                net_revenue_usd=clearing / 1000.0,
                winner_bid_id=winner.bid_id,
            )
        else:
            auction.impression = SimImpression("unfilled", 0.0, False)
        slots.append(auction)
    return slots


def simulate(
    *,
    inventory: str,
    days: int,
    seed: int,
    start_date: dt.date,
    web_auctions_per_day: int,
    ctv_pods_per_day: int,
    gap_days: tuple[int, ...],
) -> Simulation:
    rng = random.Random(seed)
    world = _World(rng, days)
    all_days = [start_date + dt.timedelta(days=i) for i in range(days)]
    gaps = [all_days[i] for i in sorted(gap_days)]
    auctions: list[SimAuction] = []
    for day_idx, day in enumerate(all_days):
        if day in gaps:
            continue
        if inventory in ("open-web", "hybrid"):
            for seq in range(web_auctions_per_day):
                auctions.append(_web_auction(world, day, day_idx, seq))
        if inventory in ("ctv", "hybrid"):
            for seq in range(ctv_pods_per_day):
                auctions.extend(_ctv_pod(world, day, day_idx, seq))
    auctions.sort(key=lambda a: (a.ts, a.auction_id))
    return Simulation(auctions=auctions, days=all_days, gap_days=gaps)
