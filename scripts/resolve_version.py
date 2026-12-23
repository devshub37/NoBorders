"""Resolve canonical NoBorders release version and build code for CI and packaging."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")
PYPROJECT_VERSION_RE = re.compile(r'^version\s*=\s*"([^"]+)"', re.M)


def parse_semver(raw: str) -> tuple[int, int, int, str]:
    """Validate and parse a semver string (optional leading v/V stripped)."""
    cleaned = (raw or "").strip().lstrip("vV").strip()
    match = SEMVER_RE.fullmatch(cleaned)
    if not match:
        raise SystemExit(f"Invalid NoBorders semver version: {raw!r}")
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    prerelease = match.group(4) or ""
    return major, minor, patch, prerelease


def compute_version_code(version: str) -> int:
    """Compute Android versionCode / Apple CFBundleVersion from semver."""
    major, minor, patch, _ = parse_semver(version)
    return max(4, major * 10000 + minor * 100 + patch)


def read_pyproject_version(pyproject_path: Path) -> str:
    """Read and validate [project].version from pyproject.toml."""
    if not pyproject_path.is_file():
        raise SystemExit(f"pyproject.toml not found: {pyproject_path}")
    text = pyproject_path.read_text(encoding="utf-8")
    match = PYPROJECT_VERSION_RE.search(text)
    if not match:
        raise SystemExit(f"Missing project version in {pyproject_path}")
    ver = match.group(1).strip().lstrip("vV").strip()
    parse_semver(ver)
    return ver


def resolve_version(
    *,
    ref: str = "",
    ref_name: str = "",
    pyproject_path: Path = Path("pyproject.toml"),
) -> dict[str, str | int]:
    """Resolve NOBORDERS_VERSION_NAME, NOBORDERS_VERSION_CODE, NOBORDERS_BUNDLE_VERSION."""
    clean_ref = (ref or "").strip()
    if clean_ref.lower().startswith("refs/tags/v"):
        raw = (ref_name or "").strip()
        if not raw:
            raw = clean_ref.removeprefix("refs/tags/")
        version_name = raw.lstrip("vV").strip()
        parse_semver(version_name)
    else:
        version_name = read_pyproject_version(pyproject_path)

    code = compute_version_code(version_name)
    return {
        "NOBORDERS_VERSION_NAME": version_name,
        "NOBORDERS_VERSION_CODE": code,
        "NOBORDERS_BUNDLE_VERSION": code,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve NoBorders release version and build code.")
    parser.add_argument("--ref", default="", help="Git ref (e.g. refs/tags/v0.4.2)")
    parser.add_argument("--ref-name", default="", help="Git ref name (e.g. v0.4.2)")
    parser.add_argument(
        "--pyproject",
        type=Path,
        default=Path("pyproject.toml"),
        help="Path to pyproject.toml (default: pyproject.toml)",
    )
    parser.add_argument(
        "--github-env",
        default=os.environ.get("GITHUB_ENV", ""),
        help="Path to GitHub Actions GITHUB_ENV file (default: $GITHUB_ENV if set)",
    )
    parser.add_argument(
        "--format",
        choices=("env", "json"),
        default="env",
        help="Output format (default: env)",
    )
    args = parser.parse_args(argv)

    resolved = resolve_version(
        ref=args.ref,
        ref_name=args.ref_name,
        pyproject_path=args.pyproject,
    )

    github_env = (args.github_env or "").strip()
    if github_env:
        env_path = Path(github_env)
        env_path.parent.mkdir(parents=True, exist_ok=True)
        with env_path.open("a", encoding="utf-8", newline="\n") as fh:
            for key, val in resolved.items():
                fh.write(f"{key}={val}\n")

    if args.format == "json":
        sys.stdout.write(json.dumps(resolved) + "\n")
    else:
        for key, val in resolved.items():
            sys.stdout.write(f"{key}={val}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
