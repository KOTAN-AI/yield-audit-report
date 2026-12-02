"""Schema, join-key, and data-quality validation of the canonical tables."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field

from kotan_audit.backends.duckdb_backend import quote_identifier
from kotan_audit.context import ExecutionContext, resolve_context
from kotan_audit.ingestion import ingest
from kotan_audit.ingestion._sql import scalar, sql_str
from kotan_audit.inputs import AuditInputs
from kotan_audit.ports import ExecutionBackend
from kotan_audit.schema import BIDS, CANONICAL_TABLES, REQUIRED_TABLES, TableSpec
from kotan_audit.services import AuditServices

__all__ = [
    "Severity",
    "ValidationIssue",
    "ValidationReport",
    "validate_canonical",
    "validate_inputs",
]


class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class ValidationIssue(BaseModel):
    model_config = ConfigDict(frozen=True)

    severity: Severity
    code: str
    message: str
    table: str | None = None
    count: int = 0


class ValidationReport(BaseModel):
    """Result of validating an audit's inputs."""

    model_config = ConfigDict(frozen=True)

    adapter: str
    row_counts: dict[str, int] = Field(default_factory=dict)
    issues: list[ValidationIssue] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when no error-severity issues were found."""
        return not self.errors

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity is Severity.ERROR]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity is Severity.WARNING]


def _pct(part: int, whole: int) -> str:
    return f"{(100.0 * part / whole):.1f}%" if whole else "0.0%"


def _sample(backend: ExecutionBackend, sql: str) -> str:
    rows = backend.fetch_all(sql)
    return ", ".join(repr(next(iter(r.values()))) for r in rows)


def _check_table(backend: ExecutionBackend, spec: TableSpec, total: int) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    t = quote_identifier(spec.name)
    for col in spec.columns:
        c = quote_identifier(col.name)
        if not col.nullable and col.scope == "all":
            n = scalar(backend, f"SELECT count(*) FROM {t} WHERE {c} IS NULL")
            if n:
                issues.append(
                    ValidationIssue(
                        severity=Severity.ERROR,
                        code="null_required",
                        table=spec.name,
                        count=n,
                        message=f"{spec.name}.{col.name} is empty or unparseable in {n:,} row(s) "
                        f"({_pct(n, total)}).",
                    )
                )
        if col.enum is not None:
            allowed = ", ".join(sql_str(str(m.value)) for m in col.enum)
            cond = f"{c} IS NOT NULL AND {c} NOT IN ({allowed})"
            n = scalar(backend, f"SELECT count(*) FROM {t} WHERE {cond}")
            if n:
                sample = _sample(
                    backend, f"SELECT DISTINCT {c} FROM {t} WHERE {cond} ORDER BY 1 LIMIT 5"
                )
                issues.append(
                    ValidationIssue(
                        severity=Severity.ERROR,
                        code="invalid_enum",
                        table=spec.name,
                        count=n,
                        message=f"{spec.name}.{col.name} has {n:,} value(s) outside the allowed "
                        f"set ({', '.join(m.value for m in col.enum)}); examples: {sample}.",
                    )
                )
    return issues


def validate_canonical(
    backend: ExecutionBackend, *, adapter: str = "canonical"
) -> ValidationReport:
    """Validate canonical tables already present in ``backend``."""
    issues: list[ValidationIssue] = []
    counts: dict[str, int] = {}

    def add(
        sev: Severity, code: str, message: str, table: str | None = None, count: int = 0
    ) -> None:
        issues.append(
            ValidationIssue(severity=sev, code=code, message=message, table=table, count=count)
        )

    for spec in REQUIRED_TABLES:
        if not backend.table_exists(spec.name):
            add(
                Severity.ERROR,
                "missing_table",
                f"Required table '{spec.name}' was not loaded.",
                spec.name,
            )
            continue
        counts[spec.name] = scalar(backend, f"SELECT count(*) FROM {spec.name}")
        if counts[spec.name] == 0:
            add(Severity.ERROR, "empty_table", f"Table '{spec.name}' contains no rows.", spec.name)
        issues.extend(_check_table(backend, spec, counts[spec.name]))
    if backend.table_exists("bid_requests"):
        counts["bid_requests"] = scalar(backend, "SELECT count(*) FROM bid_requests")
        issues.extend(
            _check_table(backend, CANONICAL_TABLES["bid_requests"], counts["bid_requests"])
        )
    else:
        add(
            Severity.INFO,
            "no_bid_requests",
            "No bid_requests table; bid rate will be inferred from bids and timeouts "
            "(no-bid responses are invisible, so bid rate is overstated).",
        )

    if any(i.code == "missing_table" for i in issues):
        return ValidationReport(adapter=adapter, row_counts=counts, issues=issues)

    n_auctions = counts["auctions"]
    n_bids = counts["bids"]

    def check(sev: Severity, code: str, table: str, sql: str, template: str, whole: int) -> None:
        n = scalar(backend, sql)
        if n:
            add(sev, code, template.format(n=f"{n:,}", pct=_pct(n, whole)), table, n)

    check(
        Severity.ERROR,
        "duplicate_auction_id",
        "auctions",
        "SELECT count(*) - count(DISTINCT auction_id) FROM auctions",
        "{n} duplicate auction_id value(s) in auctions; join keys must be unique.",
        n_auctions,
    )
    check(
        Severity.WARNING,
        "duplicate_bid_id",
        "bids",
        "SELECT count(*) - count(DISTINCT bid_id) FROM bids",
        "{n} duplicate bid_id value(s) in bids.",
        n_bids,
    )
    check(
        Severity.WARNING,
        "duplicate_impression",
        "impressions",
        "SELECT count(*) - count(DISTINCT auction_id) FROM impressions",
        "{n} auction(s) have more than one impression row; only one outcome per auction "
        "is expected.",
        counts["impressions"],
    )
    check(
        Severity.WARNING,
        "orphan_bids",
        "bids",
        "SELECT count(*) FROM bids b ANTI JOIN auctions a USING (auction_id)",
        "{n} bid(s) ({pct}) reference an auction_id missing from auctions and will be ignored.",
        n_bids,
    )
    check(
        Severity.WARNING,
        "orphan_impressions",
        "impressions",
        "SELECT count(*) FROM impressions i ANTI JOIN auctions a USING (auction_id)",
        "{n} impression(s) reference an auction_id missing from auctions and will be ignored.",
        counts["impressions"],
    )
    check(
        Severity.INFO,
        "auctions_without_impression",
        "auctions",
        "SELECT count(*) FROM auctions a ANTI JOIN impressions i USING (auction_id)",
        "{n} auction(s) ({pct}) have no impression row and are treated as unfilled.",
        n_auctions,
    )
    for table, col in (
        ("bids", "raw_bid_cpm"),
        ("bids", "net_bid_cpm"),
        ("auctions", "floor_price_cpm"),
        ("impressions", "net_clearing_cpm"),
    ):
        check(
            Severity.ERROR,
            "negative_value",
            table,
            f"SELECT count(*) FROM {table} WHERE {col} < 0",
            f"{{n}} negative value(s) in {table}.{col}.",
            counts[table],
        )
    check(
        Severity.WARNING,
        "negative_latency",
        "bids",
        "SELECT count(*) FROM bids WHERE response_latency_ms < 0",
        "{n} negative response_latency_ms value(s).",
        n_bids,
    )
    check(
        Severity.WARNING,
        "multiple_winners",
        "bids",
        "SELECT count(*) FROM (SELECT auction_id FROM bids WHERE bid_status = 'VALID_WIN' "
        "GROUP BY auction_id HAVING count(*) > 1)",
        "{n} auction(s) have more than one VALID_WIN bid.",
        n_auctions,
    )
    check(
        Severity.INFO,
        "null_floor",
        "auctions",
        "SELECT count(*) FROM auctions WHERE floor_price_cpm IS NULL",
        "{n} auction(s) ({pct}) have no floor value and are excluded from floor-leakage "
        "calculations.",
        n_auctions,
    )
    check(
        Severity.WARNING,
        "ctv_missing_pod_fields",
        "auctions",
        "SELECT count(*) FROM auctions WHERE inventory_type IN ('CTV_POD', 'HYBRID') AND "
        "(pod_id IS NULL OR slot_position IS NULL OR pod_available_seconds IS NULL)",
        "{n} CTV auction(s) lack pod_id, slot_position, or pod_available_seconds and are "
        "excluded from pod efficiency metrics.",
        n_auctions,
    )
    check(
        Severity.WARNING,
        "ctv_missing_duration",
        "bids",
        "SELECT count(*) FROM bids b JOIN auctions a USING (auction_id) "
        "WHERE a.inventory_type IN ('CTV_POD', 'HYBRID') AND b.bid_status <> 'TIMEOUT' "
        "AND coalesce(b.creative_duration_sec, 0) <= 0",
        "{n} CTV bid(s) lack creative_duration_sec; eCPM30 cannot be computed for them.",
        n_bids,
    )

    if backend.table_exists("fx_rates"):
        missing_fx = _sample(
            backend,
            """
            SELECT DISTINCT floor_currency FROM auctions
            WHERE floor_currency IS NOT NULL
              AND floor_currency NOT IN (SELECT currency FROM fx_rates) ORDER BY 1
        """,
        )
        if missing_fx:
            add(
                Severity.WARNING,
                "missing_fx_rate",
                f"No FX rate configured for floor currency {missing_fx}; those floors are "
                "treated as USD.",
                "auctions",
            )
    if backend.table_exists("ssp_fees") and scalar(backend, "SELECT count(*) FROM ssp_fees"):
        missing = _sample(
            backend,
            """
            SELECT DISTINCT ssp_name FROM bids
            WHERE ssp_name NOT IN (SELECT ssp_name FROM ssp_fees) ORDER BY 1
        """,
        )
        if missing:
            add(
                Severity.WARNING,
                "ssp_missing_fees",
                f"SSP(s) {missing} are absent from ssp_fees; a default rev-share assumption "
                "applies to their gross bids.",
                BIDS.name,
            )
    return ValidationReport(adapter=adapter, row_counts=counts, issues=issues)


def validate_inputs(
    inputs: AuditInputs,
    *,
    context: ExecutionContext | None = None,
    services: AuditServices | None = None,
) -> ValidationReport:
    """Ingest ``inputs`` into a scratch backend and validate them without running the audit."""
    ctx = resolve_context(context)
    svc = services if services is not None else AuditServices.create()
    svc.auth.authorize(ctx, "audit.validate", inputs.adapter)
    backend = svc.new_execution_backend()
    try:
        summary = ingest(inputs, backend, context=ctx, services=svc)
        report = validate_canonical(backend, adapter=inputs.adapter)
    finally:
        backend.close()
    ingestion_issues = [
        ValidationIssue(severity=Severity.WARNING, code="ingestion", message=w)
        for w in summary.warnings
    ]
    return report.model_copy(update={"issues": ingestion_issues + report.issues})
