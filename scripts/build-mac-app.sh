#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

STANDALONE=0
NO_INSTALL=0
SKIP_SMOKE_TEST=0
DEV_IN_PLACE=0
[[ "${NOBORDERS_STANDALONE:-0}" == "1" ]] && STANDALONE=1
[[ "${NOBORDERS_NO_INSTALL:-0}" == "1" ]] && NO_INSTALL=1
[[ "${NOBORDERS_SKIP_SMOKE_TEST:-0}" == "1" ]] && SKIP_SMOKE_TEST=1
[[ "${NOBORDERS_DEV_IN_PLACE:-0}" == "1" ]] && DEV_IN_PLACE=1

for arg in "$@"; do
  case "$arg" in
    --standalone)
      STANDALONE=1
      ;;
    --no-install)
      NO_INSTALL=1
      ;;
    --skip-smoke-test)
      SKIP_SMOKE_TEST=1
      ;;
    --dev-in-place)
      DEV_IN_PLACE=1
      ;;
    -h|--help)
      echo "Usage: $0 [--standalone] [--no-install] [--skip-smoke-test] [--dev-in-place]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

if [[ ! -d .venv ]]; then
  python3 -m venv .venv
  .venv/bin/pip install --prefer-binary -e .
elif ! .venv/bin/python -c "import noborders" >/dev/null 2>&1; then
  .venv/bin/pip install --prefer-binary -e .
fi

if [[ "$STANDALONE" == "1" || "$DEV_IN_PLACE" == "1" ]]; then
  APP_BUNDLE="$ROOT_DIR/NoBorders.app"
else
  mkdir -p "$ROOT_DIR/build"
  APP_BUNDLE="$ROOT_DIR/build/NoBorders-dev.app"
fi
CONTENTS="$APP_BUNDLE/Contents"
MACOS_DIR="$CONTENTS/MacOS"
RESOURCES_DIR="$CONTENTS/Resources"

rm -rf "$APP_BUNDLE"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR"

echo "Generating $(basename "$APP_BUNDLE") icon..."
.venv/bin/python "$ROOT_DIR/noborders/mac/app/make_icon.py" "$RESOURCES_DIR/AppIcon.icns"

