from __future__ import annotations

import dataclasses

import pytest

from kotan_audit.context import ExecutionContext, resolve_context


def test_defaults_are_local_single_tenant() -> None:
    ctx = ExecutionContext()
    assert ctx.tenant_id == "local"
    assert ctx.actor_id == "cli"
    assert ctx.scopes == frozenset()
    assert ctx.is_local
    assert len(ctx.trace_id) == 32


def test_trace_ids_are_unique() -> None:
    assert ExecutionContext().trace_id != ExecutionContext().trace_id


def test_is_immutable() -> None:
    ctx = ExecutionContext()
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.tenant_id = "other"  # type: ignore[misc]


def test_scopes_coerced_to_frozenset() -> None:
    ctx = ExecutionContext(scopes={"audit:run"})  # type: ignore[arg-type]
    assert isinstance(ctx.scopes, frozenset)
    assert ctx.has_scope("audit:run")
    assert hash(ctx)


def test_with_scopes_and_child() -> None:
    ctx = ExecutionContext(tenant_id="acme", scopes=frozenset({"a"}))
    widened = ctx.with_scopes(["b"])
    assert widened.scopes == frozenset({"a", "b"})
    assert widened.trace_id == ctx.trace_id
    child = ctx.child()
    assert child.tenant_id == "acme"
    assert child.trace_id != ctx.trace_id


@pytest.mark.parametrize("field", ["tenant_id", "actor_id", "trace_id"])
def test_rejects_blank_identifiers(field: str) -> None:
    with pytest.raises(ValueError, match=field):
        ExecutionContext(**{field: "  "})  # type: ignore[arg-type]


def test_resolve_context() -> None:
    ctx = ExecutionContext(tenant_id="acme")
    assert resolve_context(ctx) is ctx
    assert resolve_context(None).tenant_id == "local"
