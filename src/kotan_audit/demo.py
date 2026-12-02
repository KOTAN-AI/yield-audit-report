"""One-call demo: generate synthetic logs, run the audit, and write the reports."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from kotan_audit.analytics import AnalysisConfig, AuditReport, run_audit
from kotan_audit.context import ExecutionContext, resolve_context
from kotan_audit.reporting import DEFAULT_FORMATS, ReportFormat, WrittenReports, write_reports
from kotan_audit.services import AuditServices
from kotan_audit.synthetic import SyntheticConfig, SyntheticDataset, generate_sample

__all__ = ["DemoResult", "run_demo"]


@dataclass(frozen=True, slots=True)
class DemoResult:
    dataset: SyntheticDataset
    report: AuditReport
    written: WrittenReports


def run_demo(
    output_dir: str | Path,
    *,
    sample: SyntheticConfig | None = None,
    config: AnalysisConfig | None = None,
    formats: Iterable[ReportFormat] = DEFAULT_FORMATS,
    context: ExecutionContext | None = None,
    services: AuditServices | None = None,
) -> DemoResult:
    """Write synthetic data to ``<output_dir>/data`` and reports to ``<output_dir>/report``."""
    ctx = resolve_context(context)
    svc = services if services is not None else AuditServices.create()
    out = Path(output_dir)
    cfg = config or AnalysisConfig(company_name="Example Media (synthetic demo data)")
    dataset = generate_sample(out / "data", sample, context=ctx, services=svc)
    report = run_audit(dataset.to_inputs(), config=cfg, context=ctx, services=svc)
    written = write_reports(report, str(out / "report"), formats, context=ctx, services=svc)
    return DemoResult(dataset=dataset, report=report, written=written)
