"""Loads onboarding reference data: SSP fee schedule, reported revenue, FX rates.

Creates (always) these tables so downstream SQL never needs to branch on presence:

* ``ssp_fees(ssp_name, rev_share_pct, reports_gross)``
* ``reported_revenue(date, reported_net_revenue_usd)``
* ``fx_rates(currency, usd_per_unit)``
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kotan_audit.ingestion._sql import (
    bool_expr,
    register_source,
    resolve_columns,
    scalar,
    sql_str,
)
from kotan_audit.ports import ExecutionBackend
from kotan_audit.schema import FxRates

__all__ = ["ReferenceLoadResult", "load_reference_data"]


@dataclass(slots=True)
class ReferenceLoadResult:
    has_ssp_fees: bool = False
    has_reported_revenue: bool = False
    ssp_fee_rows: int = 0
    reported_revenue_days: int = 0
    fx_currencies: tuple[str, ...] = ("USD",)
    warnings: list[str] = field(default_factory=list)


def load_reference_data(
    backend: ExecutionBackend,
    *,
    ssp_fees: str | None = None,
    reported_revenue: str | None = None,
    fx_rates: FxRates | None = None,
) -> ReferenceLoadResult:
    """Load reference files (each optional) into the execution backend."""
    result = ReferenceLoadResult()

    backend.execute(
        "CREATE OR REPLACE TABLE ssp_fees "
        "(ssp_name VARCHAR, rev_share_pct DOUBLE, reports_gross BOOLEAN)"
    )
    if ssp_fees:
        register_source(backend, "raw_ssp_fees", ssp_fees, role="ssp_fees")
        cols, _ = resolve_columns(
            backend,
            "raw_ssp_fees",
            {
                "ssp": ("ssp_name", "ssp", "bidder"),
                "share": ("rev_share_pct", "rev_share", "take_rate"),
                "gross": ("reports_gross", "is_gross"),
            },
            required=("ssp", "share"),
            source_label="ssp_fees",
        )
        share = f"TRY_CAST({cols['share']} AS DOUBLE)"
        backend.execute(f"""
            INSERT INTO ssp_fees
            SELECT lower(trim(CAST({cols["ssp"]} AS VARCHAR))) AS ssp_name,
                   min(CASE WHEN {share} > 1 THEN {share} / 100.0 ELSE {share} END),
                   coalesce(bool_or({bool_expr(cols["gross"])}), FALSE)
            FROM raw_ssp_fees
            WHERE NULLIF(trim(CAST({cols["ssp"]} AS VARCHAR)), '') IS NOT NULL
            GROUP BY 1
        """)
        pct_rows = scalar(backend, f"SELECT count(*) FROM raw_ssp_fees WHERE {share} > 1")
        if pct_rows:
            result.warnings.append(
                f"ssp_fees: {pct_rows} rev_share_pct value(s) above 1 were read as "
                "percentages (e.g. 15 = 15%)."
            )
        bad = scalar(
            backend,
            "SELECT count(*) FROM ssp_fees WHERE rev_share_pct IS NULL "
            "OR rev_share_pct < 0 OR rev_share_pct >= 1",
        )
        if bad:
            result.warnings.append(
                f"ssp_fees: {bad} SSP(s) have a missing or out-of-range rev share and will "
                "use the default assumption."
            )
            backend.execute(
                "DELETE FROM ssp_fees WHERE rev_share_pct IS NULL "
                "OR rev_share_pct < 0 OR rev_share_pct >= 1"
            )
        result.has_ssp_fees = True
        result.ssp_fee_rows = scalar(backend, "SELECT count(*) FROM ssp_fees")
    else:
        result.warnings.append(
            "No ssp_fees.csv supplied; gross-to-net normalization will rely on default assumptions."
        )

    backend.execute(
        "CREATE OR REPLACE TABLE reported_revenue (date DATE, reported_net_revenue_usd DOUBLE)"
    )
    if reported_revenue:
        register_source(backend, "raw_reported_revenue", reported_revenue, role="reported_revenue")
        cols, _ = resolve_columns(
            backend,
            "raw_reported_revenue",
            {
                "date": ("date", "day"),
                "revenue": ("reported_net_revenue_usd", "net_revenue_usd", "revenue"),
            },
            required=("date", "revenue"),
            source_label="reported_revenue",
        )
        backend.execute(f"""
            INSERT INTO reported_revenue
            SELECT TRY_CAST(CAST({cols["date"]} AS VARCHAR) AS DATE) AS d,
                   sum(TRY_CAST({cols["revenue"]} AS DOUBLE))
            FROM raw_reported_revenue GROUP BY 1 HAVING d IS NOT NULL ORDER BY 1
        """)
        result.has_reported_revenue = True
        result.reported_revenue_days = scalar(backend, "SELECT count(*) FROM reported_revenue")
    else:
        result.warnings.append(
            "No reported_revenue.csv supplied; revenue reconciliation will be skipped."
        )

    fx = fx_rates or FxRates()
    backend.execute("CREATE OR REPLACE TABLE fx_rates (currency VARCHAR, usd_per_unit DOUBLE)")
    values = ", ".join(f"({sql_str(code)}, {rate!r})" for code, rate in fx.rates.items())
    backend.execute(f"INSERT INTO fx_rates VALUES {values}")
    result.fx_currencies = tuple(fx.rates)
    return result
