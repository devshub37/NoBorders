"""Cross-platform release check, SHA-256 asset download, and in-place Windows updater."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import aiohttp

from .. import __version__

logger = logging.getLogger(__name__)

GITHUB_REPO = "devshub37/NoBorders"
DEFAULT_MANIFEST_URL = (
    os.environ.get("NOBORDERS_UPDATE_MANIFEST_URL")
    or f"https://github.com/{GITHUB_REPO}/releases/latest/download/noborders-release.json"
)
DEFAULT_WEB_OTA_MANIFEST_URL = (
    os.environ.get("NOBORDERS_WEB_OTA_MANIFEST_URL")
    or f"https://github.com/{GITHUB_REPO}/releases/download/web-ota/noborders-web-manifest.json"
)
DEFAULT_RELEASES_API_URL = (
    os.environ.get("NOBORDERS_RELEASES_API_URL")
    or f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
)
_RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"

PLATFORM_ASSET_FILENAMES: dict[str, str] = {
    "macos": "NoBorders-macOS.zip",
    "windows": "NoBorders-Windows.zip",
    "android": "NoBorders.apk",
    "ios": "NoBorders-iOS-Unsigned.ipa",
}

ANDROID_ABI_ASSET_FILENAMES: dict[str, str] = {
    "arm64-v8a": "NoBorders-arm64-v8a.apk",
    "armeabi-v7a": "NoBorders-armeabi-v7a.apk",
}


def current_platform_key() -> str:
    if sys.platform == "darwin":
        return "macos"
    if sys.platform == "win32":
        return "windows"
    return "linux"


def validate_update_url(url: str) -> str:
    parsed = urllib.parse.urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host:
        return url.strip()
    if parsed.scheme == "http" and host in {"127.0.0.1", "localhost", "::1"}:
        return url.strip()
    raise ValueError(f"Unsupported or insecure update URL: {url!r}")


def validate_github_release_url(
    url: str,
    allowed_loopback_origin: Optional[str] = None,
) -> str:
    clean = (url or "").strip()
    parsed = urllib.parse.urlparse(clean)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme == "https"
        and host == "github.com"
        and parsed.port is None
        and (
            parsed.path == f"/{GITHUB_REPO}/releases"
            or parsed.path.startswith(f"/{GITHUB_REPO}/releases/")
        )
    ):
        return clean
    if allowed_loopback_origin:
        origin = urllib.parse.urlparse(allowed_loopback_origin.strip())
        origin_host = (origin.hostname or "").lower()
        if (
            origin.scheme in {"http", "https"}
            and origin_host in {"127.0.0.1", "localhost", "::1"}
            and parsed.scheme == origin.scheme
            and host == origin_host
            and parsed.port == origin.port
        ):
            return clean
    raise ValueError(f"Update download URL must target official GitHub releases: {url!r}")


def parse_version_tuple(raw: str) -> tuple[tuple[int, ...], str]:
    cleaned = (raw or "").strip().lstrip("vV")
    if not cleaned:
        return (0,), ""
    core, _, pre = cleaned.partition("-")
    nums: list[int] = []
    for part in core.split("."):
        m = re.match(r"(\d+)", part.strip())
        nums.append(int(m.group(1)) if m else 0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums), pre.strip().lower()


def is_newer_version(current: str, candidate: str) -> bool:
    cur_nums, cur_pre = parse_version_tuple(current)
    cand_nums, cand_pre = parse_version_tuple(candidate)
    if cand_nums != cur_nums:
        return cand_nums > cur_nums
    if cur_pre and not cand_pre:
        return True
    if not cur_pre and cand_pre:
        return False
    return cand_pre > cur_pre


def normalize_version_str(raw: str) -> str:
    return (raw or "").strip().lstrip("vV").strip()


def should_notify_update(
    latest_version: str,
    skipped_version: str = "",
    last_notified_version: str = "",
) -> bool:
    clean = normalize_version_str(latest_version)
    if not clean:
        return False
    if normalize_version_str(skipped_version).lower() == clean.lower():
        return False
    if normalize_version_str(last_notified_version).lower() == clean.lower():
        return False
    return True


def should_prompt_update(
    latest_version: str,
    *,
    force: bool = False,
    skipped_version: str = "",
    dismissed_version: str = "",
) -> bool:
    clean = normalize_version_str(latest_version)
    if not clean:
        return False
    if force:
        return True
    if normalize_version_str(skipped_version).lower() == clean.lower():
        return False
    if normalize_version_str(dismissed_version).lower() == clean.lower():
        return False
    return True


def android_version_code_for_version(version_str: str) -> int:
    nums, _ = parse_version_tuple(version_str)
    major = nums[0] if len(nums) > 0 else 0
    minor = nums[1] if len(nums) > 1 else 0
    patch = nums[2] if len(nums) > 2 else 0
    return max(4, major * 10000 + minor * 100 + patch)


def read_project_version(pyproject_path: Optional[Path] = None) -> str:
    env_ver = os.environ.get("NOBORDERS_VERSION_NAME", "").strip().lstrip("vV")
    if env_ver:
        return env_ver
    candidates = [pyproject_path] if pyproject_path else [Path(__file__).resolve().parent.parent.parent / "pyproject.toml"]
    for p in candidates:
        if p and p.exists():
            m = re.search(r'^version\s*=\s*"([^"]+)"', p.read_text(encoding="utf-8"), re.M)
            if m:
                return m.group(1).strip()
    return __version__


@dataclass
class ReleaseAsset:
    filename: str
    url: str
    sha256: str = ""
    size: int = 0
    version_code: Optional[int] = None
    abis: dict[str, "ReleaseAsset"] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "filename": self.filename,
            "url": self.url,
            "sha256": self.sha256,
            "size": self.size,
        }
        if self.version_code is not None:
            out["version_code"] = self.version_code
        if self.abis:
            out["abis"] = {abi: asset.to_dict() for abi, asset in self.abis.items()}
        return out


@dataclass
class ReleaseInfo:
    version: str
    tag: str
    release_notes_url: str
    published_at: str = ""
    assets: dict[str, ReleaseAsset] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "tag": self.tag,
            "release_notes_url": self.release_notes_url,
            "published_at": self.published_at,
            "assets": {k: v.to_dict() for k, v in self.assets.items()},
        }


def _parse_manifest_payload(data: dict[str, Any]) -> ReleaseInfo:
    version = str(data.get("version") or data.get("tag") or "").strip().lstrip("vV")
    if not version:
        raise ValueError("Update manifest missing version")
    tag = str(data.get("tag") or f"v{version}")
    notes_url = str(data.get("release_notes_url") or _RELEASES_PAGE_URL)
    published_at = str(data.get("published_at") or "")
    assets: dict[str, ReleaseAsset] = {}
    raw_assets = data.get("assets") or {}
    if isinstance(raw_assets, dict):
        for key, item in raw_assets.items():
            if not isinstance(item, dict) or not item.get("url"):
                continue
            vc_raw = item.get("version_code")
            parsed_vc = int(vc_raw) if vc_raw is not None else None
            abis: dict[str, ReleaseAsset] = {}
            raw_abis = item.get("abis")
            if isinstance(raw_abis, dict):
                for abi_key, abi_item in raw_abis.items():
                    if not isinstance(abi_item, dict) or not abi_item.get("url"):
                        continue
                    norm_abi = str(abi_key).strip().lower()
                    if not norm_abi:
                        continue
                    abi_vc_raw = abi_item.get("version_code")
                    abis[norm_abi] = ReleaseAsset(
                        filename=str(abi_item.get("filename") or ANDROID_ABI_ASSET_FILENAMES.get(norm_abi, "")),
                        url=validate_update_url(str(abi_item["url"])),
                        sha256=str(abi_item.get("sha256") or "").strip().lower(),
                        size=int(abi_item.get("size") or 0),
                        version_code=int(abi_vc_raw) if abi_vc_raw is not None else parsed_vc,
                    )
            assets[str(key)] = ReleaseAsset(
                filename=str(item.get("filename") or PLATFORM_ASSET_FILENAMES.get(str(key), "")),
                url=validate_update_url(str(item["url"])),
                sha256=str(item.get("sha256") or "").strip().lower(),
                size=int(item.get("size") or 0),
                version_code=parsed_vc,
                abis=abis,
            )
    return ReleaseInfo(
        version=version,
        tag=tag,
        release_notes_url=notes_url,
        published_at=published_at,
        assets=assets,
    )


def _parse_github_release_payload(data: dict[str, Any]) -> ReleaseInfo:
    tag = str(data.get("tag_name") or "").strip()
    version = tag.lstrip("vV")
    if not version:
        raise ValueError("GitHub release missing tag_name")
    notes_url = str(data.get("html_url") or _RELEASES_PAGE_URL)
    published_at = str(data.get("published_at") or "")
    by_name = {
        str(a.get("name") or ""): a
        for a in (data.get("assets") or [])
        if isinstance(a, dict) and a.get("name") and a.get("browser_download_url")
    }
    assets: dict[str, ReleaseAsset] = {}
    for plat_key, fname in PLATFORM_ASSET_FILENAMES.items():
        item = by_name.get(fname)
        if not item:
            continue
        digest = str(item.get("digest") or "").strip()
        sha = digest.split(":", 1)[1].lower() if digest.lower().startswith("sha256:") else ""
        vc = android_version_code_for_version(version) if plat_key == "android" else None
        abis: dict[str, ReleaseAsset] = {}
        if plat_key == "android":
            for abi_key, abi_fname in ANDROID_ABI_ASSET_FILENAMES.items():
                abi_item = by_name.get(abi_fname)
                if not abi_item:
                    continue
                abi_digest = str(abi_item.get("digest") or "").strip()
                abi_sha = abi_digest.split(":", 1)[1].lower() if abi_digest.lower().startswith("sha256:") else ""
                abis[abi_key] = ReleaseAsset(
                    filename=abi_fname,
                    url=validate_update_url(str(abi_item["browser_download_url"])),
                    sha256=abi_sha,
                    size=int(abi_item.get("size") or 0),
                    version_code=vc,
                )
        assets[plat_key] = ReleaseAsset(
            filename=fname,
            url=validate_update_url(str(item["browser_download_url"])),
            sha256=sha,
            size=int(item.get("size") or 0),
            version_code=vc,
            abis=abis,
        )
    return ReleaseInfo(
        version=version,
        tag=tag or f"v{version}",
        release_notes_url=notes_url,
        published_at=published_at,
        assets=assets,
    )


async def fetch_latest_release(
    *,
    manifest_url: Optional[str] = None,
    api_url: Optional[str] = None,
    session: Optional[aiohttp.ClientSession] = None,
) -> ReleaseInfo:
    m_url = validate_update_url(
        manifest_url or os.environ.get("NOBORDERS_UPDATE_MANIFEST_URL") or DEFAULT_MANIFEST_URL
    )
    a_url = validate_update_url(
        api_url or os.environ.get("NOBORDERS_RELEASES_API_URL") or DEFAULT_RELEASES_API_URL
    )
    own_session = session is None
    sess = session or aiohttp.ClientSession(headers={"User-Agent": f"NoBorders/{__version__}"})
    try:
        timeout = aiohttp.ClientTimeout(total=12.0)
        try:
            async with sess.get(m_url, timeout=timeout, allow_redirects=True) as resp:
                if resp.status == 200:
                    payload = await resp.json(content_type=None)
                    if isinstance(payload, dict):
                        return _parse_manifest_payload(payload)
        except Exception as exc:
            logger.warning("Release manifest fetch failed (%s); falling back to GitHub API", exc)

        async with sess.get(
            a_url,
            timeout=timeout,
            headers={"Accept": "application/vnd.github+json"},
            allow_redirects=True,
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Update check failed (HTTP {resp.status})")
            payload = await resp.json(content_type=None)
            if not isinstance(payload, dict):
                raise ValueError("Invalid GitHub release payload")
            return _parse_github_release_payload(payload)
    finally:
        if own_session:
            await sess.close()


async def check_for_updates(
    current_version: Optional[str] = None,
    *,
    platform_key: Optional[str] = None,
    manifest_url: Optional[str] = None,
    api_url: Optional[str] = None,
    session: Optional[aiohttp.ClientSession] = None,
) -> dict[str, Any]:
    cur = (current_version or __version__).strip().lstrip("vV")
    plat = platform_key or current_platform_key()
    info = await fetch_latest_release(
        manifest_url=manifest_url,
        api_url=api_url,
        session=session,
    )
    asset = info.assets.get(plat)
    update_available = is_newer_version(cur, info.version)
    return {
        "current_version": cur,
        "latest_version": info.version,
        "tag": info.tag,
        "update_available": update_available,
        "release_notes_url": info.release_notes_url,
        "published_at": info.published_at,
        "platform": plat,
        "asset": asset.to_dict() if asset else None,
        "assets": {k: v.to_dict() for k, v in info.assets.items()},
        "checked_at": time.time(),
    }


async def download_verified_asset(
    url: str,
    dest_path: Path,
    *,
    expected_sha256: Optional[str] = None,
    require_sha256: bool = True,
    max_bytes: int = 512 * 1024 * 1024,
    progress_cb: Optional[Callable[[int, int], Any]] = None,
    session: Optional[aiohttp.ClientSession] = None,
) -> dict[str, Any]:
    safe_url = validate_update_url(url)
    exp = (expected_sha256 or "").strip().lower()
    if require_sha256:
        if not exp or not re.fullmatch(r"[0-9a-f]{64}", exp):
            raise ValueError("Missing or invalid expected SHA-256 checksum")
    elif exp and not re.fullmatch(r"[0-9a-f]{64}", exp):
        raise ValueError("Invalid expected SHA-256 checksum")
    dest_path = dest_path.expanduser().resolve()
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_path.with_name(dest_path.name + ".part")

    own_session = session is None
    sess = session or aiohttp.ClientSession(headers={"User-Agent": f"NoBorders/{__version__}"})
    hasher = hashlib.sha256()
    written = 0
    try:
        async with sess.get(safe_url, timeout=aiohttp.ClientTimeout(total=300.0), allow_redirects=True) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Download failed (HTTP {resp.status})")
            total = int(resp.content_length or 0)
            with part_path.open("wb") as fh:
                async for chunk in resp.content.iter_chunked(262_144):
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > max_bytes:
                        raise ValueError("Update archive exceeds maximum allowed size")
                    fh.write(chunk)
                    hasher.update(chunk)
                    if progress_cb is not None:
                        progress_cb(written, total)
        actual_sha = hasher.hexdigest().lower()
        if exp and actual_sha != exp:
            raise ValueError(f"SHA-256 verification failed (expected {exp[:12]}..., got {actual_sha[:12]}...)")
        os.replace(part_path, dest_path)
        return {"path": str(dest_path), "sha256": actual_sha, "size": written}
    except Exception:
        part_path.unlink(missing_ok=True)
        raise
    finally:
        if own_session:
            await sess.close()


def safe_extract_zip(
    zip_path: Path,
    dest_dir: Path,
    *,
    max_total_bytes: int = 1024 * 1024 * 1024,
    max_files: int = 10_000,
) -> Path:
    dest_root = dest_dir.expanduser().resolve()
    if dest_root.exists():
        shutil.rmtree(dest_root)
    dest_root.mkdir(parents=True, exist_ok=True)
    total_extracted = 0
    file_count = 0
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > max_files:
                raise ValueError(f"Update archive exceeds maximum file count ({len(infos)} > {max_files})")
            for info in infos:
                name = info.filename.replace("\\", "/")
                if not name or name.startswith("/"):
                    raise ValueError(f"Unsafe archive entry: {info.filename!r}")
                # Reject symlinks stored inside zip archives
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValueError(f"Symlink entries are not permitted in update archive: {info.filename!r}")
                target = (dest_root / name).resolve()
                if target != dest_root and dest_root not in target.parents:
                    raise ValueError(f"Archive path traversal rejected: {info.filename!r}")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                file_count += 1
                if file_count > max_files:
                    raise ValueError(f"Update archive exceeds maximum file count ({max_files})")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    while True:
                        chunk = src.read(262_144)
                        if not chunk:
                            break
                        total_extracted += len(chunk)
                        if total_extracted > max_total_bytes:
                            raise ValueError("Update archive exceeds maximum uncompressed size")
                        dst.write(chunk)
    except Exception:
        shutil.rmtree(dest_root, ignore_errors=True)
        raise
    return dest_root


def find_windows_update_root(staged_dir: Path) -> Path:
    root = staged_dir.resolve()
    if (root / "NoBorders.exe").is_file():
        return root
    nested = root / "NoBorders"
    if (nested / "NoBorders.exe").is_file():
        return nested
    for exe in root.rglob("NoBorders.exe"):
        if exe.is_file():
            return exe.parent
    raise FileNotFoundError("Updated NoBorders.exe not found inside archive")


def stage_windows_update(
    zip_path: Path,
    app_dir: Path,
    target_exe: Path,
    pid: int,
    state_dir: Path,
) -> Path:
    """Extract a verified Windows update zip and write a detached atomic PowerShell swap script."""
    updates_dir = state_dir.expanduser().resolve() / "updates"
    updates_dir.mkdir(parents=True, exist_ok=True)
    staged_dir = updates_dir / "staged"
    tmp_stage_dir = updates_dir / f".staged.tmp.{os.getpid()}.{secrets.token_hex(4)}"
    old_stage_dir = updates_dir / f".staged.old.{os.getpid()}.{secrets.token_hex(4)}"
    moved_old = False
    try:
        extracted = safe_extract_zip(zip_path, tmp_stage_dir)
        find_windows_update_root(extracted)
        if staged_dir.exists():
            os.replace(staged_dir, old_stage_dir)
            moved_old = True
        os.replace(tmp_stage_dir, staged_dir)
        update_root = find_windows_update_root(staged_dir)
    except Exception:
        if moved_old and old_stage_dir.exists() and not staged_dir.exists():
            try:
                os.replace(old_stage_dir, staged_dir)
            except OSError:
                pass
        raise
    finally:
        if tmp_stage_dir.exists():
            shutil.rmtree(tmp_stage_dir, ignore_errors=True)
        if old_stage_dir.exists():
            shutil.rmtree(old_stage_dir, ignore_errors=True)

    def _ps_quote(p: Path) -> str:
        return "'" + str(p.resolve()).replace("'", "''") + "'"

    ps_script = updates_dir / "apply_update.ps1"
    ps_body = f"""$ErrorActionPreference = 'Stop'
