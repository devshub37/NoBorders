"""Atomically bump or verify NoBorders version literals across all release targets."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")
SEMVER_INLINE = r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?"
ALL_APPS: tuple[str, ...] = ("python", "android", "ios", "macos", "website")


def parse_semver(raw: str) -> tuple[str, int]:
    """Validate semver (stripping optional leading v/V) and return (clean_ver, version_code)."""
    cleaned = (raw or "").strip().lstrip("vV").strip()
    match = SEMVER_RE.fullmatch(cleaned)
    if not match:
        raise SystemExit(f"Invalid semver version: {raw!r}")
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    code = max(4, major * 10000 + minor * 100 + patch)
    return cleaned, code


def _read_current_pyproject_version(root: Path) -> str:
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        raise SystemExit(f"Missing pyproject.toml at {pyproject}")
    text = pyproject.read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    if not m:
        raise SystemExit(f"Missing project version in {pyproject}")
    clean, _ = parse_semver(m.group(1))
    return clean


@dataclass(frozen=True)
class SiteSpec:
    name: str
    app: str
    candidates: tuple[str, ...]
    transform: Callable[[str, str, int], tuple[str, int]]
    check_stale_code: bool = False
    optional: bool = False


def _sub_required(
    text: str,
    pattern: re.Pattern[str],
    repl: str,
    *,
    site_name: str,
    min_count: int = 1,
    exact_count: int | None = None,
) -> tuple[str, int]:
    new_text, count = pattern.subn(repl, text)
    if exact_count is not None and count != exact_count:
        raise SystemExit(
            f"[{site_name}] Expected {exact_count} match(es) for {pattern.pattern!r}, found {count}"
        )
    if count < min_count:
        raise SystemExit(
            f"[{site_name}] Expected at least {min_count} match(es) for {pattern.pattern!r}, found {count}"
        )
    return new_text, count


def _build_sites() -> list[SiteSpec]:
    def _pyproject(text: str, ver: str, _code: int) -> tuple[str, int]:
        return _sub_required(
            text,
            re.compile(r'^(version\s*=\s*")([^"]+)(")', re.M),
            rf"\g<1>{ver}\g<3>",
            site_name="pyproject.toml",
            exact_count=1,
        )

    def _init_py(text: str, ver: str, _code: int) -> tuple[str, int]:
        return _sub_required(
            text,
            re.compile(r'^(__version__\s*=\s*")([^"]+)(")', re.M),
            rf"\g<1>{ver}\g<3>",
            site_name="noborders/__init__.py",
            exact_count=1,
        )

    def _android_gradle(text: str, ver: str, code: int) -> tuple[str, int]:
        out, c1 = _sub_required(
            text,
            re.compile(r"(versionCode\s*=(?:[^\n]*\n){1,5}\s*\?:\s*)(\d+)"),
            rf"\g<1>{code}",
            site_name="build.gradle.kts (versionCode)",
            exact_count=1,
        )
        out, c2 = _sub_required(
            out,
            re.compile(r'(versionName\s*=(?:[^\n]*\n){1,5}\s*\?:\s*")([^"]+)(")'),
            rf"\g<1>{ver}\g<3>",
            site_name="build.gradle.kts (versionName)",
            exact_count=1,
        )
        return out, c1 + c2

    def _android_runtime(text: str, ver: str, code: int) -> tuple[str, int]:
        out, c1 = _sub_required(
            text,
            re.compile(rf'(\?:\s*")({SEMVER_INLINE})(")'),
            rf"\g<1>{ver}\g<3>",
            site_name="Android runtime versionName fallback",
            min_count=1,
        )
        out, c2 = _sub_required(
            out,
            re.compile(rf'(")({SEMVER_INLINE})("\s+to\s+)(\d+)(L)'),
            rf"\g<1>{ver}\g<3>{code}\g<5>",
            site_name="Android runtime catch fallback",
            min_count=1,
        )
        return out, c1 + c2

    def _ios_plist(text: str, ver: str, code: int) -> tuple[str, int]:
        out, c1 = _sub_required(
            text,
            re.compile(r"(<key>CFBundleShortVersionString</key>\s*<string>)([^<]+)(</string>)"),
            rf"\g<1>{ver}\g<3>",
            site_name="Info.plist (CFBundleShortVersionString)",
            exact_count=1,
        )
        out, c2 = _sub_required(
            out,
            re.compile(r"(<key>CFBundleVersion</key>\s*<string>)([^<]+)(</string>)"),
            rf"\g<1>{code}\g<3>",
            site_name="Info.plist (CFBundleVersion)",
            exact_count=1,
        )
        return out, c1 + c2

    def _ios_runtime(text: str, ver: str, _code: int) -> tuple[str, int]:
        out, c1 = _sub_required(
            text,
            re.compile(rf'(\?\?\s*")({SEMVER_INLINE})(")'),
            rf"\g<1>{ver}\g<3>",
            site_name="iOS runtime infoDictionary fallback",
            min_count=1,
        )
        out, c2 = _sub_required(
            out,
            re.compile(rf'(return\s+raw\.isEmpty\s*\?\s*")({SEMVER_INLINE})("\s*:\s*raw)'),
            rf"\g<1>{ver}\g<3>",
            site_name="iOS runtime empty fallback",
            min_count=1,
        )
        return out, c1 + c2

    def _macos_runtime(text: str, ver: str, _code: int) -> tuple[str, int]:
        out, c1 = _sub_required(
            text,
            re.compile(rf'(\?\?\s*")({SEMVER_INLINE})(")'),
            rf"\g<1>{ver}\g<3>",
            site_name="macOS runtime infoDictionary fallback",
            min_count=1,
        )
        out, c2 = _sub_required(
            out,
            re.compile(rf'(return\s+cleaned\.isEmpty\s*\?\s*")({SEMVER_INLINE})("\s*:\s*cleaned)'),
            rf"\g<1>{ver}\g<3>",
            site_name="macOS runtime empty fallback",
            min_count=1,
        )
        return out, c1 + c2

    def _website_html(text: str, ver: str, _code: int) -> tuple[str, int]:
        return _sub_required(
            text,
            re.compile(rf"\b([vV])({SEMVER_INLINE})(?![\d.])"),
            rf"\g<1>{ver}",
            site_name="website/index.html",
            min_count=1,
        )

    def _readme_md(text: str, ver: str, _code: int) -> tuple[str, int]:
        return _sub_required(
            text,
            re.compile(rf"(##\s+What's New in\s+`[vV])({SEMVER_INLINE})(`)"),
            rf"\g<1>{ver}\g<3>",
            site_name="README.md",
            exact_count=1,
        )

    return [
        SiteSpec("pyproject", "python", ("pyproject.toml",), _pyproject),
        SiteSpec("python_init", "python", ("noborders/__init__.py",), _init_py),
        SiteSpec("android_gradle", "android", ("mobile/android/app/build.gradle.kts",), _android_gradle, check_stale_code=True),
        SiteSpec(
            "android_runtime",
            "android",
            (
                "mobile/android/app/src/main/java/com/noborders/app/network/AppUpdater.kt",
                "mobile/android/app/src/main/java/com/noborders/app/network/HybridConnectionManager.kt",
            ),
            _android_runtime,
            check_stale_code=True,
        ),
        SiteSpec("ios_plist", "ios", ("mobile/ios/NoBorders/Info.plist",), _ios_plist, check_stale_code=True),
        SiteSpec(
            "ios_runtime",
            "ios",
            (
                "mobile/ios/NoBorders/Network/AppUpdater.swift",
                "mobile/ios/NoBorders/Network/HybridConnectionManager.swift",
            ),
            _ios_runtime,
        ),
        SiteSpec(
            "macos_runtime",
            "macos",
            (
                "noborders/mac/app/HubApiClient.swift",
                "noborders/mac/app/NoBordersHubClient.swift",
            ),
            _macos_runtime,
        ),
        SiteSpec("website_html", "website", ("website/index.html",), _website_html),
        SiteSpec("readme_md", "python", ("README.md",), _readme_md, optional=True),
    ]


def apps_for_changed_files(changed_files: list[str]) -> list[str]:
    """Map changed repo-relative paths to affected app keys in canonical order."""
    selected: set[str] = set()
    for raw in changed_files:
        path = raw.strip().replace("\\", "/").lstrip("./")
        if not path:
            continue
        if path.startswith("mobile/android/"):
            selected.add("android")
        elif path.startswith("mobile/ios/"):
            selected.add("ios")
        elif path == "noborders/mac/app/make_icon.py":
            selected.update(("python", "macos"))
        elif path.startswith("noborders/mac/app/") or path in {"scripts/build-mac-app.sh", "scripts/hub_entry.py"}:
            selected.add("macos")
        elif path.startswith("noborders/windows/") or path in {"scripts/windows_entry.py", "scripts/make_win_version_info.py"}:
            selected.add("python")
        elif (
            path.startswith(("noborders/core/", "noborders/hub/", "noborders/mac/", "noborders/web/"))
            or path in {"pyproject.toml", "noborders/__init__.py"}
        ):
            selected.update(("python", "macos"))
        elif path.startswith("noborders/"):
            selected.add("python")
        elif path.startswith("website/"):
            selected.add("website")
    return [app for app in ALL_APPS if app in selected]


def detect_changed_apps(root: Path, since_ref: str | None = None) -> tuple[str, list[str]]:
    """Inspect git diff against since_ref (default: latest v* tag) plus working tree."""
    root = root.resolve()
    ref = (since_ref or "").strip()
    if not ref:
        tag_proc = subprocess.run(
            ["git", "describe", "--tags", "--abbrev=0", "--match", "v*"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if tag_proc.returncode == 0 and tag_proc.stdout.strip():
            ref = tag_proc.stdout.strip()
        else:
            ref = "HEAD~1"

    changed: list[str] = []
    diff_proc = subprocess.run(
        ["git", "diff", "--name-only", f"{ref}..HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if diff_proc.returncode == 0:
        changed.extend(diff_proc.stdout.splitlines())
    wt_proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if wt_proc.returncode == 0:
        for line in wt_proc.stdout.splitlines():
            if len(line) >= 4:
                entry = line[3:].strip()
                if " -> " in entry:
                    entry = entry.split(" -> ", 1)[1].strip()
                changed.append(entry)
    return ref, apps_for_changed_files(changed)


def _parse_apps_arg(raw: str | None) -> list[str] | None:
    if raw is None or not raw.strip():
        return None
    parts = [p.strip().lower() for p in raw.split(",") if p.strip()]
    if "all" in parts:
        return list(ALL_APPS)
    unknown = [p for p in parts if p not in ALL_APPS]
    if unknown:
        raise SystemExit(
            f"Unknown app(s): {', '.join(unknown)}. Valid choices: {', '.join(ALL_APPS)}, all."
        )
    return [app for app in ALL_APPS if app in parts]


def _resolve_site_path(root: Path, spec: SiteSpec) -> Path:
    for rel in spec.candidates:
        candidate = root / rel
        if candidate.is_file():
            return candidate
    joined = " or ".join(spec.candidates)
    raise SystemExit(f"[{spec.name}] Could not locate target file ({joined}) under {root}")


def _atomic_write_text(path: Path, content: str) -> None:
    mode = path.stat().st_mode & 0o777
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def run_bump(
    target_version: str | None,
    *,
    root: Path = Path("."),
    dry_run: bool = False,
    check: bool = False,
    apps: list[str] | None = None,
    changed: bool = False,
    since_ref: str | None = None,
) -> int:
    root = root.resolve()
    previous_ver = _read_current_pyproject_version(root)
    _, previous_code = parse_semver(previous_ver)

    selected_apps: set[str] | None = set(apps) if apps is not None else None
    if changed:
        ref_used, detected = detect_changed_apps(root, since_ref=since_ref)
        sys.stdout.write(
            f"Changed apps since {ref_used}: {', '.join(detected) if detected else 'none'}\n"
        )
        if not detected:
            return 0
        selected_apps = set(detected) if selected_apps is None else (selected_apps & set(detected))
        if not selected_apps:
            sys.stdout.write("No matching apps to update.\n")
            return 0

    if target_version is None:
        if not check:
            raise SystemExit("Version argument <x.y.z> is required unless --check is specified.")
        target_ver = previous_ver
        target_code = previous_code
    else:
        target_ver, target_code = parse_semver(target_version)

    sites = [s for s in _build_sites() if selected_apps is None or s.app in selected_apps]
    planned: list[tuple[SiteSpec, Path, str, str]] = []
    mismatches: list[str] = []

    for spec in sites:
        try:
            path = _resolve_site_path(root, spec)
        except SystemExit:
            if spec.optional:
                continue
            raise
        orig = path.read_text(encoding="utf-8")
        updated, _count = spec.transform(orig, target_ver, target_code)
        planned.append((spec, path, orig, updated))
        if check and updated != orig:
            mismatches.append(str(path.relative_to(root)))

    # Verify zero stale previous-version / previous-code literals remain when bumping,
    # and check AppUpdateDecisionTest.kt when android is included.
    test_kt = root / "mobile/android/app/src/test/java/com/noborders/app/network/AppUpdateDecisionTest.kt"
    stale_errors: list[str] = []

    if target_ver != previous_ver:
        stale_ver_re = re.compile(rf"(?<![\d.]){re.escape(previous_ver)}(?![\d.])")
        stale_code_re = re.compile(rf"\b{previous_code}\b")
        for spec, path, _orig, updated in planned:
            if stale_ver_re.search(updated):
                stale_errors.append(
                    f"Stale version {previous_ver!r} remains in {path.relative_to(root)}"
                )
            if spec.check_stale_code and previous_code != target_code and stale_code_re.search(updated):
                stale_errors.append(
                    f"Stale version code {previous_code} remains in {path.relative_to(root)}"
                )
        if (selected_apps is None or "android" in selected_apps) and test_kt.is_file():
            kt_text = test_kt.read_text(encoding="utf-8")
            if stale_ver_re.search(kt_text):
                stale_errors.append(
                    f"Stale version {previous_ver!r} remains in {test_kt.relative_to(root)}"
                )

    if check:
        if mismatches:
            sys.stderr.write(
                f"Version check failed for {target_ver} (code {target_code}); out-of-sync sites:\n"
                + "\n".join(f"  - {m}" for m in mismatches)
                + "\n"
            )
            return 1
        if stale_errors:
            sys.stderr.write("\n".join(stale_errors) + "\n")
            return 1
        scope_label = (
            f" ({', '.join(a for a in ALL_APPS if a in selected_apps)})"
            if selected_apps is not None
            else ""
        )
        sys.stdout.write(f"OK: all version sites{scope_label} match {target_ver} (code={target_code}).\n")
        return 0

    if stale_errors:
        sys.stderr.write("\n".join(stale_errors) + "\n")
        return 1

    changed_paths: list[Path] = []
    for _spec, path, orig, updated in planned:
        if updated != orig:
            changed_paths.append(path)
            if not dry_run:
                _atomic_write_text(path, updated)

    mode_label = "[dry-run] " if dry_run else ""
    sys.stdout.write(
        f"{mode_label}Version {target_ver} (code={target_code}): "
        f"{len(changed_paths)} file(s) {'would be ' if dry_run else ''}updated.\n"
    )
    for path in changed_paths:
        sys.stdout.write(f"  - {path.relative_to(root)}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bump or verify NoBorders version across targets.")
    parser.add_argument("version", nargs="?", help="Target semver version (e.g. 0.5.0 or v0.5.0)")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root directory",
    )
    parser.add_argument(
        "--apps",
        default=None,
        help=f"Comma-separated apps to bump/check ({', '.join(ALL_APPS)}, all)",
    )
    parser.add_argument(
        "--changed",
        action="store_true",
        help="Detect changed apps since --since (default: latest v* tag) and bump/check only them",
    )
    parser.add_argument(
        "--since",
        default=None,
        help="Git ref to diff against when using --changed (default: latest v* tag)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without modifying files")
    parser.add_argument("--check", action="store_true", help="Verify version sites match target (or pyproject.toml)")
    args = parser.parse_args(argv)
    return run_bump(
        args.version,
        root=args.root,
        dry_run=args.dry_run,
        check=args.check,
        apps=_parse_apps_arg(args.apps),
        changed=args.changed,
        since_ref=args.since,
    )


if __name__ == "__main__":
    raise SystemExit(main())
