"""PyInstaller frozen entry point for the NoBorders Windows Desktop app."""

from __future__ import annotations

import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    _root = str(Path(__file__).resolve().parent.parent)
    if _root not in sys.path:
        sys.path.insert(0, _root)

from noborders.windows.app import main  # noqa: E402

if __name__ == "__main__":
    main()
