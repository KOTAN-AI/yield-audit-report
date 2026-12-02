"""Keep generated documentation in sync with the code it describes."""

from __future__ import annotations

from pathlib import Path

from kotan_audit.ingestion.ctv import CTV_COLUMNS
from kotan_audit.ingestion.prebid_gam import GAM_COLUMNS, PREBID_COLUMNS
from kotan_audit.schema import CANONICAL_TABLES

ROOT = Path(__file__).resolve().parents[1]


def test_schema_doc_lists_every_column_and_alias() -> None:
    doc = (ROOT / "docs" / "canonical-schema.md").read_text()
    for spec in CANONICAL_TABLES.values():
        assert f"## `{spec.name}`" in doc
        for col in spec.columns:
            assert f"| `{col.name}` |" in doc, col.name
            for alias in col.aliases:
                assert f"`{alias}`" in doc, alias
    for mapping in (PREBID_COLUMNS, GAM_COLUMNS, CTV_COLUMNS):
        for names in mapping.values():
            for name in names:
                assert f"`{name}`" in doc, name


def test_readme_links_resolve() -> None:
    readme = (ROOT / "README.md").read_text()
    for target in (
        "docs/canonical-schema.md",
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "CODE_OF_CONDUCT.md",
        "SECURITY.md",
        "LICENSE",
        ".env.example",
    ):
        assert f"({target})" in readme, target
        assert (ROOT / target).exists(), target
