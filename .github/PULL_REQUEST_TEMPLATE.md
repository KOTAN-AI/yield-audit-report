## Summary

<!-- What does this change do, and why? Link related issues (e.g. "Closes #123"). -->

## Type of change

- [ ] Bug fix
- [ ] New feature (analysis, adapter, report section, plugin seam)
- [ ] Refactor or internal improvement
- [ ] Documentation
- [ ] CI / packaging

## Checklist

- [ ] `uv run ruff check .` and `uv run ruff format --check .` pass
- [ ] `uv run mypy` passes (strict)
- [ ] `uv run pytest` passes, and new behaviour has tests
- [ ] Business logic lives in the SDK (`src/kotan_audit/`), not in CLI handlers
- [ ] Analytical changes include a test with a hand-computed expected value
- [ ] Report output contains no emojis, and any new assumption is recorded in the report's assumptions list
- [ ] No real publisher data, credentials, or secrets are included
- [ ] `CHANGELOG.md` updated under "Unreleased"
