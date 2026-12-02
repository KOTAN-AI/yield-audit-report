# kotan-audit

**Find out how much programmatic revenue your floors, bidders, and ad pods are leaving on the table.**

`kotan-audit` is an open-source Python SDK and CLI that audits historical auction logs for
yield leakage across Open Web display/video and CTV/FAST ad-pod inventory. It normalizes
Prebid/GAM or SSAI auction exports into a canonical schema, runs a deterministic analysis on
a local DuckDB engine, and produces an executive-ready leakage report in JSON, Markdown,
HTML, and PDF.

> **Status: alpha (0.1.0).** All report sections, ingestion adapters, renderers, and the CLI
> are implemented. Interfaces may still change before 1.0.

---

## What the report covers

| Section | Question it answers | Type |
| :--- | :--- | :--- |
| 1. Headline | How much was left on the table, as USD and share of revenue? | Measured + estimated |
| 2. Price-rejected bids | Which floors turned away bids that would have paid more? | Measured |
| 3. Bid landscape | Where do bids land relative to the floor? | Measured |
| 4. Bid shading | How much are buyers shading down to predictable floors? | Estimated |
| 5. Bidder and demand-path health | Which SSPs time out, lose post-auction, or add little? Which DSP seats pay differently by path? | Measured |
| 6. CTV/FAST pod efficiency | How well are pods filled by slot position? (CTV only) | Measured |
| 7. Static floor pacing | Are floors too high off-peak or too low at peak? | Measured |
| 8. Ranked opportunities | What should we fix first? | Consolidated |
| 9. Data quality and reconciliation | Can these numbers be trusted? | Validation |
| 10. Methodology, assumptions, limitations | Exactly how was this computed, and what does it not prove? | Disclosure |
| 11. Proposed A/B pilot | How would we validate the lift? (optional) | Proposal |

## Quickstart

The `uvx` and `pip` commands below work once a release is published to PyPI; until then,
use the local clone instructions.

### Run without installing (uvx)

```bash
uvx kotan-audit --version
uvx kotan-audit demo --type hybrid --output-dir ./demo_out
```

### Install from PyPI

```bash
pip install kotan-audit            # or: uv add kotan-audit
pip install "kotan-audit[pdf]"     # adds PDF output (requires system Pango libraries)
```

### Work from a local clone

```bash
git clone https://github.com/KOTAN-AI/yield-audit-report.git
cd yield-audit-report
uv sync                            # or: pip install -e ".[dev]"
uv run kotan-audit --version
uv run pytest
uv build
```

### Audit your own logs

```bash
kotan-audit run \
  --auctions auctions.parquet --bids bids.parquet --impressions impressions.parquet \
  --ssp-fees ssp_fees.csv --reported-revenue reported_revenue.csv \
  --adapter canonical --output-dir ./out --formats json,md,html
```

Other adapters:

```bash
kotan-audit run --prebid prebid_events.parquet --gam NetworkImpressions.csv --ssp-fees ssp_fees.csv
kotan-audit run --ctv-log springserve_auctions.parquet --ssp-fees ssp_fees.csv --formats json,html,pdf
kotan-audit validate --auctions auctions.parquet --bids bids.parquet --impressions impressions.parquet
kotan-audit generate-sample --type ctv --days 30 --layout native --output-dir ./synthetic_data
```

Run `kotan-audit <command> --help` for every option. Exit codes: `0` success, `1` the run
finished but found problems (validation errors, or a requested format could not be written),
`2` invalid usage or unreadable inputs.

PDF output needs `pip install "kotan-audit[pdf]"` plus the Pango system library
(`brew install pango` or `apt-get install libpango-1.0-0 libpangoft2-1.0-0`). Without it,
the other formats are still written and the HTML report prints cleanly to PDF from a browser.

Inputs may be Parquet, CSV, or JSONL. See [docs/canonical-schema.md](docs/canonical-schema.md)
for every canonical column, accepted aliases, and the native Prebid/GAM and CTV log layouts.

## SDK usage

Every capability is available from Python; the CLI is a thin wrapper.

