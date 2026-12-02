"""Report rendering: JSON, Markdown, HTML, and PDF from an ``AuditReport``."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal, get_args

from kotan_audit.analytics.models import AuditReport
from kotan_audit.context import ExecutionContext, resolve_context
from kotan_audit.errors import ConfigurationError
from kotan_audit.reporting._format import EmojiError, assert_no_emoji, sanitize
from kotan_audit.reporting.document import Document, build_document
from kotan_audit.reporting.html import render_html
from kotan_audit.reporting.markdown import render_markdown
from kotan_audit.reporting.pdf import (
    PDF_INSTALL_HINT,
    PdfUnavailableError,
    pdf_available,
    render_pdf,
)
from kotan_audit.services import AuditServices

__all__ = [
    "DEFAULT_FORMATS",
    "PDF_INSTALL_HINT",
    "REPORT_FORMATS",
    "EmojiError",
    "PdfUnavailableError",
    "ReportFormat",
    "WrittenReports",
    "build_document",
    "parse_formats",
    "pdf_available",
    "render",
    "write_reports",
]

ReportFormat = Literal["json", "md", "html", "pdf"]
REPORT_FORMATS: tuple[str, ...] = get_args(ReportFormat)
DEFAULT_FORMATS: tuple[ReportFormat, ...] = ("json", "md", "html")
_ALIASES = {"markdown": "md", "htm": "html"}


def parse_formats(value: str | Iterable[str]) -> tuple[ReportFormat, ...]:
    """Parse ``"json,md,html"`` (or an iterable) into validated, de-duplicated formats."""
    raw = value.split(",") if isinstance(value, str) else list(value)
    out: list[ReportFormat] = []
    for item in raw:
        name = _ALIASES.get(item.strip().lower(), item.strip().lower())
        if not name:
            continue
        if name not in REPORT_FORMATS:
            raise ConfigurationError(
                f"unknown report format {item!r}; choose from {', '.join(REPORT_FORMATS)}"
            )
        if name not in out:
            out.append(name)  # type: ignore[arg-type]
    if not out:
        raise ConfigurationError("at least one report format is required")
    return tuple(out)


def _json(report: AuditReport) -> str:
    return json.dumps(sanitize(report.model_dump(mode="json")), indent=2, ensure_ascii=False) + "\n"


def render(report: AuditReport, fmt: ReportFormat, *, document: Document | None = None) -> bytes:
    """Render ``report`` in one format and return the encoded bytes.

    Every text output is checked to contain no emoji characters.
    """
    if fmt == "json":
        text = _json(report)
    else:
        doc = document or build_document(report)
        if fmt == "md":
            text = render_markdown(doc)
        else:
            html = render_html(doc, company=report.metadata.company_name)
            assert_no_emoji(html, where="HTML report")
            if fmt == "pdf":
                return render_pdf(html)
            text = html
    assert_no_emoji(text, where=f"{fmt} report")
    return text.encode("utf-8")


@dataclass(slots=True)
class WrittenReports:
    """Where each format was written, and any formats that could not be produced."""

    paths: dict[str, str] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.failures


def write_reports(
    report: AuditReport,
    output_dir: str,
    formats: Iterable[ReportFormat] = DEFAULT_FORMATS,
    *,
    basename: str = "report",
    context: ExecutionContext | None = None,
    services: AuditServices | None = None,
) -> WrittenReports:
    """Render ``report`` in each format and write ``<output_dir>/<basename>.<ext>``.

    A PDF failure (missing WeasyPrint) is recorded in ``failures`` with installation
    guidance; other formats are still written.
    """
    ctx = resolve_context(context)
    svc = services if services is not None else AuditServices.create()
    svc.auth.authorize(ctx, "report.write", output_dir)
    doc = build_document(report)
    result = WrittenReports()
    with svc.span(ctx, "report.write", formats=",".join(formats)) as attrs:
        for fmt in formats:
            try:
                data = render(report, fmt, document=doc)
            except PdfUnavailableError as exc:
                result.failures[fmt] = str(exc)
                continue
            uri = f"{output_dir.rstrip('/')}/{basename}.{fmt}"
            result.paths[fmt] = svc.storage.write_bytes(ctx, uri, data)
        attrs["written"] = len(result.paths)
        attrs["failed"] = len(result.failures)
    return result
