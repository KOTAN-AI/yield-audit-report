"""Section 6: CTV/FAST ad pod and slot efficiency (rendered only for CTV inventory)."""

from __future__ import annotations

from kotan_audit.analytics._base import AnalysisContext, num, opt, pct
from kotan_audit.analytics.models import PodEfficiencySection, PodRow

__all__ = ["POSITION_LABELS", "pod_efficiency"]

POSITION_LABELS = {
    1: "Slot 1 (First-in-Pod)",
    2: "Mid-Pod Slots (Slots 2 to N-1)",
    3: "Final Slot (Last-in-Pod)",
    0: "Total / Pod Average",
}


def pod_efficiency(ctx: AnalysisContext) -> PodEfficiencySection | None:
    """Pod utilization by slot position.

    * Available seconds per slot = ``pod_available_seconds / slots observed in the pod``.
    * Filled seconds = creative duration of the rendered (stitched) programmatic winner.
    * Slate rate = share of slots that did not render an ad.
    * Price-rejected and rule-blocked seconds: on slots that ended unfilled, the creative
      duration of the highest-priced bid rejected by the floor, or by duration/dedup rules.
    """
    if not ctx.has_ctv:
        return None
    ctx.backend.execute("""
        CREATE OR REPLACE TEMP TABLE pod_slots AS
        WITH s AS (
          SELECT f.*,
                 count(*) OVER (PARTITION BY pod_id) AS n_slots,
                 max(slot_position) OVER (PARTITION BY pod_id) AS last_pos
          FROM af f
          WHERE is_ctv AND pod_id IS NOT NULL AND slot_position IS NOT NULL
            AND pod_available_seconds > 0
        ), rej AS (
          SELECT auction_id,
            arg_max(creative_duration_sec, net_cpm)
              FILTER (WHERE bid_status = 'REJECTED_FLOOR') AS price_sec,
            arg_max(creative_duration_sec, net_cpm)
              FILTER (WHERE bid_status IN ('REJECTED_DEDUP', 'REJECTED_POD_DURATION'))
              AS rule_sec
          FROM b_n GROUP BY auction_id
        )
        SELECT s.auction_id, s.pod_id, s.pod_available_seconds,
          CASE WHEN s.slot_position = 1 THEN 1
               WHEN s.slot_position = s.last_pos THEN 3 ELSE 2 END AS pos_class,
          CAST(s.pod_available_seconds / s.n_slots AS DECIMAL(38, 12)) AS available,
          CASE WHEN s.programmatic_win_rendered THEN coalesce(s.win_duration, 0) ELSE 0 END
            AS filled,
          s.is_rendered,
          CASE WHEN s.programmatic_win_rendered THEN s.clearing_eval END AS ecpm30,
          CASE WHEN NOT s.is_rendered THEN coalesce(rej.price_sec, 0) ELSE 0 END AS price_sec,
          CASE WHEN NOT s.is_rendered THEN coalesce(rej.rule_sec, 0) ELSE 0 END AS rule_sec
        FROM s LEFT JOIN rej USING (auction_id)
    """)
    stats = {
        int(r["pos_class"]): r
        for r in ctx.rows("""
            SELECT coalesce(pos_class, 0) AS pos_class, count(*) AS slots,
                   sum(available) AS available, sum(filled) AS filled,
                   count(*) FILTER (WHERE NOT is_rendered) AS slate,
                   avg(ecpm30) AS ecpm30, sum(price_sec) AS price_sec, sum(rule_sec) AS rule_sec
            FROM pod_slots GROUP BY ROLLUP (pos_class)
        """)
    }
    if not stats.get(0, {}).get("slots"):
        ctx.notes.warn(
            "CTV inventory found but no slot carried pod_id, slot_position, and "
            "pod_available_seconds; Section 6 is omitted."
        )
        return None
    rows = []
    for key in (1, 2, 3, 0):
        r = stats.get(key, {})
        slots = int(r.get("slots") or 0)
        rows.append(
            PodRow(
                position=POSITION_LABELS[key],
                slots=slots,
                available_seconds=num(r.get("available"), 2),
                filled_seconds=num(r.get("filled"), 2),
                fill_rate_pct=pct(r.get("filled"), r.get("available")),
                slate_rate_pct=pct(r.get("slate"), slots),
                avg_net_ecpm30=opt(r.get("ecpm30")),
                price_rejected_seconds=num(r.get("price_sec"), 2),
                rule_blocked_seconds=num(r.get("rule_sec"), 2),
            )
        )
    pods = ctx.one("""
        SELECT count(*) AS pods, avg(secs) AS avg_secs FROM (
          SELECT pod_id, max(pod_available_seconds) AS secs FROM pod_slots GROUP BY pod_id)
    """)
    return PodEfficiencySection(
        rows=rows,
        pods=int(pods.get("pods") or 0),
        slots=rows[-1].slots,
        avg_pod_seconds=opt(pods.get("avg_secs"), 2),
    )