```python
from kotan_audit import (
    AnalysisConfig,
    AuditInputs,
    ExecutionContext,
    SyntheticConfig,
    generate_sample,
    run_audit,
)

# Generate a deterministic synthetic dataset (or point AuditInputs at your own logs).
dataset = generate_sample("./synthetic_data", SyntheticConfig(inventory="hybrid", days=30))

report = run_audit(
    dataset.to_inputs(),  # or AuditInputs(auctions=..., bids=..., ...)
    config=AnalysisConfig(company_name="Example Media"),
    context=ExecutionContext(actor_id="notebook"),  # optional; defaults to local tenant
)
print(report.headline.executive_takeaway)
for opportunity in report.opportunities.rows:
    print(opportunity.rank, opportunity.leak_type, opportunity.segment)
```

`report` is a fully typed Pydantic model (`AuditReport`); `report.model_dump_json()` gives
the structured JSON form of every section, assumption, and warning.

## Architecture

`kotan-audit` follows a Ports and Adapters (hexagonal) design so the open-source core runs
locally with zero configuration while every infrastructure concern can be swapped out.

```
            +-------------------- kotan_audit (SDK) --------------------+
 CLI  --->  |  ingestion adapters -> canonical tables -> analytics ->    |
 (thin)     |  report model -> renderers (JSON / MD / HTML / PDF)        |
            |                                                            |
            |  depends only on ports (typing.Protocol):                  |
            |    ExecutionBackend   StorageBackend   AuthProvider        |
            |    TelemetryHook      IngestionAdapter                     |
            +--------------------------+---------------------------------+
                                       |
            open-source defaults       |      enterprise / third-party plugins
            DuckDBExecutionBackend     |      Spark, ClickHouse, Trino, Ray
            LocalFileStorageBackend    |      S3, GCS, Azure Blob
            NoOpAuthProvider           |      SSO / RBAC
            NoOpTelemetryHook          |      OpenTelemetry, audit logs, billing
```

* **Ports** live in `kotan_audit.ports`.
* **Execution context.** Every SDK entry point accepts `context: ExecutionContext | None`
  carrying `tenant_id`, `actor_id`, `scopes`, and `trace_id`. It defaults to a local
  single-tenant context.
* **Plugins.** Packages register implementations through the `kotan_audit.plugins`
  entry-point group:

  ```toml
  [project.entry-points."kotan_audit.plugins"]
  acme = "acme_kotan.plugin:register"
  ```

  ```python
  def register(registry):
      registry.execution_backends.register("clickhouse", ClickHouseBackend.from_settings)
  ```

  Select implementations with environment variables (see [`.env.example`](.env.example)),
  e.g. `KOTAN_AUDIT_EXECUTION_BACKEND=clickhouse`. Run `kotan-audit plugins` to list what is
  registered. A broken plugin is logged and skipped; it never prevents the core from running.

## Limitations of the open-source edition

Please read these before acting on a report.

* **Historical analysis only.** The audit describes what happened in the log period. It is
  not a revenue forecast.
* **Estimates are estimates.** Bid-shading leakage (Section 4) is a counterfactual estimate
  from observational data. Only a live randomized A/B test can confirm the lift.
* **Single-node scale.** The default DuckDB backend runs on one machine. It processes data
  larger than memory by spilling to disk, but very large multi-month, multi-property logs
  may need a distributed execution backend.
* **Input quality bounds output quality.** Missing floors, missing SSP fee schedules, or
  incomplete ad-server logs reduce what can be measured. Every such gap is disclosed in
  Sections 9 and 10 of the report.
* **No authentication or multi-user isolation.** The default auth provider allows every
  action, and data stays on local disk. Do not expose the SDK as a shared service without
  installing an `AuthProvider` and a tenant-aware `StorageBackend`.
* **No data leaves your machine.** The default telemetry hook discards all events.

## Roadmap

Ideas under consideration (contributions welcome):

* Additional adapters (Prebid Server auction logs, FreeWheel MRM, Pubstack exports).
* Multi-currency bid prices (today bids are assumed to be in USD).
* Configurable segment definitions beyond placement, device, and country.

See [CHANGELOG.md](CHANGELOG.md) for what has shipped.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## License

Apache License 2.0. See [LICENSE](LICENSE).