echo "Compiling NoBorders native macOS app..."
SWIFT_FILES=(
  "$ROOT_DIR/noborders/mac/app/NoBordersTheme.swift"
  "$ROOT_DIR/noborders/mac/app/Models.swift"
  "$ROOT_DIR/noborders/mac/app/HubApiClient.swift"
  "$ROOT_DIR/noborders/mac/app/NoBordersHubClient.swift"
  "$ROOT_DIR/noborders/mac/app/HubClient+Process.swift"
  "$ROOT_DIR/noborders/mac/app/HubClient+Permissions.swift"
  "$ROOT_DIR/noborders/mac/app/HubClient+Updater.swift"
  "$ROOT_DIR/noborders/mac/app/Views/PeerRowView.swift"
  "$ROOT_DIR/noborders/mac/app/Views/LaunchOverlayView.swift"
  "$ROOT_DIR/noborders/mac/app/Views/AccessPopover.swift"
  "$ROOT_DIR/noborders/mac/app/Views/SettingsView.swift"
  "$ROOT_DIR/noborders/mac/app/Views/GuideView.swift"
  "$ROOT_DIR/noborders/mac/app/Views/MediaPlayerModels.swift"
  "$ROOT_DIR/noborders/mac/app/Views/MediaPlayerControls.swift"
  "$ROOT_DIR/noborders/mac/app/NoBordersMediaPlayer.swift"
  "$ROOT_DIR/noborders/mac/app/NoBordersViews.swift"
  "$ROOT_DIR/noborders/mac/app/NoBordersAppMain.swift"
)
SWIFT_FRAMEWORKS=(-framework AppKit -framework SwiftUI -framework CoreImage -framework Combine -framework UserNotifications -framework AVFoundation -framework CoreMedia -framework UniformTypeIdentifiers)
if command -v lipo >/dev/null 2>&1; then
  # Compile both slices in parallel (each swiftc -O pass is mostly single-threaded,
  # so parallel builds run ~2x faster on 4-vCPU runners).
  ARM_ERR="$(mktemp -t noborders-swift-arm64)"
  X64_ERR="$(mktemp -t noborders-swift-x86_64)"
  ARM_OK=0
  X64_OK=0
  swiftc -O -parse-as-library -target "arm64-apple-macos13.0" "${SWIFT_FRAMEWORKS[@]}" "${SWIFT_FILES[@]}" -o "$MACOS_DIR/NoBorders-arm64" 2>"$ARM_ERR" &
  PID_ARM=$!
  swiftc -O -parse-as-library -target "x86_64-apple-macos13.0" "${SWIFT_FRAMEWORKS[@]}" "${SWIFT_FILES[@]}" -o "$MACOS_DIR/NoBorders-x86_64" 2>"$X64_ERR" &
  PID_X64=$!
  if wait "$PID_ARM"; then
    ARM_OK=1
  else
    echo "WARN: arm64 Swift slice failed (falling back to host arch):" >&2
    cat "$ARM_ERR" >&2 || true
  fi
  if wait "$PID_X64"; then
    X64_OK=1
  else
    echo "WARN: x86_64 Swift slice failed (falling back to host arch):" >&2
    cat "$X64_ERR" >&2 || true
  fi
  rm -f "$ARM_ERR" "$X64_ERR"
  if [[ "$ARM_OK" == "1" && "$X64_OK" == "1" ]]; then
    lipo -create "$MACOS_DIR/NoBorders-arm64" "$MACOS_DIR/NoBorders-x86_64" -output "$MACOS_DIR/NoBorders"
    rm -f "$MACOS_DIR/NoBorders-arm64" "$MACOS_DIR/NoBorders-x86_64"
  else
    HOST_ARCH="$(uname -m)"
    if [[ "$HOST_ARCH" == "arm64" && "$ARM_OK" == "1" ]]; then
      mv "$MACOS_DIR/NoBorders-arm64" "$MACOS_DIR/NoBorders"
      rm -f "$MACOS_DIR/NoBorders-x86_64"
    elif [[ "$HOST_ARCH" == "x86_64" && "$X64_OK" == "1" ]]; then
      mv "$MACOS_DIR/NoBorders-x86_64" "$MACOS_DIR/NoBorders"
      rm -f "$MACOS_DIR/NoBorders-arm64"
    else
      rm -f "$MACOS_DIR/NoBorders-arm64" "$MACOS_DIR/NoBorders-x86_64"
      swiftc -O -parse-as-library \
        -target "${HOST_ARCH}-apple-macos13.0" \
        "${SWIFT_FRAMEWORKS[@]}" \
        "${SWIFT_FILES[@]}" \
        -o "$MACOS_DIR/NoBorders"
    fi
  fi
else
  ARCH="$(uname -m)"
  swiftc -O -parse-as-library \
    -target "${ARCH}-apple-macos13.0" \
    "${SWIFT_FRAMEWORKS[@]}" \
    "${SWIFT_FILES[@]}" \
    -o "$MACOS_DIR/NoBorders"
fi

RAW_VERSION="${NOBORDERS_VERSION_NAME:-}"
if [[ -z "$RAW_VERSION" ]]; then
  RAW_VERSION="$(.venv/bin/python - <<'PY'
import pathlib, re, sys

py_ver = ""
init_path = pathlib.Path("noborders/__init__.py")
if init_path.is_file():
    m = re.search(r'^__version__\s*=\s*"([^"]+)"', init_path.read_text(encoding="utf-8"), re.M)
    if m:
        py_ver = m.group(1).strip()

