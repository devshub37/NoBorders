#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

if [[ ! -d .venv ]]; then
  python3 -m venv .venv
  .venv/bin/pip install -e .
elif ! .venv/bin/python -c "import noborders" >/dev/null 2>&1; then
  .venv/bin/pip install -e .
fi

APP_BUNDLE="$ROOT_DIR/NoBorders.app"
CONTENTS="$APP_BUNDLE/Contents"
MACOS_DIR="$CONTENTS/MacOS"
RESOURCES_DIR="$CONTENTS/Resources"

rm -rf "$APP_BUNDLE"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR"

echo "Generating NoBorders.app icon..."
.venv/bin/python "$ROOT_DIR/noborders/mac/app/make_icon.py" "$RESOURCES_DIR/AppIcon.icns"

echo "Compiling NoBorders native macOS app..."
ARCH="$(uname -m)"
swiftc -O -parse-as-library \
  -target "${ARCH}-apple-macos13.0" \
  -framework AppKit \
  -framework SwiftUI \
  -framework CoreImage \
  -framework Combine \
  "$ROOT_DIR/noborders/mac/app/NoBordersTheme.swift" \
  "$ROOT_DIR/noborders/mac/app/NoBordersHubClient.swift" \
  "$ROOT_DIR/noborders/mac/app/NoBordersViews.swift" \
  "$ROOT_DIR/noborders/mac/app/NoBordersAppMain.swift" \
  -o "$MACOS_DIR/NoBorders"

cat > "$CONTENTS/Info.plist" <<'EOF'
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
  <string>0.1.0</string>
  <key>CFBundleVersion</key>
  <string>1</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSLocalNetworkUsageDescription</key>
  <string>NoBorders discovers and pairs with your phone over local Wi-Fi and mobile hotspots.</string>
</dict>
</plist>
EOF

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

mkdir -p "$HOME/.noborders"
cp -f "$RESOURCES_DIR/hub-config.json" "$HOME/.noborders/hub-config.json"

if command -v codesign >/dev/null 2>&1; then
  codesign --force --deep --sign - "$APP_BUNDLE" >/dev/null 2>&1 || true
fi

if [[ "${1:-}" != "--no-install" && "${NOBORDERS_NO_INSTALL:-0}" != "1" && -w /Applications ]]; then
  rm -rf "/Applications/NoBorders.app"
  ditto "$APP_BUNDLE" "/Applications/NoBorders.app"
  echo "Installed: /Applications/NoBorders.app"
else
  echo "Skipped /Applications install"
fi

echo "Built: $APP_BUNDLE"
