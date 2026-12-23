"""Generate a Windows PE VSVersionInfo resource file for PyInstaller."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path


def _read_version() -> tuple[str, tuple[int, int, int, int]]:
    raw = os.environ.get("NOBORDERS_VERSION_NAME", "").strip().lstrip("vV")
    if not raw:
        pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
        if pyproject.exists():
            m = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"), re.M)
            if m:
                raw = m.group(1).strip()
    if not raw:
        init_py = Path(__file__).resolve().parent.parent / "noborders" / "__init__.py"
        if init_py.exists():
            m = re.search(r'^__version__\s*=\s*"([^"]+)"', init_py.read_text(encoding="utf-8"), re.M)
            if m:
                raw = m.group(1).strip().lstrip("vV")
    if not raw:
        raise ValueError(
            "Could not resolve NoBorders version from NOBORDERS_VERSION_NAME, pyproject.toml, or noborders/__init__.py"
        )
    core = raw.split("-", 1)[0]
    nums: list[int] = []
    for part in core.split("."):
        m = re.match(r"(\d+)", part.strip())
        nums.append(int(m.group(1)) if m else 0)
    while len(nums) < 4:
        nums.append(0)
    ver_quad = (nums[0], nums[1], nums[2], nums[3])
    ver_str = ".".join(str(x) for x in ver_quad)
    return ver_str, ver_quad


def write_version_info(out_path: Path) -> Path:
    ver_str, ver_quad = _read_version()
    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={ver_quad},
    prodvers={ver_quad},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        u'040904B0',
        [
          StringStruct(u'CompanyName', u'NoBorders'),
          StringStruct(u'FileDescription', u'NoBorders Desktop Storage & Clipboard Hub'),
          StringStruct(u'FileVersion', u'{ver_str}'),
          StringStruct(u'InternalName', u'NoBorders'),
          StringStruct(u'LegalCopyright', u'Open Source (NoBorders)'),
          StringStruct(u'OriginalFilename', u'NoBorders.exe'),
          StringStruct(u'ProductName', u'NoBorders'),
          StringStruct(u'ProductVersion', u'{ver_str}')
        ]
      )
    ]),
    VarFileInfo([VarStruct(u'Translation', [1033, 1200])])
  ]
)
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8")
    return out_path


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("dist/version_info.txt")
    write_version_info(target)