proj_ver = ""
pyproject_path = pathlib.Path("pyproject.toml")
if pyproject_path.is_file():
    m = re.search(r'^version\s*=\s*"([^"]+)"', pyproject_path.read_text(encoding="utf-8"), re.M)
    if m:
        proj_ver = m.group(1).strip()

ver = py_ver or proj_ver
if not ver:
    sys.stderr.write("ERROR: Could not resolve NoBorders version from noborders/__init__.py or pyproject.toml\n")
    sys.exit(1)
print(ver)
PY
)"
fi
if [[ -z "${RAW_VERSION// }" ]]; then
  echo "ERROR: Resolved NoBorders version is empty" >&2
  exit 1
fi
APP_VERSION="${RAW_VERSION#v}"
APP_VERSION="${APP_VERSION#V}"
BUNDLE_VERSION="${NOBORDERS_BUNDLE_VERSION:-}"
if [[ -z "$BUNDLE_VERSION" ]]; then
  BUNDLE_VERSION="$(.venv/bin/python - "$APP_VERSION" <<'PY'
import re, sys
core = sys.argv[1].split("-", 1)[0]
nums = []
for part in core.split("."):
    m = re.match(r"(\d+)", part.strip())
    nums.append(int(m.group(1)) if m else 0)
while len(nums) < 3:
    nums.append(0)
print(max(4, nums[0] * 10000 + nums[1] * 100 + nums[2]))
PY
)"
fi

cat > "$CONTENTS/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>en</string>
  <key>CFBundleExecutable</key>
  <string>NoBorders</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundleIdentifier</key>
  <string>com.noborders.app</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>NoBorders</string>
  <key>CFBundleDisplayName</key>
  <string>NoBorders</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>${APP_VERSION}</string>
  <key>CFBundleVersion</key>
  <string>${BUNDLE_VERSION}</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSLocalNetworkUsageDescription</key>
  <string>NoBorders discovers and pairs with your phone over local Wi-Fi and mobile hotspots.</string>
  <key>NSDesktopFolderUsageDescription</key>
  <string>NoBorders needs access to your Desktop folder to share it with your paired devices when you allow it.</string>
  <key>NSDocumentsFolderUsageDescription</key>
  <string>NoBorders needs access to your Documents folder to share it with your paired devices when you allow it.</string>
  <key>NSDownloadsFolderUsageDescription</key>
  <string>NoBorders needs access to your Downloads folder to share it with your paired devices when you allow it.</string>
  <key>NSPhotoLibraryUsageDescription</key>
  <string>NoBorders needs access to your Photos library to share photos and videos with your paired devices when you allow it.</string>
  <key>NSRemovableVolumesUsageDescription</key>
  <string>NoBorders needs access to removable drives so you can share files on external storage with your paired devices.</string>
  <key>NSNetworkVolumesUsageDescription</key>
  <string>NoBorders needs access to network volumes so you can share files with your paired devices when you allow it.</string>
</dict>
</plist>
EOF

