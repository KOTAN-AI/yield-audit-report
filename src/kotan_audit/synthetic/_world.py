"""Static parameters of the synthetic advertising world.

Every value here is fictional. Domains use the reserved ``example`` TLDs.
"""

from __future__ import annotations

from dataclasses import dataclass

# ssp -> (rev_share_pct, reports_gross). "sovrn" bids on Open Web but is deliberately
# absent from the fee schedule so audits exercise the default rev-share assumption.
SSP_FEES: dict[str, tuple[float, bool]] = {
    "magnite": (0.15, True),
    "pubmatic": (0.12, False),
    "index": (0.10, False),
    "openx": (0.18, True),
    "freewheel": (0.20, False),
}
UNLISTED_SSP_DEFAULT_FEE = 0.15


@dataclass(frozen=True, slots=True)
class SspProfile:
    name: str
    bid_prob: float
    timeout_prob: float
    latency_median_ms: float


WEB_SSPS: tuple[SspProfile, ...] = (
    SspProfile("magnite", 0.80, 0.03, 220),
    SspProfile("pubmatic", 0.75, 0.04, 260),
    SspProfile("index", 0.70, 0.02, 180),
    SspProfile("openx", 0.60, 0.12, 420),
    SspProfile("sovrn", 0.45, 0.06, 300),
)
CTV_SSPS: tuple[SspProfile, ...] = (
    SspProfile("magnite", 0.85, 0.03, 350),
    SspProfile("pubmatic", 0.70, 0.05, 400),
    SspProfile("freewheel", 0.80, 0.02, 300),
    SspProfile("index", 0.55, 0.08, 500),
)
TIMEOUT_MS = 1000


@dataclass(frozen=True, slots=True)
class Seat:
    seat_id: str
    value_mult: float
    shades: bool  # first-price bid shading toward predictable floors
    weight: float
    advertisers: tuple[str, ...]


SEATS: tuple[Seat, ...] = (
    Seat("ttd-1001", 1.10, True, 0.26, ("autobrand.example", "telco.example", "retail.example")),
    Seat("dv360-2002", 1.05, True, 0.22, ("cpg.example", "autobrand.example", "travel.example")),
    Seat("amazon-3003", 1.00, False, 0.18, ("retail.example", "streaming.example")),
    Seat("xandr-4004", 0.95, False, 0.14, ("finance.example", "telco.example")),
    Seat("yahoo-5005", 0.90, True, 0.12, ("insurance.example", "cpg.example")),
    Seat("criteo-6006", 0.85, False, 0.08, ("retail.example", "fashion.example")),
)


@dataclass(frozen=True, slots=True)
class Placement:
    property_id: str
    placement_id: str
    base_cpm: float  # Open Web: CPM. CTV: 30-second-equivalent CPM.
    weight: float


WEB_PLACEMENTS: tuple[Placement, ...] = (
    Placement("news.example.com", "news_leaderboard_atf", 2.40, 0.30),
    Placement("news.example.com", "news_mpu_mid", 1.60, 0.25),
    Placement("sports.example.com", "sports_video_instream", 9.50, 0.10),
    Placement("sports.example.com", "sports_sticky_footer", 0.90, 0.20),
    Placement("recipes.example.org", "recipes_native_feed", 1.20, 0.15),
)
CTV_PLACEMENTS: tuple[Placement, ...] = (
    Placement("fast.news247.example", "news247_midroll", 22.0, 0.35),
    Placement("fast.classicmovies.example", "movies_midroll", 18.0, 0.30),
    Placement("fast.classicmovies.example", "movies_preroll", 26.0, 0.15),
    Placement("com.example.streamer", "streamer_midroll", 30.0, 0.20),
)

# (name, value multiplier, traffic weight)
WEB_DEVICES: tuple[tuple[str, float, float], ...] = (
    ("desktop", 1.00, 0.35),
    ("mobile", 0.75, 0.55),
    ("tablet", 0.85, 0.10),
)
CTV_DEVICES: tuple[tuple[str, float, float], ...] = (("ctv", 1.00, 1.0),)
WEB_GEOS: tuple[tuple[str, float, float], ...] = (
    ("US", 1.00, 0.60),
    ("GB", 0.80, 0.15),
    ("CA", 0.85, 0.10),
    ("DE", 0.70, 0.15),
)
CTV_GEOS: tuple[tuple[str, float, float], ...] = (
    ("US", 1.00, 0.80),
    ("CA", 0.85, 0.10),
    ("GB", 0.80, 0.10),
)

# Prebid price granularity per property: "dense" (Prebid default) or "low" ($0.50
# buckets, capped at $5) which truncates winning bids materially.
COARSE_GRANULARITY_PROPERTIES: frozenset[str] = frozenset({"sports.example.com"})

POD_SECONDS: tuple[int, ...] = (60, 90, 120, 120, 150)
CREATIVE_DURATIONS: tuple[tuple[int, float], ...] = ((15, 0.30), (30, 0.55), (60, 0.15))

# Hourly (UTC) demand multiplier and traffic weight. Evening peak, overnight trough.
HOUR_DEMAND: tuple[float, ...] = (
    0.70, 0.65, 0.62, 0.60, 0.62, 0.68, 0.78, 0.88, 0.95, 0.98, 1.00, 1.02,
    1.03, 1.02, 1.00, 1.00, 1.05, 1.12, 1.22, 1.28, 1.30, 1.25, 1.05, 0.85,
)  # fmt: skip
HOUR_TRAFFIC: tuple[float, ...] = (
    0.35, 0.25, 0.20, 0.18, 0.20, 0.30, 0.55, 0.80, 0.95, 1.00, 1.00, 1.00,
    1.05, 1.00, 0.95, 0.95, 1.00, 1.10, 1.30, 1.45, 1.50, 1.40, 1.00, 0.60,
)  # fmt: skip

# Deal mix (probabilities); remainder is OPEN.
WEB_DEAL_MIX: tuple[tuple[str, float], ...] = (("DIRECT", 0.04), ("PG", 0.03), ("PMP", 0.08))
CTV_DEAL_MIX: tuple[tuple[str, float], ...] = (("PMP", 0.10),)

NULL_FLOOR_RATE_WEB = 0.02
NULL_FLOOR_RATE_CTV = 0.01
CREATIVE_REJECT_RATE = 0.015
POST_AUCTION_LOSS_RATE = 0.04
STITCH_FAILURE_RATE = 0.05
ADX_BACKFILL_RATE = 0.35
FLOOR_CHANGE_SHARE = 0.40  # share of segments whose floor is raised mid-period
FLOOR_CHANGE_FACTOR = 1.10
