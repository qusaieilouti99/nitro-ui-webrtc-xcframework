#!/usr/bin/env bash
set -euo pipefail

# Upstream Chromium WebRTC Android AAR builder (requires Linux x86_64 host) with minimal,
# additive C-ABI plugin bridges (NitroFrameCryptorBridge v1+v2, NitroEncodedFrameTransformerBridge v1 & NitroAudioBridge v1).
#
# Usage: ./scripts/build-android.sh <chromium-branch-head> [output-dir]
# Example: ./scripts/build-android.sh branch-heads/8154 ./out/android

BRANCH="${1:?Usage: build-android.sh <branch-head> [output-dir]}"
OUT_DIR="${2:-$(pwd)/out/android}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
PATCH_SCRIPT="$REPO_ROOT/patches/apply-android-bridge-hooks.py"
AUDIO_PATCH_SCRIPT="$REPO_ROOT/patches/apply-audio-bridge-hooks.py"
SIMULCAST_PATCH_SCRIPT="$REPO_ROOT/patches/apply-android-simulcast-hooks.py"
WORK_DIR="${WORK_DIR:-$(pwd)/.webrtc-build-android}"
APPLY_BRIDGE_HOOKS="${APPLY_BRIDGE_HOOKS:-${APPLY_E2EE_HOOKS:-1}}"

mkdir -p "$WORK_DIR" "$OUT_DIR"

if [ ! -d "$WORK_DIR/depot_tools" ]; then
  git clone --depth=1 https://chromium.googlesource.com/chromium/tools/depot_tools.git "$WORK_DIR/depot_tools"
fi
export PATH="$WORK_DIR/depot_tools:$PATH"

cd "$WORK_DIR"
if [ ! -d "src" ]; then
  fetch --nohooks webrtc_android
fi

cd src
git fetch origin "$BRANCH"
git checkout -f FETCH_HEAD
CHROMIUM_COMMIT="$(git rev-parse HEAD)"
gclient sync --with_branch_heads --jobs 8

if [ "$APPLY_BRIDGE_HOOKS" = "1" ]; then
  echo "Applying nitro-ui-webrtc Android FrameCryptor v2 + FrameTransformer v1 + AudioBridge v1 hooks..."
  python3 "$PATCH_SCRIPT" "$WORK_DIR/src"
  python3 "$AUDIO_PATCH_SCRIPT" "$WORK_DIR/src" --platform android
  python3 "$SIMULCAST_PATCH_SCRIPT" "$WORK_DIR/src"
fi

python3 tools_webrtc/android/build_aar.py \
  --build-dir "$WORK_DIR/src/out_android" \
  --output "$OUT_DIR/libwebrtc.aar" \
  --arch arm64-v8a armeabi-v7a x86_64 \
  --extra-gn-args 'is_java_debug=false rtc_include_tests=false rtc_build_examples=false'

# Bundle consumer ProGuard / R8 keep rules inside libwebrtc.aar so release minification
# never strips JNI callbacks, jni_zero stubs, J.N native dispatchers, or WebRTC public classes.
PROGUARD_TMP="$(mktemp -d)"
cat > "$PROGUARD_TMP/proguard.txt" <<'EOF'
# Keep upstream Chromium WebRTC Java classes and JNI entrypoints intact under R8/ProGuard.
-keep class J.N { *; }
-keep class org.webrtc.** { *; }
-keep interface org.webrtc.** { *; }
-keep class org.jni_zero.** { *; }
-keepclassmembers class * {
    @org.webrtc.CalledByNative <methods>;
    @org.webrtc.CalledByNative <fields>;
    @org.webrtc.CalledByNativeUnchecked <methods>;
    @org.jni_zero.CalledByNative <methods>;
    @org.jni_zero.CalledByNative <fields>;
    @org.jni_zero.CalledByNativeUnchecked <methods>;
}
-keepclasseswithmembers class * {
    native <methods>;
}
EOF
(cd "$PROGUARD_TMP" && zip -u "$OUT_DIR/libwebrtc.aar" proguard.txt)
rm -rf "$PROGUARD_TMP"

# Verify that classes.jar includes jni_zero proxy classes (*Jni), GEN_JNI, and J.N,
# and does not accidentally bundle AndroidX or Kotlin classes.
python3 - "$OUT_DIR/libwebrtc.aar" <<'PY'
import sys, zipfile, io

aar_path = sys.argv[1]
with zipfile.ZipFile(aar_path, "r") as aar:
    classes_bytes = aar.read("classes.jar")
with zipfile.ZipFile(io.BytesIO(classes_bytes), "r") as jar:
    names = set(jar.namelist())

uses_jni_zero = "org/jni_zero/NativeMethods.class" in names
if uses_jni_zero:
    required = [
        "J/N.class",
        "org/jni_zero/GEN_JNI.class",
        "org/jni_zero/CommonApisJni.class",
        "org/jni_zero/JniZeroJni.class",
        "org/webrtc/PeerConnectionJni.class",
        "org/webrtc/PeerConnectionFactoryJni.class",
        "org/webrtc/RtpSenderJni.class",
        "org/webrtc/RtpReceiverJni.class",
        "org/webrtc/VideoTrackJni.class",
        "org/webrtc/LibaomAv1EncoderJni.class",
        "org/webrtc/SimulcastVideoEncoder.class",
        "org/webrtc/SimulcastVideoEncoderJni.class",
    ]
    missing = [c for c in required if c not in names]
    if missing:
        raise SystemExit(f"FATAL: libwebrtc.aar classes.jar is missing jni_zero classes: {missing}")

forbidden = sorted(n for n in names if n.startswith(("androidx/", "kotlin/", "kotlinx/")))
if forbidden:
    raise SystemExit(f"FATAL: libwebrtc.aar classes.jar unexpectedly bundles third-party classes: {forbidden[:10]}")

print(f"Verified libwebrtc.aar classes.jar ({len(names)} entries, jni_zero={uses_jni_zero})")
PY

(cd "$OUT_DIR" && shasum -a 256 libwebrtc.aar > libwebrtc.aar.sha256)

cat > "$OUT_DIR/BUILD_INFO.txt" <<EOF
platform=android
branch=${BRANCH}
chromium_commit=${CHROMIUM_COMMIT}
apply_bridge_hooks=${APPLY_BRIDGE_HOOKS}
frame_cryptor_abi_version=2
frame_transformer_abi_version=1
audio_bridge_abi_version=1
bundled_proguard=true
built_at_utc=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
EOF

echo "Built $OUT_DIR/libwebrtc.aar"
cat "$OUT_DIR/libwebrtc.aar.sha256"
cat "$OUT_DIR/BUILD_INFO.txt"
