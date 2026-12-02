# Canonical Schema and Input Layouts

<!-- Generated from kotan_audit.schema and the adapter column maps; tests/test_docs.py keeps it in sync. -->

kotan-audit normalizes publisher logs into three canonical tables joined on `auction_id`,
plus an optional `bid_requests` table. CTV/FAST pod slots each carry their own `auction_id`
and are grouped by `pod_id` and `slot_position`. Column names are matched case-insensitively
and the listed aliases are accepted. Files may be Parquet, CSV, or JSONL (a file, a glob, or a
directory).

## `auctions`

Auction and floor context, one row per impression opportunity or CTV pod slot.

| Column | Type | Required | Nullable | Scope | Accepted aliases | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `auction_id` | VARCHAR | Yes | No | all | - | Primary join key. |
| `timestamp_utc` | TIMESTAMP | Yes | No | all | `timestamp`, `event_time`, `ts` | - |
| `inventory_type` | VARCHAR | Yes | No | all | - | One of: `OPEN_WEB`, `CTV_POD`, `HYBRID` |
| `property_id` | VARCHAR | Yes | No | all | `app_bundle`, `domain`, `channel` | - |
| `placement_id` | VARCHAR | Yes | No | all | `ad_unit`, `ad_unit_code` | - |
| `device_type` | VARCHAR | Yes | No | all | `device` | - |
| `geo_country` | VARCHAR | Yes | No | all | `country`, `geo` | - |
| `floor_price_cpm` | DOUBLE | Yes | Yes | all | `floor_cpm`, `floor` | Applied floor. CTV floors are 30-second-equivalent (eCPM30). |
| `floor_currency` | VARCHAR | No | No | all | - | Default when absent: `'USD'` |
| `floor_rule_id` | VARCHAR | No | Yes | all | - | - |
| `deal_type` | VARCHAR | No | No | all | - | One of: `OPEN`, `PMP`, `PG`, `DIRECT`; Default when absent: `'OPEN'` |
| `deal_id` | VARCHAR | No | Yes | all | - | - |
| `pod_id` | VARCHAR | No | Yes | ctv | `break_id` | - |
| `slot_position` | BIGINT | No | Yes | ctv | `pod_position` | - |
| `pod_available_seconds` | BIGINT | No | Yes | ctv | `pod_duration`, `pod_max_duration` | - |

## `bids`

Bid responses, rejections, and timeouts.

| Column | Type | Required | Nullable | Scope | Accepted aliases | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `bid_id` | VARCHAR | Yes | No | all | - | - |
| `auction_id` | VARCHAR | Yes | No | all | - | - |
| `ssp_name` | VARCHAR | Yes | No | all | `bidder`, `demand_partner` | Normalized to lower case |
| `dsp_seat_id` | VARCHAR | Yes | No | all | `buyer_id`, `seat_id`, `buyer_seat` | - |
| `bid_status` | VARCHAR | Yes | No | all | `status` | One of: `VALID_WIN`, `VALID_LOSS`, `REJECTED_FLOOR`, `REJECTED_POD_DURATION`, `REJECTED_DEDUP`, `REJECTED_CREATIVE`, `TIMEOUT` |
| `raw_bid_cpm` | DOUBLE | Yes | No | all | `bid_cpm` | - |
| `is_gross_bid` | BOOLEAN | No | No | all | `is_gross` | Default when absent: `FALSE` |
| `net_bid_cpm` | DOUBLE | No | Yes | all | - | Net CPM; computed from ssp_fees when NULL. |
| `response_latency_ms` | BIGINT | No | Yes | all | `latency_ms` | - |
| `creative_duration_sec` | BIGINT | No | Yes | ctv | `creative_duration` | - |
| `advertiser_domain` | VARCHAR | No | Yes | all | `adomain` | Normalized to lower case |

## `impressions`

Ad server clearing and render/stitch outcome per auction.

| Column | Type | Required | Nullable | Scope | Accepted aliases | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `auction_id` | VARCHAR | Yes | No | all | - | - |
| `winning_ssp` | VARCHAR | Yes | No | all | - | Normalized to lower case |
| `net_clearing_cpm` | DOUBLE | Yes | No | all | `clearing_cpm` | - |
| `is_rendered` | BOOLEAN | Yes | No | all | `is_stitched` | - |
| `gam_line_item_cpm` | DOUBLE | No | Yes | web | - | - |
| `is_gross_clearing` | BOOLEAN | No | No | all | - | Default when absent: `FALSE`; Extension: TRUE when net_clearing_cpm still includes the SSP fee. |

## `bid_requests` (optional)

Optional extension: one row per bid request sent to an SSP, including no-bids.

| Column | Type | Required | Nullable | Scope | Accepted aliases | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `auction_id` | VARCHAR | Yes | No | all | - | - |
| `ssp_name` | VARCHAR | Yes | No | all | `bidder`, `demand_partner` | Normalized to lower case |

## Reference files

| File | Columns | Purpose |
| :--- | :--- | :--- |
| `ssp_fees.csv` | `ssp_name`, `rev_share_pct` (0.15 or 15), `reports_gross` | Gross-to-net normalization: net = raw x (1 - rev_share_pct). |
| `reported_revenue.csv` | `date`, `reported_net_revenue_usd` | Section 9 revenue reconciliation against the ad server UI. |
| FX rates (`--fx-rate EUR=1.08`) | currency code, USD per unit | Converts non-USD floors. USD = 1.0 by default. |

