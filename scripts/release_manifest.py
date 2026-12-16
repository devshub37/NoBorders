"""Generate noborders-release.json and noborders-altstore.json during CI releases."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from noborders.core.updater import (  # noqa: E402
    android_version_code_for_version,
    build_release_manifests,
    read_project_version,
)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Generate NoBorders release and AltStore manifests")
    parser.add_argument("--version", default="")
    parser.add_argument("--tag", default="")
    parser.add_argument("--artifacts-dir", type=Path, required=True)
    parser.add_argument("--out-manifest", type=Path, required=True)
    parser.add_argument("--out-altstore", type=Path, required=True)
    parser.add_argument("--android-version-code", type=int, default=None)
    args = parser.parse_args(argv)

    version = (args.version or read_project_version()).strip().lstrip("vV")
    tag = (args.tag or f"v{version}").strip()
    vc = args.android_version_code or android_version_code_for_version(version)

    release_manifest, altstore = build_release_manifests(
        version=version,
        tag=tag,
        artifacts_dir=args.artifacts_dir,
        android_version_code=vc,
    )
    args.out_manifest.parent.mkdir(parents=True, exist_ok=True)
    args.out_manifest.write_text(json.dumps(release_manifest, indent=2), encoding="utf-8")
    args.out_altstore.parent.mkdir(parents=True, exist_ok=True)
    args.out_altstore.write_text(json.dumps(altstore, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
