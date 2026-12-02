"""Small helpers shared by the built-in ingestion adapters."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from kotan_audit.errors import IngestionError

__all__ = ["check_roles"]


def check_roles(
    adapter: str,
    sources: Mapping[str, str],
    required: Iterable[str],
    accepted: Iterable[str],
) -> None:
    """Fail fast with a helpful message when input roles do not fit the adapter."""
    accepted_set = tuple(accepted)
    missing = [r for r in required if not sources.get(r)]
    unexpected = sorted(r for r in sources if r not in accepted_set)
    problems: list[str] = []
    if missing:
        problems.append(f"missing input(s): {', '.join(missing)}")
    if unexpected:
        problems.append(f"unsupported input(s): {', '.join(unexpected)}")
    if problems:
        raise IngestionError(
            f"adapter '{adapter}' {'; '.join(problems)}. It accepts: {', '.join(accepted_set)}."
        )
