"""Compatibility shim re-exporting Hub CLI symbols from `noborders.hub.cli`."""

from __future__ import annotations

from ..hub.cli import _run, main, parse_args

__all__ = ["_run", "main", "parse_args"]

if __name__ == "__main__":
    main()
