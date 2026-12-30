#!/usr/bin/env python3
"""Package noborders/web/ into a SHA-256-verified OTA web bundle and manifest."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from noborders import __version__
from noborders.core.updater import GITHUB_REPO, build_web_bundle


def main() -> int:
    parser = argparse.ArgumentParser(description="Build NoBorders OTA web bundle zip + manifest")
    parser.add_argument("--web-dir", type=Path, default=REPO_ROOT / "noborders" / "web")
    parser.add_argument("--version", required=True, help="Web bundle version (e.g. 2026.12.30-abc1234)")
    parser.add_argument(
        "--url",
        default=f"https://github.com/{GITHUB_REPO}/releases/download/web-ota/noborders-web-bundle.zip",
        help="HTTPS download URL embedded in the manifest",
    )
    parser.add_argument("--min-hub-version", default=__version__)
    parser.add_argument("--base-hub-version", default=__version__)
    parser.add_argument("--notes", default="")
    parser.add_argument("--out-zip", type=Path, default=REPO_ROOT / "dist" / "noborders-web-bundle.zip")
    parser.add_argument("--out-manifest", type=Path, default=REPO_ROOT / "dist" / "noborders-web-manifest.json")
    args = parser.parse_args()

    manifest = build_web_bundle(
        args.web_dir,
        args.out_zip,
        args.out_manifest,
        version=args.version,
        url=args.url,
        min_hub_version=args.min_hub_version,
        base_hub_version=args.base_hub_version,
        notes=args.notes,
    )
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