$ParentPid = {int(pid)}
$SourceDir = {_ps_quote(update_root)}
$AppDir = {_ps_quote(app_dir)}
$TargetExe = {_ps_quote(target_exe)}
$StageRoot = {_ps_quote(staged_dir)}
$ZipFile = {_ps_quote(zip_path)}
$NewDir = "$AppDir.new.$PID"
$BakDir = "$AppDir.bak.$PID"
$AppParent = Split-Path -Parent $AppDir
$AppLeaf = Split-Path -Leaf $AppDir

for ($i = 0; $i -lt 120; $i++) {{
  if (-not (Get-Process -Id $ParentPid -ErrorAction SilentlyContinue)) {{ break }}
  Start-Sleep -Milliseconds 250
}}
Start-Sleep -Milliseconds 350

Get-ChildItem -LiteralPath $AppParent -Filter "$AppLeaf.new.*" -Force -ErrorAction SilentlyContinue | ForEach-Object {{
  Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue
}}
Get-ChildItem -LiteralPath $AppParent -Filter "$AppLeaf.bak.*" -Force -ErrorAction SilentlyContinue | ForEach-Object {{
  Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue
}}

New-Item -ItemType Directory -Path $NewDir -Force | Out-Null
try {{
  Copy-Item -Path (Join-Path $SourceDir '*') -Destination $NewDir -Recurse -Force -ErrorAction Stop
}} catch {{
  Remove-Item -LiteralPath $NewDir -Recurse -Force -ErrorAction SilentlyContinue
  throw
}}