## Prebid + GAM adapter (`--adapter prebid-gam`)

`--prebid`: one row per Prebid analytics event (auctionInit, bidRequested, bidResponse, bidRejected, bidTimeout, setTargeting, bidWon). The auction winner comes from `setTargeting` (or the highest bid when absent).

| Field | Accepted column names | Required |
| :--- | :--- | :--- |
| ev | `eventType`, `event_type`, `event` | Yes |
| auction | `auctionId`, `auction_id` | Yes |
| ts | `timestamp`, `ts`, `time`, `event_time` | Yes |
| ad_unit | `adUnitCode`, `ad_unit_code`, `ad_unit`, `placement_id` | Yes |
| domain | `domain`, `pageDomain`, `page_domain`, `site`, `property_id` | No |
| device | `deviceType`, `device_type`, `device` | No |
| country | `country`, `geo`, `geo_country` | No |
| floor | `floorValue`, `floor_value`, `floor`, `floor_price_cpm` | No |
| floor_currency | `floorCurrency`, `floor_currency` | No |
| floor_rule | `floorRule`, `floorRuleValue`, `floor_rule`, `floor_rule_id` | No |
| deal_type | `dealType`, `deal_type` | No |
| deal_id | `dealId`, `deal_id` | No |
| bidder | `bidder`, `bidderCode`, `bidder_code`, `ssp_name` | Yes |
| bid_id | `bidId`, `requestId`, `adId`, `bid_id` | No |
| cpm | `cpm`, `bid_cpm` | No |
| net_revenue | `netRevenue`, `net_revenue` | No |
| buyer | `buyerId`, `meta.buyerId`, `meta_buyerId`, `buyer_id`, `dsp_seat_id` | No |
| adomain | `advertiserDomain`, `meta.advertiserDomains`, `adomain`, `advertiser_domain` | No |
| latency | `timeToRespond`, `time_to_respond`, `latency_ms`, `response_latency_ms` | No |
| reason | `rejectionReason`, `rejection_reason` | No |
| duration | `creativeDuration`, `creative_duration`, `creative_duration_sec` | No |

## GAM Data Transfer columns (`--gam`)

`--gam`: NetworkImpressions rows. Joined to Prebid via `hb_auction_id` (plus `hb_adunit` when one auction spans several ad units), read from `CustomTargeting` key-values or separate columns. A Prebid winner with no GAM impression is a post-auction loss.

| Field | Accepted column names | Required |
| :--- | :--- | :--- |
| targeting | `CustomTargeting`, `custom_targeting` | No |
| hb_auction_id | `hb_auction_id` | No |
| hb_adunit | `hb_adunit` | No |
| hb_bidder | `hb_bidder` | No |
| hb_pb | `hb_pb` | No |
| hb_adid | `hb_adid` | No |
| ebr | `EstimatedBackfillRevenue`, `estimated_backfill_revenue` | No |
| product | `Product`, `product` | No |
| rate | `Rate`, `LineItemRate`, `line_item_rate` | No |

## CTV/FAST adapter (`--adapter ctv`)

`--ctv-log`: one row per demand response per pod slot (SpringServe / Publica style), slot context repeated on each row. Outcomes such as `won`, `lost`, `below_floor`, `pod_duration_exceeded`, `competitive_separation`, `creative_rejected`, `timeout`, and `no_bid` map to canonical statuses; canonical status names are accepted verbatim.

| Field | Accepted column names | Required |
| :--- | :--- | :--- |
| auction | `request_id`, `auction_id`, `ad_request_id` | Yes |
| ts | `timestamp`, `event_time`, `ts`, `timestamp_utc` | Yes |
| inventory_type | `inventory_type` | No |
| property | `channel`, `app_bundle`, `property_id`, `channel_id` | Yes |
| placement | `supply_tag_id`, `placement_id`, `supply_tag`, `ad_unit` | Yes |
| device | `device_type`, `device` | No |
| country | `country`, `geo_country`, `geo` | No |
| pod_id | `pod_id`, `break_id` | Yes |
| slot | `pod_position`, `slot_position`, `slot` | Yes |
| pod_seconds | `pod_duration`, `pod_available_seconds`, `pod_max_duration` | No |
| floor | `floor_cpm`, `floor_price_cpm`, `floor` | Yes |
| floor_currency | `floor_currency` | No |
| floor_rule | `floor_rule_id`, `floor_rule` | No |
| deal_type | `deal_type` | No |
| deal_id | `deal_id` | No |
| bid_id | `bid_id` | No |
| ssp | `demand_partner`, `ssp_name`, `ssp` | Yes |
| seat | `buyer_seat`, `dsp_seat_id`, `seat_id`, `buyer_id` | No |
| cpm | `bid_cpm`, `raw_bid_cpm`, `cpm` | No |
| is_gross | `is_gross`, `is_gross_bid` | No |
| net_cpm | `net_bid_cpm` | No |
| outcome | `outcome`, `bid_status`, `status` | No |
| reason | `rejection_reason`, `reason` | No |
| duration | `creative_duration`, `creative_duration_sec`, `duration` | No |
| adomain | `adomain`, `advertiser_domain` | No |
| latency | `latency_ms`, `response_latency_ms` | No |
| stitched | `is_stitched`, `stitched`, `is_rendered` | No |
| clearing | `clearing_cpm`, `net_clearing_cpm` | No |
