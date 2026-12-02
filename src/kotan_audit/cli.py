"""Thin Typer CLI over the kotan-audit SDK.

No business logic lives here: each command parses arguments, calls SDK entry
points, and prints a short plain-text summary. Exit codes: 0 success, 1 the run
completed but found errors (validation errors, or a requested format such as PDF
could not be produced), 2 invalid usage or unreadable inputs.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar

import pydantic
import typer

from kotan_audit._version import __version__
from kotan_audit.analytics import AnalysisConfig, AuditReport, run_audit
from kotan_audit.demo import run_demo
from kotan_audit.errors import KotanAuditError
from kotan_audit.inputs import AuditInputs
from kotan_audit.plugins import get_registry
from kotan_audit.reporting import WrittenReports, parse_formats, write_reports
from kotan_audit.reporting._format import fmt_pct, fmt_usd
from kotan_audit.schema import FxRates
from kotan_audit.synthetic import SyntheticConfig, generate_sample
from kotan_audit.validation import validate_inputs

app = typer.Typer(
    name="kotan-audit",
    help="Audit programmatic ad yield leakage across Open Web and CTV/FAST inventory.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)

F = TypeVar("F", bound=Callable[..., Any])


def _friendly_errors(func: F) -> F:
    """Turn SDK and validation errors into a one-line message and exit code 2."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except (KotanAuditError, pydantic.ValidationError, ValueError) as exc:
            typer.echo(f"Error: {exc}", err=True)
            raise typer.Exit(code=2) from None

    return wrapper  # type: ignore[return-value]


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"kotan-audit {__version__}")
        raise typer.Exit()


@app.callback()
def _root(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Show the installed version and exit.",
        ),
    ] = False,
) -> None:
    """kotan-audit command-line interface."""


# ---------------------------------------------------------------------------
# Shared input options
# ---------------------------------------------------------------------------
Adapter = Literal["canonical", "prebid-gam", "ctv"]
InventoryType = Literal["open-web", "ctv", "hybrid"]

AuctionsOpt = Annotated[
    str | None,
    typer.Option("--auctions", help="Canonical auctions table (file, glob, or directory)."),
]
BidsOpt = Annotated[str | None, typer.Option("--bids", help="Canonical bids table.")]
ImpressionsOpt = Annotated[
    str | None, typer.Option("--impressions", help="Canonical impressions table.")
]
BidRequestsOpt = Annotated[
    str | None,
    typer.Option("--bid-requests", help="Optional canonical bid requests table (exact bid rate)."),
]
PrebidOpt = Annotated[
    str | None, typer.Option("--prebid", help="Prebid analytics event log (prebid-gam adapter).")
]
GamOpt = Annotated[
    str | None,
    typer.Option("--gam", help="GAM Data Transfer NetworkImpressions (prebid-gam adapter)."),
]
CtvLogOpt = Annotated[
    str | None, typer.Option("--ctv-log", help="Single-table CTV/FAST auction log (ctv adapter).")
]
FeesOpt = Annotated[
    str | None,
    typer.Option("--ssp-fees", help="ssp_fees.csv: ssp_name, rev_share_pct, reports_gross."),
]
RevenueOpt = Annotated[
    str | None,
    typer.Option(
        "--reported-revenue", help="reported_revenue.csv: date, reported_net_revenue_usd."
    ),
]
AdapterOpt = Annotated[
    str | None,
    typer.Option(
        "--adapter", help="canonical, prebid-gam, ctv, or a plugin adapter. Inferred when omitted."
    ),
]
FxOpt = Annotated[
    list[str] | None,
    typer.Option("--fx-rate", help="USD per unit of a floor currency, e.g. EUR=1.08. Repeatable."),
]


def _inputs(
    *,
    adapter: str | None,
    auctions: str | None,
    bids: str | None,
    impressions: str | None,
    bid_requests: str | None,
    prebid: str | None,
    gam: str | None,
    ctv_log: str | None,
    ssp_fees: str | None,
    reported_revenue: str | None,
    fx_rate: list[str] | None,
) -> AuditInputs:
    if adapter is None:
        adapter = "prebid-gam" if (prebid or gam) else ("ctv" if ctv_log else "canonical")
    rates: dict[str, float] = {}
    for item in fx_rate or []:
        code, sep, value = item.partition("=")
        if not sep:
            raise ValueError(f"--fx-rate must look like EUR=1.08, got {item!r}")
        rates[code] = float(value)
    return AuditInputs(
        adapter=adapter,
        auctions=auctions,
        bids=bids,
        impressions=impressions,
        bid_requests=bid_requests,
        prebid=prebid,
        gam=gam,
        ctv_log=ctv_log,
        ssp_fees=ssp_fees,
        reported_revenue=reported_revenue,
        fx_rates=FxRates(rates=rates),
    )