if [[ "$STANDALONE" == "1" ]]; then
  echo "Bundling standalone Python Hub via PyInstaller..."
  if [[ ! -f "$ROOT_DIR/scripts/hub_entry.py" ]]; then
    echo "ERROR: Missing standalone entrypoint $ROOT_DIR/scripts/hub_entry.py" >&2
    exit 1
  fi
  if ! .venv/bin/python -m PyInstaller --version >/dev/null 2>&1; then
    echo "Installing PyInstaller into .venv..."
    .venv/bin/pip install --prefer-binary pyinstaller
  fi
  if ! .venv/bin/python -m PyInstaller --version >/dev/null 2>&1; then
    echo "ERROR: PyInstaller is missing or broken in .venv" >&2
    exit 1
  fi

  PYI_WORK="$ROOT_DIR/build/pyinstaller-work"
  PYI_DIST="$ROOT_DIR/build/pyinstaller-dist"
  rm -rf "$PYI_WORK" "$PYI_DIST"
  mkdir -p "$PYI_WORK" "$PYI_DIST"

  .venv/bin/python -m PyInstaller \
    --onedir \
    --noconfirm \
    --paths "$ROOT_DIR" \
    --name NoBordersHub \
    --collect-all noborders \
    --collect-all aiohttp \
    --collect-all cryptography \
    --collect-all PIL \
    --collect-submodules qrcode.image \
    --hidden-import qrcode \
    --exclude-module qrcode.tests \
    --exclude-module PIL.tests \
    --exclude-module tkinter \
    --exclude-module _tkinter \
    --exclude-module pytest \
    --add-data "$ROOT_DIR/noborders/web:noborders/web" \
    --distpath "$PYI_DIST" \
    --workpath "$PYI_WORK" \
    --specpath "$PYI_WORK" \
    "$ROOT_DIR/scripts/hub_entry.py"

  rm -rf "$RESOURCES_DIR/hub"
  mv "$PYI_DIST/NoBordersHub" "$RESOURCES_DIR/hub"
  chmod +x "$RESOURCES_DIR/hub/NoBordersHub"
  rm -rf "$PYI_WORK" "$PYI_DIST"
  rmdir "$ROOT_DIR/build" 2>/dev/null || true
else
  .venv/bin/python - "$ROOT_DIR" "$RESOURCES_DIR/hub-config.json" <<'PY'
import json
import sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
out = Path(sys.argv[2])
cfg = {
    "repo_dir": str(root),
    "python_path": str(root / ".venv" / "bin" / "python"),
    "apk_path": str(root / "noborders" / "web" / "downloads" / "NoBorders.apk"),
}
out.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
PY

  if [[ "$NO_INSTALL" != "1" ]]; then
    mkdir -p "$HOME/.noborders"
    cp -f "$RESOURCES_DIR/hub-config.json" "$HOME/.noborders/hub-config.json"
  fi
fi

if ! command -v codesign >/dev/null 2>&1; then
  echo "ERROR: codesign tool not found; cannot sign $APP_BUNDLE" >&2
  exit 1
fi
codesign --force --deep --sign - "$APP_BUNDLE"
codesign --verify --deep --strict "$APP_BUNDLE"

if [[ "$STANDALONE" == "1" && "$SKIP_SMOKE_TEST" != "1" ]]; then
  echo "Smoke-testing standalone NoBordersHub..."
  SMOKE_OUT="$(mktemp -t noborders-mac-smoke)"
  if ! "$RESOURCES_DIR/hub/NoBordersHub" --smoke-out "$SMOKE_OUT"; then
    echo "ERROR: Standalone NoBordersHub smoke test failed!" >&2
    rm -f "$SMOKE_OUT"
    exit 1
  fi
  cat "$SMOKE_OUT"
  if ! grep -q '^OK ' "$SMOKE_OUT"; then
    echo "ERROR: Unexpected standalone NoBordersHub smoke test output!" >&2
    rm -f "$SMOKE_OUT"
    exit 1
  fi
  rm -f "$SMOKE_OUT"
fi

if [[ "$NO_INSTALL" != "1" && -w /Applications ]]; then
  rm -rf "/Applications/NoBorders.app"
  ditto "$APP_BUNDLE" "/Applications/NoBorders.app"
  if command -v xattr >/dev/null 2>&1; then
    xattr -dr com.apple.quarantine "/Applications/NoBorders.app" 2>/dev/null || true
    xattr -cr "/Applications/NoBorders.app" 2>/dev/null || true
  fi
  LSREG="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
  if [[ -x "$LSREG" ]]; then
    "$LSREG" -f "/Applications/NoBorders.app" 2>/dev/null || true
  fi
  echo "Installed: /Applications/NoBorders.app"
else
  echo "Skipped /Applications install"
fi

echo "Built: $APP_BUNDLE"