for ($attempt = 0; $attempt -lt 20; $attempt++) {{
  $MovedOld = $false
  try {{
    if (Test-Path -LiteralPath $AppDir) {{
      Move-Item -LiteralPath $AppDir -Destination $BakDir -Force -ErrorAction Stop
      $MovedOld = $true
    }}
    Move-Item -LiteralPath $NewDir -Destination $AppDir -Force -ErrorAction Stop
    break
  }} catch {{
    if ($MovedOld -and (Test-Path -LiteralPath $BakDir) -and -not (Test-Path -LiteralPath $AppDir)) {{
      try {{ Move-Item -LiteralPath $BakDir -Destination $AppDir -Force -ErrorAction Stop }} catch {{}}
    }}
    if ($attempt -eq 19) {{
      Remove-Item -LiteralPath $NewDir -Recurse -Force -ErrorAction SilentlyContinue
      throw
    }}
    Start-Sleep -Milliseconds 400
  }}
}}

Remove-Item -LiteralPath $BakDir -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $StageRoot -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $ZipFile -Force -ErrorAction SilentlyContinue
Start-Process -FilePath $TargetExe -WorkingDirectory $AppDir
"""
    ps_script.write_text(ps_body, encoding="utf-8")
    return ps_script


def launch_windows_updater(script_path: Path) -> None:
    creationflags = 0
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(script_path),
        ],
        close_fds=True,
        creationflags=creationflags,
    )


def build_release_manifests(
    *,
    version: str,
    tag: str,
    artifacts_dir: Path,
    repo: str = GITHUB_REPO,
    published_at: Optional[str] = None,
    android_version_code: Optional[int] = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build (noborders-release.json, noborders-altstore.json) dicts from staged CI artifacts."""
    ver = version.strip().lstrip("vV")
    clean_tag = tag.strip() or f"v{ver}"
    pub = published_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    vc = android_version_code if android_version_code is not None else android_version_code_for_version(ver)

    def _sha256_file(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for block in iter(lambda: fh.read(262_144), b""):
                h.update(block)
        return h.hexdigest().lower()

    assets: dict[str, Any] = {}
    for plat_key, fname in PLATFORM_ASSET_FILENAMES.items():
        candidate = artifacts_dir / fname
        if not candidate.is_file():
            for match in artifacts_dir.rglob(fname):
                if match.is_file():
                    candidate = match
                    break
        if not candidate.is_file():
            continue
        item: dict[str, Any] = {
            "filename": fname,
            "url": f"https://github.com/{repo}/releases/download/{clean_tag}/{fname}",
            "sha256": _sha256_file(candidate),
            "size": candidate.stat().st_size,
        }
        if plat_key == "android":
            item["version_code"] = vc
            abi_items: dict[str, dict[str, Any]] = {}
            for abi_key, abi_fname in ANDROID_ABI_ASSET_FILENAMES.items():
                abi_candidate = artifacts_dir / abi_fname
                if not abi_candidate.is_file():
                    for match in artifacts_dir.rglob(abi_fname):
                        if match.is_file():
                            abi_candidate = match
                            break
                if not abi_candidate.is_file():
                    continue
                abi_items[abi_key] = {
                    "filename": abi_fname,
                    "url": f"https://github.com/{repo}/releases/download/{clean_tag}/{abi_fname}",
                    "sha256": _sha256_file(abi_candidate),
                    "size": abi_candidate.stat().st_size,
                    "version_code": vc,
                }
            if abi_items:
                item["abis"] = abi_items
        assets[plat_key] = item

    release_manifest = {
        "schema": 1,
        "version": ver,
        "tag": clean_tag,
        "published_at": pub,
        "release_notes_url": f"https://github.com/{repo}/releases/tag/{clean_tag}",
        "assets": assets,
    }

    ios_asset = assets.get("ios") or {
        "url": f"https://github.com/{repo}/releases/download/{clean_tag}/{PLATFORM_ASSET_FILENAMES['ios']}",
        "size": 0,
    }
    altstore_source = {
        "name": "NoBorders",
        "identifier": "com.noborders.source",
        "subtitle": "Zero-cloud local bridge for Mac, Windows, Android, and iPhone",
        "website": f"https://github.com/{repo}",
        "apps": [
            {
                "name": "NoBorders",
                "bundleIdentifier": "com.noborders.ios",
                "developerName": "NoBorders",
                "subtitle": "Browse and transfer files across your devices directly over Wi-Fi or Relay.",
                "localizedDescription": "NoBorders connects your iPhone cleanly to your Mac or Windows PC over local Wi-Fi, hotspot, or encrypted relay without cloud storage or accounts.",
                "versions": [
                    {
                        "version": ver,
                        "date": pub,
                        "localizedDescription": f"Release {clean_tag}",
                        "downloadURL": ios_asset["url"],
                        "size": int(ios_asset.get("size") or 0),
                        "minOSVersion": "16.0",
                    }
                ],
            }
        ],
    }
    return release_manifest, altstore_source


# ---------------------------------------------------------------------------
# OTA Web Bundle Updater (noborders/web/ hot updates without app version bump)
# ---------------------------------------------------------------------------

WEB_OTA_REQUIRED_FILES: tuple[str, ...] = (
    "index.html",
    "app.js",
    "app.css",
    "player.html",
    "js/api.js",
)
_WEB_BUNDLE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")
_WEB_OTA_MAX_BYTES = 32 * 1024 * 1024


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(262_144), b""):
            h.update(chunk)
    return h.hexdigest().lower()


