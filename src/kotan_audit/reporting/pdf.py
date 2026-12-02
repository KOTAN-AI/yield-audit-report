"""PDF renderer: the HTML report rendered by WeasyPrint (optional dependency)."""

from __future__ import annotations

from typing import Any

from kotan_audit.errors import ConfigurationError

__all__ = ["PDF_INSTALL_HINT", "PdfUnavailableError", "pdf_available", "render_pdf"]

PDF_INSTALL_HINT = (
    "PDF output needs the optional WeasyPrint renderer. Install it with "
    '`pip install "kotan-audit[pdf]"` (or `uv tool install "kotan-audit[pdf]"`). WeasyPrint '
    "also needs the Pango system library: `brew install pango` on macOS, "
    "`apt-get install libpango-1.0-0 libpangoft2-1.0-0` on Debian/Ubuntu (on Apple Silicon "
    "Homebrew you may also need `export DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib`). See "
    "https://doc.courtbouillon.org/weasyprint/stable/first_steps.html. "
    "The HTML report prints to PDF from any browser in the meantime."
)


class PdfUnavailableError(ConfigurationError):
    """WeasyPrint or its system libraries are not installed."""


def _load() -> Any:
    try:
        import weasyprint
    except Exception as exc:  # ImportError, or OSError when system libraries are missing
        raise PdfUnavailableError(f"{PDF_INSTALL_HINT} (Details: {exc})") from exc
    return weasyprint


def pdf_available() -> bool:
    try:
        _load()
    except PdfUnavailableError:
        return False
    return True


def render_pdf(html: str) -> bytes:
    """Render HTML to PDF bytes.

    Raises:
        PdfUnavailableError: with installation guidance when WeasyPrint is unusable.
    """
    weasyprint = _load()
    data = weasyprint.HTML(string=html).write_pdf()
    if not isinstance(data, bytes):  # pragma: no cover - defensive
        raise PdfUnavailableError("WeasyPrint did not return PDF bytes.")
    return data
