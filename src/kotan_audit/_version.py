"""Installed package version (kept separate to avoid import cycles)."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("kotan-audit")
except PackageNotFoundError:  # running from a source tree without installation
    __version__ = "0.0.0+unknown"