@dataclass
class WebBundleInfo:
    version: str
    url: str
    sha256: str
    size: int = 0
    min_hub_version: str = ""
    base_hub_version: str = ""
    published_at: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "url": self.url,
            "sha256": self.sha256,
            "size": self.size,
            "min_hub_version": self.min_hub_version,
            "base_hub_version": self.base_hub_version,
            "published_at": self.published_at,
            "notes": self.notes,
        }


def _safe_bundle_dir_name(version: str, sha256: str) -> str:
    slug = _WEB_BUNDLE_ID_RE.sub("-", (version or "bundle").strip()).strip(".-")[:40] or "bundle"
    return f"{slug}-{sha256[:12]}"


def _web_ota_root(state_dir: Path) -> Path:
    return state_dir.expanduser().resolve() / "web_ota"


def _parse_web_bundle_manifest(data: dict[str, Any]) -> WebBundleInfo:
    version = str(data.get("version") or "").strip().lstrip("vV")
    url = str(data.get("url") or "").strip()
    sha = str(data.get("sha256") or "").strip().lower()
    if not version:
        raise ValueError("Web OTA manifest missing version")
    if not url:
        raise ValueError("Web OTA manifest missing url")
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("Web OTA manifest missing or invalid 64-hex sha256")
    safe_url = validate_update_url(url)
    min_hub = str(data.get("min_hub_version") or "").strip().lstrip("vV")
    base_hub = str(data.get("base_hub_version") or "").strip().lstrip("vV")
    return WebBundleInfo(
        version=version,
        url=safe_url,
        sha256=sha,
        size=int(data.get("size") or 0),
        min_hub_version=min_hub,
        base_hub_version=base_hub,
        published_at=str(data.get("published_at") or ""),
        notes=str(data.get("notes") or ""),
    )


