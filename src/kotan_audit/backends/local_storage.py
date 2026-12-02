"""Default storage backend: the local filesystem."""

from __future__ import annotations

from pathlib import Path

from kotan_audit.context import ExecutionContext
from kotan_audit.errors import StorageError

__all__ = ["LocalFileStorageBackend"]

_FILE_SCHEME = "file://"


class LocalFileStorageBackend:
    """Reads and writes files on the local disk.

    Args:
        root: Optional base directory. When set, relative URIs resolve against
            it and any URI that resolves outside it (for example via ``..``) is
            rejected. When omitted, URIs resolve against the current directory
            with no confinement, which is the expected behaviour for a local CLI.
    """

    def __init__(self, root: str | Path | None = None) -> None:
        self._root = Path(root).expanduser().resolve() if root is not None else None

    @property
    def name(self) -> str:
        return "local"

    @property
    def root(self) -> Path | None:
        return self._root

    def _resolve(self, uri: str) -> Path:
        if not uri:
            raise StorageError("storage URI must be non-empty")
        raw = uri[len(_FILE_SCHEME) :] if uri.startswith(_FILE_SCHEME) else uri
        if "://" in raw:
            raise StorageError(
                f"LocalFileStorageBackend cannot handle remote URI {uri!r}; "
                "install a storage plugin for that scheme"
            )
        path = Path(raw).expanduser()
        if self._root is None:
            return path.resolve()
        resolved = (path if path.is_absolute() else self._root / path).resolve()
        if not resolved.is_relative_to(self._root):
            raise StorageError(f"URI {uri!r} resolves outside storage root {self._root}")
        return resolved

    def exists(self, context: ExecutionContext, uri: str) -> bool:
        return self._resolve(uri).exists()

    def read_bytes(self, context: ExecutionContext, uri: str) -> bytes:
        path = self._resolve(uri)
        try:
            return path.read_bytes()
        except OSError as exc:
            raise StorageError(f"cannot read {path}: {exc}") from exc

    def write_bytes(self, context: ExecutionContext, uri: str, data: bytes) -> str:
        path = self._resolve(uri)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        except OSError as exc:
            raise StorageError(f"cannot write {path}: {exc}") from exc
        return str(path)

    def local_path(self, context: ExecutionContext, uri: str) -> str:
        return str(self._resolve(uri))
