"""HTML renderer (Jinja2, autoescaped, print-friendly)."""

from __future__ import annotations

from functools import lru_cache

from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape

from kotan_audit.reporting._format import strip_emoji
from kotan_audit.reporting.document import Document

__all__ = ["render_html"]


@lru_cache(maxsize=1)
def _env() -> Environment:
    return Environment(
        loader=PackageLoader("kotan_audit.reporting", "templates"),
        autoescape=select_autoescape(["html", "j2"]),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )


def render_html(doc: Document, *, company: str) -> str:
    html = _env().get_template("report.html.j2").render(doc=doc, company=strip_emoji(company))
    return html.lstrip()
