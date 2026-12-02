from __future__ import annotations

from collections.abc import Iterator

import pytest

from kotan_audit.plugins import reset_registry


@pytest.fixture(autouse=True)
def _isolate_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each test gets a fresh process registry and no stray KOTAN_AUDIT_* env vars."""
    import os

    for key in list(os.environ):
        if key.startswith("KOTAN_AUDIT_"):
            monkeypatch.delenv(key)
    reset_registry()
    yield
    reset_registry()
