from __future__ import annotations

import datetime as dt
import json
from html.parser import HTMLParser
from pathlib import Path

import pytest

from kotan_audit import AnalysisConfig, AuditReport, SyntheticConfig, generate_sample, run_audit
from kotan_audit.errors import ConfigurationError
from kotan_audit.reporting import (
    EmojiError,
    PdfUnavailableError,
    build_document,
    parse_formats,
    pdf_available,
    render,
    write_reports,
)
from kotan_audit.reporting import pdf as pdf_module
from kotan_audit.reporting._format import (
    assert_no_emoji,
    fmt_cpm,
    fmt_pct,
    fmt_usd,
    strip_emoji,
)
from kotan_audit.reporting.markdown import render_markdown

SMALL = {"days": 4, "web_auctions_per_day": 200, "ctv_pods_per_day": 50}
SECTIONS = [f"Section {n}." for n in range(1, 12)]


def _report(tmp_path: Path, inventory: str, **cfg: object) -> AuditReport:
    ds = generate_sample(tmp_path / inventory, SyntheticConfig(inventory=inventory, **SMALL))  # type: ignore[arg-type]
    config = AnalysisConfig(report_date=dt.date(2026, 10, 1), min_segment_requests=10, **cfg)  # type: ignore[arg-type]
    return run_audit(ds.to_inputs(), config=config)


@pytest.fixture(scope="module")
def hybrid(tmp_path_factory: pytest.TempPathFactory) -> AuditReport:
    return _report(tmp_path_factory.mktemp("h"), "hybrid", company_name="Acme Media \U0001f680")


@pytest.fixture(scope="module")
def open_web(tmp_path_factory: pytest.TempPathFactory) -> AuditReport:
    return _report(tmp_path_factory.mktemp("w"), "open-web")


class _Checker(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.ids: list[str] = []
        self.void = {"meta", "br", "img", "hr", "input", "link", "rect", "line"}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.ids += [v for k, v in attrs if k == "id" and v]
        if tag not in self.void:
            self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        pass

    def handle_endtag(self, tag: str) -> None:
        if tag in self.void:
            return
        assert self.stack, tag
        assert self.stack[-1] == tag, (tag, self.stack[-5:])
        self.stack.pop()


def test_markdown_has_every_section_and_no_emoji(hybrid: AuditReport) -> None:
    md = render(hybrid, "md").decode()
    for title in SECTIONS:
        assert f"## {title}" in md, title
    assert "Scope, Assumptions, and Limitations" in md
    assert "Analytical Assumptions" in md
    assert "Limitations of This Audit" in md
    assert "Acme Media" in md
    assert "\U0001f680" not in md  # stripped from user-supplied company name
    assert_no_emoji(md, where="test")
    assert md.index("Section 1.") < md.index("Scope, Assumptions") < md.index("Section 2.")


def test_section_6_is_conditional(hybrid: AuditReport, open_web: AuditReport) -> None:
    assert "## Section 6." in render(hybrid, "md").decode()
    for fmt in ("md", "html"):
        text = render(open_web, fmt).decode()
        assert "Section 6." not in text
        assert "Section 7." in text


def test_html_is_well_formed_and_escaped(hybrid: AuditReport) -> None:
    html = render(hybrid, "html").decode()
    assert html.startswith("<!doctype html>")
    checker = _Checker()
    checker.feed(html)
    assert checker.stack == []
    assert {"headline", "scope", "measured", "pods", "methodology", "pilot"} <= set(checker.ids)
    assert "<svg" in html
    assert "@page" in html
    assert "\U0001f680" not in html


def test_html_escapes_untrusted_text(hybrid: AuditReport) -> None:
    evil = hybrid.model_copy(
        update={
            "metadata": hybrid.metadata.model_copy(
                update={"company_name": "<script>alert(1)</script> & Co"}
            )
        }
    )
    html = render(evil, "html").decode()
    assert "<script>alert" not in html
    assert "&lt;script&gt;" in html


def test_json_round_trips(hybrid: AuditReport) -> None:
    data = json.loads(render(hybrid, "json"))
    again = AuditReport.model_validate(data)
    assert again.headline.measured_usd == hybrid.headline.measured_usd
    assert data["metadata"]["company_name"] == "Acme Media"
    assert data["pod_efficiency"] is not None


def test_markdown_escapes_pipes() -> None:
    from kotan_audit.reporting.document import Document, Section, Table

    doc = Document("T", "S", [], [Section("x", "X", None, [Table(["a|b"], [["1|2"]])])], "F")
    md = render_markdown(doc)
    assert "| a\\|b |" in md
    assert "| 1\\|2 |" in md


def test_document_is_emoji_free(hybrid: AuditReport) -> None:
    doc = build_document(hybrid)
    assert "\U0001f680" not in doc.subtitle


def test_formatting_helpers() -> None:
    assert fmt_usd(1234.567) == "$1,234.57"
    assert fmt_usd(0.004) == "< $0.01"
    assert fmt_usd(0) == "$0.00"
    assert fmt_usd(-2.5) == "-$2.50"
    assert fmt_cpm(None) == "—"
    assert fmt_pct(12.345) == "12.3%"
    assert strip_emoji("Great ✅ result \U0001f389!") == "Great result !"
    assert strip_emoji("plain · text — ok") == "plain · text — ok"
    with pytest.raises(EmojiError):
        assert_no_emoji("ok ⭐", where="x")


def test_parse_formats() -> None:
    assert parse_formats("json, Markdown,html,json") == ("json", "md", "html")
    with pytest.raises(ConfigurationError, match="unknown report format"):
        parse_formats("json,docx")
    with pytest.raises(ConfigurationError, match="at least one"):
        parse_formats(" , ")


def test_write_reports_and_pdf_fallback(
    hybrid: AuditReport, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing() -> None:
        raise PdfUnavailableError(pdf_module.PDF_INSTALL_HINT)

    monkeypatch.setattr(pdf_module, "_load", missing)
    result = write_reports(hybrid, str(tmp_path / "out"), parse_formats("json,md,html,pdf"))
    assert set(result.paths) == {"json", "md", "html"}
    assert not result.ok
    assert "pip install" in result.failures["pdf"]
    for path in result.paths.values():
        assert Path(path).stat().st_size > 1000


@pytest.mark.skipif(not pdf_available(), reason="WeasyPrint not installed")
def test_real_pdf(hybrid: AuditReport) -> None:  # pragma: no cover - environment dependent
    assert render(hybrid, "pdf").startswith(b"%PDF")
