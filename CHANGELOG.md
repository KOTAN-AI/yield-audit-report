# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Project scaffolding: `src/` layout, `py.typed`, PEP 621 `pyproject.toml` (hatchling),
  `uv` support, and the `kotan-audit` console script.
- `ExecutionContext`: immutable tenant, actor, scopes, and trace context with a local
  single-tenant default.
- Ports (`typing.Protocol`): `ExecutionBackend`, `StorageBackend`, `AuthProvider`,
  `TelemetryHook`, `IngestionAdapter`.
- Open-source defaults: `DuckDBExecutionBackend`, `LocalFileStorageBackend`,
  `NoOpAuthProvider`, `NoOpTelemetryHook`, `LoggingTelemetryHook`, and a fault-isolating
  `CompositeTelemetryHook`.
- Plugin registry with entry-point discovery (`kotan_audit.plugins` group), protocol
  validation, and failure isolation.
- `Settings` loaded from `KOTAN_AUDIT_*` environment variables.
- `AuditServices` bundle resolving configured implementations, with telemetry spans.
- Canonical schema registry (`kotan_audit.schema`): enums, column specs with aliases and
  defaults, and Pydantic record models for every canonical and reference table. Adds an
  optional `bid_requests` table (exact bid rate) and an `impressions.is_gross_clearing` flag.
- Ingestion adapters that build canonical tables inside DuckDB (out-of-core):
  `CanonicalAdapter` (Parquet/CSV/JSONL; files, globs, or directories), `PrebidGAMAdapter`
  (Prebid analytics events joined to GAM Data Transfer via `hb_auction_id` key-values), and
  `CTVLogAdapter` (single-table SpringServe/Publica-style pod logs).
- Reference data loading: `ssp_fees.csv`, `reported_revenue.csv`, and FX rates.
- `validate_inputs` / `validate_canonical`: schema, enum, join-key, duplicate, orphan,
  negative-value, CTV completeness, FX, and fee-schedule checks with severities.
- Seeded synthetic generator (`generate_sample`) for Open Web, CTV/FAST, and hybrid
  inventory, in canonical or native vendor layouts, with Parquet, CSV, or JSONL output.
- DuckDB analytical engine (`run_audit`, `analyze`) producing a Pydantic `AuditReport` for
  every v3 report section: audit metadata and headline with a deterministic executive
  takeaway; measured floor leakage (CTV valued in eCPM30 over spot length); bid landscape
  buckets; fill-rate-adjusted counterfactual bid shading (25th percentile and median);
  SSP health and DSP supply-path arbitrage; CTV pod and slot efficiency; static floor pacing
  versus peak and off-peak demand; ranked yield opportunities; data quality and revenue
  reconciliation; methodology with run-specific assumptions and limitations; and an optional
  A/B pilot proposal. Configurable through `AnalysisConfig`.
- Reproducible results: analysis numerics are stored as fixed-point DECIMAL so parallel
  aggregation yields identical reports on every run.
- Report renderers (`write_reports`, `render`): structured JSON, Markdown, print-ready HTML
  (Jinja2, autoescaped, landscape print CSS, inline SVG bid-landscape chart), and PDF via the
  optional `[pdf]` extra (WeasyPrint) with a clear installation hint when unavailable. A
  shared document model keeps wording identical across formats; Section 6 renders only for
  CTV inventory; a "Scope, Assumptions, and Limitations" callout follows the headline.
- Zero-emoji guarantee: emojis are stripped from all report text (including user-supplied
  names) and every rendered output is verified emoji-free.
- Full CLI: `run`, `validate` (exit 1 on errors, `--json`), `generate-sample`, `demo`, and
  `plugins`; adapter inferred from the inputs given; `--fx-rate`, `--config`,
  `--company-name`, `--report-date`, `--include-pilot-proposal/--no-pilot-proposal`.
- `run_demo` SDK entry point behind `kotan-audit demo`.
- `docs/canonical-schema.md`, generated from the schema registry and adapter column maps,
  with a test that keeps it in sync with the code.
- Release workflow concurrency guard (one publish at a time, never cancelled mid-run).
- Repository hygiene: contributing guide, code of conduct, security policy, issue and pull
  request templates, CI (ruff, mypy strict, pytest on Python 3.10 to 3.13, build smoke test),
  and a tag-triggered PyPI release workflow using Trusted Publishing.
