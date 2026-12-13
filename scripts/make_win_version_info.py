"""Generate a Windows PE VSVersionInfo resource file for PyInstaller."""

from __future__ import annotations

import sys
from pathlib import Path


TEMPLATE = """# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=(0, 3, 0, 0),
    prodvers=(0, 3, 0, 0),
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
          StringStruct(u'FileVersion', u'0.3.0.0'),
          StringStruct(u'InternalName', u'NoBorders'),
          StringStruct(u'LegalCopyright', u'Open Source (NoBorders)'),
          StringStruct(u'OriginalFilename', u'NoBorders.exe'),
          StringStruct(u'ProductName', u'NoBorders'),
          StringStruct(u'ProductVersion', u'0.3.0.0')
        ]
      )
    ]),
    VarFileInfo([VarStruct(u'Translation', [1033, 1200])])
  ]
)
"""


def write_version_info(out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(TEMPLATE, encoding="utf-8")
    return out_path


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("dist/version_info.txt")
    write_version_info(target)
