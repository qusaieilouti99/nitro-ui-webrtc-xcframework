#!/usr/bin/env bash
set -euo pipefail

# Upstream Chromium WebRTC iOS XCFramework builder with minimal, additive C-ABI plugin bridges
# (NitroFrameCryptorBridge v1+v2, NitroEncodedFrameTransformerBridge v1 & NitroAudioBridge v1).
#
# Usage: ./scripts/build-ios.sh <chromium-branch-head> [output-dir]
# Example: ./scripts/build-ios.sh branch-heads/8154 ./out/ios

BRANCH="${1:?Usage: build-ios.sh <chromium-branch-head> [output-dir]}"
OUT_DIR="${2:-$(pwd)/out/ios}"
WORK_DIR="${WORK_DIR:-$(pwd)/.webrtc-build-ios}"
APPLY_BRIDGE_HOOKS="${APPLY_BRIDGE_HOOKS:-${APPLY_E2EE_HOOKS:-1}}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
PATCH_SCRIPT="$REPO_ROOT/patches/apply-ios-bridge-hooks.py"
AUDIO_PATCH_SCRIPT="$REPO_ROOT/patches/apply-audio-bridge-hooks.py"

mkdir -p "$WORK_DIR" "$OUT_DIR"

if [ ! -d "$WORK_DIR/depot_tools" ]; then
  git clone --depth=1 https://chromium.googlesource.com/chromium/tools/depot_tools.git "$WORK_DIR/depot_tools"
fi
export PATH="$WORK_DIR/depot_tools:$PATH"

cd "$WORK_DIR"
if [ ! -d "src" ]; then
  fetch --nohooks webrtc_ios
fi

cd src
git fetch origin "$BRANCH"
git checkout -f FETCH_HEAD
CHROMIUM_COMMIT="$(git rev-parse HEAD)"
gclient sync --with_branch_heads --nohooks --jobs 8
gclient runhooks

if [ "$APPLY_BRIDGE_HOOKS" = "1" ]; then
  echo "Applying nitro-ui-webrtc iOS FrameCryptor v2 + FrameTransformer v1 + AudioBridge v1 hooks..."
  python3 "$PATCH_SCRIPT" "$WORK_DIR/src"
  python3 "$AUDIO_PATCH_SCRIPT" "$WORK_DIR/src" --platform ios
fi

# NOTE: Intentionally omit `rtc_enable_symbol_export=true` so Chromium's internal BoringSSL,
# Abseil, and libyuv C++ symbols remain hidden inside WebRTC.framework and never collide with
# host app / Firebase / gRPC / React Native dependencies. Objective-C SDK classes remain
# exported via Chromium's default `rtc_enable_objc_symbol_export=true`.
python3 tools_webrtc/ios/build_ios_libs.py \
  --build_config release \
  --arch device:arm64 simulator:arm64 simulator:x64 \
  --extra-gn-args 'rtc_include_tests=false rtc_build_examples=false enable_dsyms=true'

rm -rf "$OUT_DIR/WebRTC.xcframework" "$OUT_DIR/WebRTC.dSYMs"
cp -R out_ios_libs/WebRTC.xcframework "$OUT_DIR/WebRTC.xcframework"

# Collect standalone dSYM bundles if emitted outside the XCFramework slices, preserving slice names.
DSYM_PATHS="$(find out_ios_libs -maxdepth 3 -name '*.dSYM' -not -path 'out_ios_libs/WebRTC.xcframework/*' || true)"
if [ -n "$DSYM_PATHS" ]; then
  mkdir -p "$OUT_DIR/WebRTC.dSYMs"
  while IFS= read -r dsym; do
    if [ -n "$dsym" ]; then
      slice_dir="$(basename "$(dirname "$dsym")")"
      mkdir -p "$OUT_DIR/WebRTC.dSYMs/$slice_dir"
      cp -R "$dsym" "$OUT_DIR/WebRTC.dSYMs/$slice_dir/"
    fi
  done <<< "$DSYM_PATHS"
fi

cd "$OUT_DIR"
rm -f WebRTC.xcframework.zip WebRTC.dSYMs.zip
zip -r -y WebRTC.xcframework.zip WebRTC.xcframework
shasum -a 256 WebRTC.xcframework.zip > WebRTC.xcframework.zip.sha256

if [ -d "$OUT_DIR/WebRTC.dSYMs" ]; then
  zip -r -y WebRTC.dSYMs.zip WebRTC.dSYMs
  shasum -a 256 WebRTC.dSYMs.zip > WebRTC.dSYMs.zip.sha256
fi

cat > "$OUT_DIR/BUILD_INFO.txt" <<EOF
platform=ios
branch=${BRANCH}
chromium_commit=${CHROMIUM_COMMIT}
apply_bridge_hooks=${APPLY_BRIDGE_HOOKS}
frame_cryptor_abi_version=2
frame_transformer_abi_version=1
audio_bridge_abi_version=1
rtc_enable_symbol_export=false
enable_dsyms=true
built_at_utc=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
EOF

echo "Built $OUT_DIR/WebRTC.xcframework.zip"
cat WebRTC.xcframework.zip.sha256
cat "$OUT_DIR/BUILD_INFO.txt"