def validate_web_bundle_dir(bundle_dir: Path) -> bool:
    """Return True only when bundle_dir contains a complete, safe NoBorders web bundle."""
    try:
        root = bundle_dir.expanduser().resolve()
    except OSError:
        return False
    if not root.is_dir():
        return False
    for rel in WEB_OTA_REQUIRED_FILES:
        target = root / rel
        if not target.is_file() or target.is_symlink():
            return False
        try:
            resolved = target.resolve()
        except OSError:
            return False
        if resolved != root and root not in resolved.parents:
            return False
    return True


def resolve_active_web_dir(
    state_dir: Path,
    bundled_dir: Path,
    *,
    hub_version: Optional[str] = None,
) -> tuple[Path, dict[str, Any]]:
    """Return (active_web_dir, metadata), falling back to bundled_dir if OTA is missing/stale/incompatible."""
    cur_hub = (hub_version or __version__).strip().lstrip("vV")
    fallback_meta: dict[str, Any] = {
        "source": "bundled",
        "version": cur_hub,
        "bundled_version": cur_hub,
        "sha256": "",
        "min_hub_version": "",
        "base_hub_version": cur_hub,
        "installed_at": 0.0,
    }
    ota_root = _web_ota_root(state_dir)
    active_file = ota_root / "active.json"
    if not active_file.is_file():
        return bundled_dir, fallback_meta
    try:
        raw = json.loads(active_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return bundled_dir, fallback_meta
        bundle_name = str(raw.get("bundle_name") or "").strip()
        if not bundle_name or "/" in bundle_name or "\\" in bundle_name or bundle_name in {".", ".."}:
            return bundled_dir, fallback_meta
        bundles_root = (ota_root / "bundles").resolve()
        bundle_dir = (bundles_root / bundle_name).resolve()
        if bundles_root not in bundle_dir.parents:
            return bundled_dir, fallback_meta
        if not validate_web_bundle_dir(bundle_dir):
            return bundled_dir, fallback_meta
        min_hub = str(raw.get("min_hub_version") or "").strip().lstrip("vV")
        if min_hub and is_newer_version(cur_hub, min_hub):
            return bundled_dir, fallback_meta
        base_hub = str(raw.get("base_hub_version") or "").strip().lstrip("vV")
        installed_for_hub = str(raw.get("installed_for_hub") or "").strip().lstrip("vV")
        # If the user upgraded the native app beyond the hub version this OTA targeted,
        # prefer the newer bundled web assets so upgrades never regress UI.
        if base_hub and is_newer_version(base_hub, cur_hub):
            return bundled_dir, fallback_meta
        if not base_hub and installed_for_hub and is_newer_version(installed_for_hub, cur_hub):
            return bundled_dir, fallback_meta
        return bundle_dir, {
            "source": "ota",
            "version": str(raw.get("version") or "ota"),
            "bundled_version": cur_hub,
            "sha256": str(raw.get("sha256") or ""),
            "min_hub_version": min_hub,
            "base_hub_version": base_hub,
            "installed_at": float(raw.get("installed_at") or 0.0),
            "notes": str(raw.get("notes") or ""),
            "bundle_name": bundle_name,
        }
    except Exception:
        return bundled_dir, fallback_meta


async def fetch_web_bundle_manifest(
    *,
    manifest_url: Optional[str] = None,
    session: Optional[aiohttp.ClientSession] = None,
) -> WebBundleInfo:
    m_url = validate_update_url(
        manifest_url or os.environ.get("NOBORDERS_WEB_OTA_MANIFEST_URL") or DEFAULT_WEB_OTA_MANIFEST_URL
    )
    own_session = session is None
    sess = session or aiohttp.ClientSession(headers={"User-Agent": f"NoBorders/{__version__}"})
    try:
        timeout = aiohttp.ClientTimeout(total=12.0)
        async with sess.get(m_url, timeout=timeout, allow_redirects=True) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Web OTA manifest fetch failed (HTTP {resp.status})")
            payload = await resp.json(content_type=None)
            if not isinstance(payload, dict):
                raise ValueError("Invalid Web OTA manifest payload")
            return _parse_web_bundle_manifest(payload)
    finally:
        if own_session:
            await sess.close()


async def check_web_bundle_update(
    state_dir: Path,
    bundled_dir: Path,
    *,
    hub_version: Optional[str] = None,
    manifest_url: Optional[str] = None,
    session: Optional[aiohttp.ClientSession] = None,
) -> dict[str, Any]:
    cur_hub = (hub_version or __version__).strip().lstrip("vV")
    _, active = resolve_active_web_dir(state_dir, bundled_dir, hub_version=cur_hub)
    info = await fetch_web_bundle_manifest(manifest_url=manifest_url, session=session)
    compatible = True
    incompatible_reason = ""
    if info.min_hub_version and is_newer_version(cur_hub, info.min_hub_version):
        compatible = False
        incompatible_reason = f"Requires Hub {info.min_hub_version} or newer (current: {cur_hub})"
    elif info.base_hub_version and is_newer_version(info.base_hub_version, cur_hub):
        compatible = False
        incompatible_reason = f"Bundled UI for Hub {cur_hub} is newer than OTA target {info.base_hub_version}"

    same_as_active = active.get("source") == "ota" and active.get("sha256") == info.sha256
    update_available = compatible and not same_as_active
    return {
        "ok": True,
        "checked_at": time.time(),
        "compatible": compatible,
        "incompatible_reason": incompatible_reason,
        "update_available": update_available,
        "active": active,
        "available": info.to_dict(),
    }


async def install_web_bundle_update(
    state_dir: Path,
    bundled_dir: Path,
    *,
    manifest_url: Optional[str] = None,
    bundle_info: Optional[WebBundleInfo] = None,
    hub_version: Optional[str] = None,
    session: Optional[aiohttp.ClientSession] = None,
) -> dict[str, Any]:
    cur_hub = (hub_version or __version__).strip().lstrip("vV")
    info = bundle_info or await fetch_web_bundle_manifest(manifest_url=manifest_url, session=session)
    if info.min_hub_version and is_newer_version(cur_hub, info.min_hub_version):
        raise ValueError(f"Web bundle {info.version} requires Hub {info.min_hub_version}+ (current: {cur_hub})")
    if info.base_hub_version and is_newer_version(info.base_hub_version, cur_hub):
        raise ValueError(f"Installed Hub {cur_hub} is newer than Web bundle target {info.base_hub_version}")

    ota_root = _web_ota_root(state_dir)
    downloads_dir = ota_root / "downloads"
    bundles_root = ota_root / "bundles"
    bundles_root.mkdir(parents=True, exist_ok=True)
    bundle_name = _safe_bundle_dir_name(info.version, info.sha256)
    target_dir = (bundles_root / bundle_name).resolve()
    if bundles_root.resolve() not in target_dir.parents:
        raise ValueError("Invalid web bundle target path")

    zip_path = downloads_dir / f"{bundle_name}.zip"
    if not target_dir.exists() or not validate_web_bundle_dir(target_dir):
        await download_verified_asset(
            info.url,
            zip_path,
            expected_sha256=info.sha256,
            require_sha256=True,
            max_bytes=_WEB_OTA_MAX_BYTES,
            session=session,
        )
        tmp_extract = bundles_root / f".tmp.{bundle_name}.{os.getpid()}.{secrets.token_hex(4)}"
        old_target = bundles_root / f".old.{bundle_name}.{os.getpid()}.{secrets.token_hex(4)}"
        try:
            safe_extract_zip(zip_path, tmp_extract)
            src_root = tmp_extract
            if not validate_web_bundle_dir(src_root) and validate_web_bundle_dir(tmp_extract / "web"):
                src_root = tmp_extract / "web"
            if not validate_web_bundle_dir(src_root):
                missing = [r for r in WEB_OTA_REQUIRED_FILES if not (src_root / r).is_file()]
                raise ValueError(f"Web OTA bundle missing required files: {missing}")
            if target_dir.exists():
                os.replace(target_dir, old_target)
            os.replace(src_root, target_dir)
        finally:
            if tmp_extract.exists():
                shutil.rmtree(tmp_extract, ignore_errors=True)
            if old_target.exists():
                shutil.rmtree(old_target, ignore_errors=True)
            zip_path.unlink(missing_ok=True)

    active_file = ota_root / "active.json"
    tmp_active = ota_root / f".active.tmp.{os.getpid()}.{secrets.token_hex(4)}"
    record = {
        "bundle_name": bundle_name,
        "version": info.version,
        "sha256": info.sha256,
        "size": info.size,
        "min_hub_version": info.min_hub_version,
        "base_hub_version": info.base_hub_version,
        "installed_for_hub": cur_hub,
        "notes": info.notes,
        "installed_at": time.time(),
    }
    try:
        tmp_active.write_text(json.dumps(record, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp_active, 0o600)
        except OSError:
            pass
        os.replace(tmp_active, active_file)
    finally:
        if tmp_active.exists():
            tmp_active.unlink(missing_ok=True)

    candidates = [
        p for p in bundles_root.iterdir()
        if p.is_dir() and not p.name.startswith(".") and p.name != bundle_name
    ]
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in candidates[1:]:
        shutil.rmtree(stale, ignore_errors=True)

    _, active_meta = resolve_active_web_dir(state_dir, bundled_dir, hub_version=cur_hub)
    return {"ok": True, "updated": True, "active": active_meta}


def reset_web_bundle_to_bundled(
    state_dir: Path,
    bundled_dir: Path,
    *,
    hub_version: Optional[str] = None,
) -> dict[str, Any]:
    ota_root = _web_ota_root(state_dir)
    active_file = ota_root / "active.json"
    active_file.unlink(missing_ok=True)
    _, active_meta = resolve_active_web_dir(state_dir, bundled_dir, hub_version=hub_version)
    return {"ok": True, "reset": True, "active": active_meta}


def build_web_bundle(
    web_dir: Path,
    out_zip: Path,
    out_manifest: Path,
    *,
    version: str,
    url: str,
    min_hub_version: str = "",
    base_hub_version: Optional[str] = None,
    notes: str = "",
) -> dict[str, Any]:
    """Package noborders/web/ (excluding APK binaries and dotfiles) into a verified OTA zip + manifest."""
    src_root = web_dir.expanduser().resolve()
    if not validate_web_bundle_dir(src_root):
        raise ValueError(f"Source directory is not a valid NoBorders web bundle: {src_root}")
    out_zip = out_zip.expanduser().resolve()
    out_manifest = out_manifest.expanduser().resolve()
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    out_manifest.parent.mkdir(parents=True, exist_ok=True)

    files = sorted(
        p for p in src_root.rglob("*")
        if p.is_file()
        and not p.is_symlink()
        and not any(part.startswith(".") for part in p.relative_to(src_root).parts)
        and p.suffix.lower() != ".apk"
    )
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in files:
            rel = file_path.relative_to(src_root).as_posix()
            zinfo = zipfile.ZipInfo(rel, date_time=(2026, 1, 1, 0, 0, 0))
            zinfo.compress_type = zipfile.ZIP_DEFLATED
            zinfo.external_attr = 0o644 << 16
            zf.writestr(zinfo, file_path.read_bytes())

    digest = _file_sha256(out_zip)
    size = out_zip.stat().st_size
    manifest = {
        "version": version.strip().lstrip("vV"),
        "url": url.strip(),
        "sha256": digest,
        "size": size,
        "min_hub_version": min_hub_version.strip().lstrip("vV"),
        "base_hub_version": (base_hub_version or __version__).strip().lstrip("vV"),
        "published_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "notes": notes.strip(),
        "file_count": len(files),
    }
    out_manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest
