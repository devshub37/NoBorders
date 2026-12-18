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
import json
import pathlib
import sys

dl_dir = pathlib.Path(sys.argv[1])
host_base = sys.argv[2].rstrip("/")

rel_path = dl_dir / "noborders-release.json"
if rel_path.exists():
    data = json.loads(rel_path.read_text(encoding="utf-8"))
    for asset in data.get("assets", {}).values():
        fn = asset.get("filename")
        if fn and (dl_dir / fn).exists():
            asset["url"] = f"{host_base}/{fn}"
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

export PATH="$HOME/.node/node/bin:$PATH"
export NODE_OPTIONS="--dns-result-order=ipv4first"
npx -y firebase-tools@latest deploy --only hosting --project noboders --non-interactive
