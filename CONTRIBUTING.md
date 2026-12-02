# Contributing to kotan-audit

Thank you for helping improve kotan-audit. This guide covers how to set up a development
environment, the standards every change must meet, and how to submit it.

## Development setup

We use [uv](https://docs.astral.sh/uv/). Python 3.10 to 3.13 are supported.

```bash
git clone https://github.com/KOTAN-AI/yield-audit-report.git
cd yield-audit-report
uv sync                 # creates .venv with runtime and dev dependencies
```

Prefer pip? `python -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"`.

## Checks (run before every pull request)

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy             # strict mode
uv run pytest
```

CI runs the same commands on Python 3.10, 3.11, 3.12, and 3.13.

## Design rules

1. **SDK first.** All ingestion, analytics, and rendering logic lives in `src/kotan_audit/`.
   CLI commands only parse arguments, call the SDK, and print results.
2. **Depend on ports, not implementations.** Core code uses the `Protocol` interfaces in
   `kotan_audit.ports`. Never import DuckDB outside the DuckDB backend and the analytics SQL
   it executes.
3. **Thread the context.** Public SDK functions accept `context: ExecutionContext | None = None`
   and pass the resolved context to storage, auth, and telemetry calls.
4. **Deterministic analytics.** The same inputs must always produce the same report. Use
   explicit ordering in SQL, fixed seeds in the synthetic generator, and no wall-clock values
   in computed results.
5. **Ground-truth tests.** Every analytical metric needs a unit test on a small, hand-built
   dataset whose expected value is computed by hand in the test.
6. **Disclose assumptions.** Any default, fallback, or exclusion applied during a run must be
   recorded in the report's assumptions or warnings list.
7. **Editorial standards.** Report text must be plain, professional English that an ad-ops
   engineer and an executive can both follow. No emojis anywhere in generated output.

## Data hygiene

Never commit real publisher logs, revenue figures, credentials, or personal data. Use
`kotan-audit generate-sample` or small hand-built fixtures in tests.

## Pull requests

* Keep each pull request focused on one change.
* Add an entry under "Unreleased" in `CHANGELOG.md`.
* Fill in the pull request template checklist.
* By contributing you agree your work is licensed under the Apache License 2.0.

## Releasing (maintainers)

1. Update `version` in `pyproject.toml` and move "Unreleased" notes in `CHANGELOG.md` under
   the new version.
2. Merge to `main`, then push a tag `vX.Y.Z` matching the version.
3. The `release.yml` workflow builds, tests, and publishes to PyPI via Trusted Publishing.
