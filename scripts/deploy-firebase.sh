#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

INCLUDE_APPS="${INCLUDE_APPS:-0}"
RELEASE_TAG=""

for arg in "$@"; do
  if [ "$arg" = "--with-apps" ]; then
    INCLUDE_APPS=1
  else
    RELEASE_TAG="$arg"
  fi
done

DL_DIR="website/downloads"
HOST_BASE="https://noboders.web.app/downloads"

if [ "$INCLUDE_APPS" = "1" ]; then
  mkdir -p "$DL_DIR"
  if [ -n "$RELEASE_TAG" ]; then
    gh release download "$RELEASE_TAG" --dir "$DL_DIR" --clobber
  else
    gh release download --dir "$DL_DIR" --clobber
  fi

  python3 - "$DL_DIR" "$HOST_BASE" <<'PY'
import hashlib
import json
import pathlib
import re
import sys

dl_dir = pathlib.Path(sys.argv[1])
host_base = sys.argv[2].rstrip("/")
sha_re = re.compile(r"^[0-9a-f]{64}$")

rel_path = dl_dir / "noborders-release.json"
if not rel_path.exists():
    sys.stderr.write(f"ERROR: Missing release manifest for checksum verification: {rel_path}\n")
    sys.exit(1)

def _verify_sha256(file_path: pathlib.Path, expected_hex: str) -> None:
    expected = (expected_hex or "").strip().lower()
    if not sha_re.fullmatch(expected):
        sys.stderr.write(f"ERROR: Invalid or missing SHA-256 checksum for {file_path.name} in noborders-release.json\n")
        sys.exit(1)
    h = hashlib.sha256()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    actual = h.hexdigest().lower()
    if actual != expected:
        sys.stderr.write(
            f"ERROR: SHA-256 mismatch for {file_path.name}: expected {expected}, got {actual}\n"
        )
        sys.exit(1)

data = json.loads(rel_path.read_text(encoding="utf-8"))
verified_files: set[str] = set()
for asset in data.get("assets", {}).values():
    if not isinstance(asset, dict):
        continue
    fn = asset.get("filename")
    if fn and (dl_dir / fn).exists():
        _verify_sha256(dl_dir / fn, str(asset.get("sha256") or ""))
        verified_files.add(fn)
        asset["url"] = f"{host_base}/{fn}"
    abis = asset.get("abis")
    if isinstance(abis, dict):
        for abi_asset in abis.values():
            if not isinstance(abi_asset, dict):
                continue
            abi_fn = abi_asset.get("filename")
            if abi_fn and (dl_dir / abi_fn).exists():
                _verify_sha256(dl_dir / abi_fn, str(abi_asset.get("sha256") or ""))
                verified_files.add(abi_fn)
                abi_asset["url"] = f"{host_base}/{abi_fn}"

for downloaded in sorted(dl_dir.iterdir()):
    if downloaded.is_file() and downloaded.suffix.lower() in {".apk", ".zip", ".ipa"}:
        if downloaded.name not in verified_files:
            sys.stderr.write(
                f"ERROR: Downloaded asset {downloaded.name} is missing a SHA-256 entry in noborders-release.json\n"
            )
            sys.exit(1)

if not verified_files:
    sys.stderr.write("ERROR: No release asset binaries were verified against noborders-release.json\n")
    sys.exit(1)

rel_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

alt_path = dl_dir / "noborders-altstore.json"
if alt_path.exists():
    data = json.loads(alt_path.read_text(encoding="utf-8"))
    for app in data.get("apps", []):
        for ver in app.get("versions", []):
            url = ver.get("downloadURL", "")
            fn = url.rsplit("/", 1)[-1]
            if fn and (dl_dir / fn).exists():
                ver["downloadURL"] = f"{host_base}/{fn}"
    alt_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
PY
else
  # Firebase Spark plan forbids .apk/.ipa/.exe archives on Hosting; keep website clean unless --with-apps is requested on Blaze.
  rm -rf "$DL_DIR"
fi

if [ -d "$HOME/.node/node/bin" ]; then
  export PATH="$HOME/.node/node/bin:$PATH"
fi
if ! command -v npx >/dev/null 2>&1; then
  echo "ERROR: npx not found on PATH (checked \$HOME/.node/node/bin and system PATH)" >&2
  exit 1
fi
export NODE_OPTIONS="--dns-result-order=ipv4first"
npx -y firebase-tools@latest deploy --only hosting --project noboders --non-interactive