# ---------------------------------------------------------------------------
# Output helpers (presentation only)
# ---------------------------------------------------------------------------
def _print_summary(report: AuditReport) -> None:
    m, h = report.metadata, report.headline
    typer.echo(f"kotan-audit report for {m.company_name}")
    typer.echo(
        f"  Log period:  {m.log_period_start} to {m.log_period_end} "
        f"({m.log_period_days} days); {m.auctions:,} auctions, {m.bids:,} bids"
    )
    typer.echo(f"  Programmatic net revenue: {fmt_usd(h.period_revenue_usd)}")
    typer.echo(
        f"  Left on the table: {fmt_usd(h.range_low_usd)} to {fmt_usd(h.range_high_usd)} "
        f"({fmt_pct(h.range_low_share_pct)} to {fmt_pct(h.range_high_share_pct)})"
    )
    typer.echo(f"    Measured (price-rejected bids): {fmt_usd(h.measured_usd)}")
    typer.echo(
        f"    Estimated (bid shading):        {fmt_usd(h.shading_conservative_usd)} to "
        f"{fmt_usd(h.shading_likely_usd)}"
    )
    if report.opportunities.rows:
        typer.echo("  Top opportunities:")
        for o in report.opportunities.rows[:5]:
            value = fmt_usd(o.impact_usd) if o.impact_usd > 0 else "not quantified"
            typer.echo(f"    {o.rank}. {o.leak_type} | {o.segment} | {value} | {o.difficulty}")
    if report.warnings:
        typer.echo(f"  Warnings: {len(report.warnings)} (listed in the report)")


def _print_written(written: WrittenReports) -> None:
    if written.paths:
        typer.echo("Reports written:")
        for fmt, path in written.paths.items():
            typer.echo(f"  {fmt:<5} {path}")
    for fmt, message in written.failures.items():
        typer.echo(f"Could not write {fmt}: {message}", err=True)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
@app.command("run")
@_friendly_errors
def run_command(
    auctions: AuctionsOpt = None,
    bids: BidsOpt = None,
    impressions: ImpressionsOpt = None,
    bid_requests: BidRequestsOpt = None,
    prebid: PrebidOpt = None,
    gam: GamOpt = None,
    ctv_log: CtvLogOpt = None,
    ssp_fees: FeesOpt = None,
    reported_revenue: RevenueOpt = None,
    adapter: AdapterOpt = None,
    fx_rate: FxOpt = None,
    output_dir: Annotated[Path, typer.Option("--output-dir", help="Report directory.")] = Path(
        "./out"
    ),
    formats: Annotated[
        str, typer.Option("--formats", help="Comma-separated: json, md, html, pdf.")
    ] = "json,md,html",
    company_name: Annotated[
        str | None, typer.Option("--company-name", help="Name printed on the report.")
    ] = None,
    report_date: Annotated[
        str | None, typer.Option("--report-date", help="Report date (YYYY-MM-DD); default today.")
    ] = None,
    include_pilot_proposal: Annotated[
        bool,
        typer.Option(
            "--include-pilot-proposal/--no-pilot-proposal",
            help="Include Section 11 (proposed A/B pilot).",
        ),
    ] = True,
    config: Annotated[
        Path | None, typer.Option("--config", help="JSON file of AnalysisConfig options.")
    ] = None,
) -> None:
    """Run the full leakage audit and write the report files."""
    inputs = _inputs(
        adapter=adapter,
        auctions=auctions,
        bids=bids,
        impressions=impressions,
        bid_requests=bid_requests,
        prebid=prebid,
        gam=gam,
        ctv_log=ctv_log,
        ssp_fees=ssp_fees,
        reported_revenue=reported_revenue,
        fx_rate=fx_rate,
    )
    fmts = parse_formats(formats)
    base: dict[str, Any] = json.loads(config.read_text()) if config else {}
    if company_name is not None:
        base["company_name"] = company_name
    if report_date is not None:
        base["report_date"] = dt.date.fromisoformat(report_date)
    base["include_pilot_proposal"] = include_pilot_proposal
    analysis = AnalysisConfig.model_validate(base)

    report = run_audit(inputs, config=analysis)
    written = write_reports(report, str(output_dir), fmts)
    _print_summary(report)
    _print_written(written)
    if not written.ok:
        raise typer.Exit(code=1)


