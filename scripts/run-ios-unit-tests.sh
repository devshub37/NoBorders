#!/usr/bin/env bash
set -euo pipefail

# Compile and run iOS pure logic XCTest suites natively on macOS via xcrun xctest,
# avoiding the 4-13 minute Intel iOS Simulator cold boot and UI host launch in CI.
ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
IOS_DIR="$ROOT_DIR/mobile/ios"
WORK_DIR="$(mktemp -d -t noborders-ios-tests)"
trap 'rm -rf "$WORK_DIR"' EXIT

CORE_SOURCES=(
  "$IOS_DIR/NoBorders/Crypto/CryptoManager.swift"
  "$IOS_DIR/NoBorders/Network/Models.swift"
  "$IOS_DIR/NoBorders/Network/PairingClient.swift"
  "$IOS_DIR/NoBorders/Network/PinnedTLS.swift"
  "$IOS_DIR/NoBorders/Network/StreamTransfer.swift"
  "$IOS_DIR/NoBorders/UI/Player/MediaPlayerCore.swift"
)

TEST_SOURCES=()
while IFS= read -r file; do
  TEST_SOURCES+=("$file")
done < <(find "$IOS_DIR/NoBordersTests" -maxdepth 1 -name '*.swift' | sort)

if [[ ${#TEST_SOURCES[@]} -eq 0 ]]; then
  echo "ERROR: No Swift test files found in $IOS_DIR/NoBordersTests" >&2
  exit 1
fi

SDK_PATH="$(xcrun --sdk macosx --show-sdk-path)"
PLATFORM_DIR="$(xcrun --sdk macosx --show-sdk-platform-path)"
ARCH="$(uname -m)"
TARGET="${ARCH}-apple-macos14.0"
FW_DIR="$PLATFORM_DIR/Developer/Library/Frameworks"
USR_LIB_DIR="$PLATFORM_DIR/Developer/usr/lib"
BUNDLE_DIR="$WORK_DIR/NoBordersTests.xctest"
MACOS_DIR="$BUNDLE_DIR/Contents/MacOS"
mkdir -p "$MACOS_DIR"

echo "Compiling NoBorders iOS core module for native macOS XCTest (${ARCH})..."
xcrun swiftc \
  -parse-as-library \
  -wmo \
  -target "$TARGET" \
  -sdk "$SDK_PATH" \
  -module-name NoBorders \
  -enable-testing \
  -emit-module \
  -emit-module-path "$WORK_DIR/NoBorders.swiftmodule" \
  -emit-object \
  -o "$WORK_DIR/NoBorders.o" \
  "${CORE_SOURCES[@]}"

echo "Compiling ${#TEST_SOURCES[@]} XCTest file(s)..."
xcrun swiftc \
  -parse-as-library \
  -wmo \
  -target "$TARGET" \
  -sdk "$SDK_PATH" \
  -I "$WORK_DIR" \
  -F "$FW_DIR" \
  -I "$USR_LIB_DIR" \
  -emit-object \
  -o "$WORK_DIR/NoBordersTests.o" \
  "${TEST_SOURCES[@]}"

echo "Linking NoBordersTests.xctest bundle..."
xcrun swiftc \
  -target "$TARGET" \
  -sdk "$SDK_PATH" \
  -F "$FW_DIR" \
  -L "$USR_LIB_DIR" \
  -framework XCTest \
  -framework Foundation \
  -framework CryptoKit \
  -framework Security \
  -framework AVFoundation \
  -framework UniformTypeIdentifiers \
  -Xlinker -bundle \
  -Xlinker -rpath -Xlinker "$FW_DIR" \
  -Xlinker -rpath -Xlinker "$USR_LIB_DIR" \
  "$WORK_DIR/NoBorders.o" \
  "$WORK_DIR/NoBordersTests.o" \
  -o "$MACOS_DIR/NoBordersTests"

echo "Running native XCTest suite..."
xcrun xctest "$BUNDLE_DIR"