@app.command("validate")
@_friendly_errors
def validate_command(
    auctions: AuctionsOpt = None,
    bids: BidsOpt = None,
    impressions: ImpressionsOpt = None,
    bid_requests: BidRequestsOpt = None,
    prebid: PrebidOpt = None,
    gam: GamOpt = None,
    ctv_log: CtvLogOpt = None,
    ssp_fees: FeesOpt = None,
    reported_revenue: RevenueOpt = None,
    adapter: AdapterOpt = None,
    fx_rate: FxOpt = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """Check schemas, join keys, and data quality without running the audit."""
    inputs = _inputs(
        adapter=adapter,
        auctions=auctions,
        bids=bids,
        impressions=impressions,
        bid_requests=bid_requests,
        prebid=prebid,
        gam=gam,
        ctv_log=ctv_log,
        ssp_fees=ssp_fees,
        reported_revenue=reported_revenue,
        fx_rate=fx_rate,
    )
    report = validate_inputs(inputs)
    if as_json:
        typer.echo(report.model_dump_json(indent=2))
    else:
        typer.echo(f"Adapter: {report.adapter}")
        typer.echo("Rows: " + ", ".join(f"{k} {v:,}" for k, v in report.row_counts.items()))
        if not report.issues:
            typer.echo("No issues found.")
        for issue in report.issues:
            typer.echo(f"  [{issue.severity.value.upper()}] {issue.message}")
        typer.echo(
            f"Result: {'PASSED' if report.ok else 'FAILED'} "
            f"({len(report.errors)} error(s), {len(report.warnings)} warning(s))"
        )
    if not report.ok:
        raise typer.Exit(code=1)


@app.command("generate-sample")
@_friendly_errors
def generate_sample_command(
    inventory: Annotated[
        InventoryType, typer.Option("--type", help="Inventory to simulate.")
    ] = "hybrid",
    days: Annotated[int, typer.Option("--days", min=1, max=366)] = 30,
    output_dir: Annotated[Path, typer.Option("--output-dir")] = Path("./synthetic_data"),
    seed: Annotated[int, typer.Option("--seed", help="Random seed (same seed, same data).")] = 42,
    layout: Annotated[
        Literal["canonical", "native"],
        typer.Option(
            "--layout", help="canonical tables, or native vendor logs (open-web or ctv only)."
        ),
    ] = "canonical",
    file_format: Annotated[
        Literal["parquet", "csv", "jsonl"], typer.Option("--format", help="Output file format.")
    ] = "parquet",
    start_date: Annotated[str, typer.Option("--start-date", help="YYYY-MM-DD")] = "2026-09-01",
    web_auctions_per_day: Annotated[int, typer.Option("--web-auctions-per-day", min=1)] = 1200,
    ctv_pods_per_day: Annotated[int, typer.Option("--ctv-pods-per-day", min=1)] = 200,
) -> None:
    """Generate deterministic synthetic Open Web and CTV/FAST logs."""
    ds = generate_sample(
        output_dir,
        SyntheticConfig(
            inventory=inventory,
            days=days,
            seed=seed,
            layout=layout,
            file_format=file_format,
            start_date=dt.date.fromisoformat(start_date),
            web_auctions_per_day=web_auctions_per_day,
            ctv_pods_per_day=ctv_pods_per_day,
        ),
    )
    typer.echo(
        f"Synthetic {inventory} dataset ({layout} layout, adapter '{ds.adapter}') "
        f"written to {ds.output_dir}:"
    )
    for role, path in ds.files.items():
        typer.echo(f"  {role:<13} {ds.row_counts[role]:>9,} rows  {path}")
    typer.echo(f"  {'ssp_fees':<13} {'':>14}  {ds.ssp_fees}")
    typer.echo(f"  {'revenue':<13} {'':>14}  {ds.reported_revenue}")


@app.command("demo")
@_friendly_errors
def demo_command(
    inventory: Annotated[InventoryType, typer.Option("--type")] = "hybrid",
    output_dir: Annotated[Path, typer.Option("--output-dir")] = Path("./demo_out"),
    days: Annotated[int, typer.Option("--days", min=1, max=366)] = 30,
    seed: Annotated[int, typer.Option("--seed")] = 42,
    formats: Annotated[str, typer.Option("--formats")] = "json,md,html",
) -> None:
    """Generate synthetic data and run the full audit pipeline in one step."""
    result = run_demo(
        output_dir,
        sample=SyntheticConfig(inventory=inventory, days=days, seed=seed),
        formats=parse_formats(formats),
    )
    typer.echo(f"Synthetic data written to {result.dataset.output_dir}")
    _print_summary(result.report)
    _print_written(result.written)
    if not result.written.ok:
        raise typer.Exit(code=1)


@app.command("plugins")
def plugins_command() -> None:
    """List registered backends, providers, hooks, and adapters."""
    registry = get_registry()
    for kind, slot in registry.slots().items():
        typer.echo(f"{kind}:")
        regs = slot.registrations()
        if not regs:
            typer.echo("  (none)")
        for reg in regs:
            typer.echo(f"  {reg.name:<16} {reg.source}")


def main() -> None:
    """Console-script entry point."""
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
