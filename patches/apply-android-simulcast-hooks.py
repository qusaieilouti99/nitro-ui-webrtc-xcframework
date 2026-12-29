#!/usr/bin/env python3
"""
Adds `org.webrtc.SimulcastVideoEncoder` to upstream Chromium WebRTC for Android
(`qusaieilouti99/nitro-ui-webrtc-xcframework`).

Android's hardware encoders produce one size each. Upstream's native
`webrtc::SimulcastEncoderAdapter` runs one encoder per simulcast layer, but nothing in the
Java SDK can create it, so an H264 sender that announces three layers sends only the first.
`SimulcastVideoEncoder` makes the adapter available to Java encoder factories:

    new SimulcastVideoEncoder(hardwareFactory, softwareFactoryOrNull, codecInfo)

The adapter passes texture frames to every layer in their captured size, so the encoders that
`hardwareFactory` creates must scale each frame to the size given to `initEncode`.
They must also draw on a thread of their own each, because a hardware encoder makes its input
surface current only once, and report a resolution alignment of 1: with the usual 16, WebRTC
rounds the scale factors of all layers to 1.

Usage:
  python3 patches/apply-android-simulcast-hooks.py /path/to/webrtc/src
"""

from __future__ import annotations

from pathlib import Path
import sys

JAVA = """/*
 *  Added by nitro-ui-webrtc. Same license as the surrounding WebRTC sources.
 */

package org.webrtc;

import androidx.annotation.Nullable;
import org.jni_zero.NativeMethods;

/**
 * Sends one codec in several sizes by running one encoder per simulcast layer. With a single
 * layer it behaves like the encoder that `primary` creates, with `fallback` behind it.
 *
 * <p>Texture frames reach every layer in their captured size: encoders created by `primary` must
 * scale a frame to the size given to `initEncode`. Each needs a thread of its own, and a
 * resolution alignment of 1, or WebRTC sends every layer in full size.
 */
public class SimulcastVideoEncoder extends WrappedNativeVideoEncoder {
  private final VideoEncoderFactory primary;
  @Nullable private final VideoEncoderFactory fallback;
  private final VideoCodecInfo info;

  public SimulcastVideoEncoder(
      VideoEncoderFactory primary, @Nullable VideoEncoderFactory fallback, VideoCodecInfo info) {
    this.primary = primary;
    this.fallback = fallback;
    this.info = info;
  }

  @Override
  public long createNative(long webrtcEnvRef) {
    return SimulcastVideoEncoderJni.get().create(webrtcEnvRef, primary, fallback, info);
  }

  @Override
  public boolean isHardwareEncoder() {
    return true;
  }

  @NativeMethods
  interface Natives {
    long create(long webrtcEnvRef, VideoEncoderFactory primary,
        @Nullable VideoEncoderFactory fallback, VideoCodecInfo info);
  }
}
"""

CC = """/*
 *  Added by nitro-ui-webrtc. Same license as the surrounding WebRTC sources.
 */

#include <jni.h>

#include <memory>
#include <utility>

#include "api/environment/environment.h"
#include "api/video_codecs/sdp_video_format.h"
#include "api/video_codecs/video_encoder_factory.h"
#include "media/engine/simulcast_encoder_adapter.h"
#include "sdk/android/generated_video_jni/SimulcastVideoEncoder_jni.h"
#include "sdk/android/native_api/jni/java_types.h"
#include "sdk/android/src/jni/video_codec_info.h"
#include "sdk/android/src/jni/video_encoder_factory_wrapper.h"
#include "third_party/jni_zero/jni_zero.h"

namespace webrtc {
namespace jni {
namespace {

struct EncoderFactories {
  std::unique_ptr<VideoEncoderFactory> primary;
  std::unique_ptr<VideoEncoderFactory> fallback;
};

// The adapter keeps raw pointers to its factories. As the first base class they
// are created before it and destroyed after it.
class OwningSimulcastEncoderAdapter : private EncoderFactories,
                                      public SimulcastEncoderAdapter {
 public:
  OwningSimulcastEncoderAdapter(const Environment& env,
                                EncoderFactories factories,
                                const SdpVideoFormat& format)
      : EncoderFactories(std::move(factories)),
        SimulcastEncoderAdapter(env,
                                EncoderFactories::primary.get(),
                                EncoderFactories::fallback.get(),
                                format) {}
};

}  // namespace

jlong JNI_SimulcastVideoEncoder_Create(
    JNIEnv* jni,
    jlong j_webrtc_env_ref,
    const jni_zero::JavaRef<jobject>& j_primary,
    const jni_zero::JavaRef<jobject>& j_fallback,
    const jni_zero::JavaRef<jobject>& j_info) {
  EncoderFactories factories;
  factories.primary =
      std::make_unique<VideoEncoderFactoryWrapper>(jni, j_primary);
  if (!j_fallback.is_null()) {
    factories.fallback =
        std::make_unique<VideoEncoderFactoryWrapper>(jni, j_fallback);
  }
  std::unique_ptr<VideoEncoder> encoder =
      std::make_unique<OwningSimulcastEncoderAdapter>(
          *reinterpret_cast<const Environment*>(j_webrtc_env_ref),
          std::move(factories), VideoCodecInfoToSdpVideoFormat(jni, j_info));
  return NativeToJavaPointer(encoder.release());
}

}  // namespace jni
}  // namespace webrtc

DEFINE_JNI(SimulcastVideoEncoder)
"""


def target_block(text: str, header: str) -> tuple[int, int]:
    start = text.index(header)
    return start, text.index("\n  }\n", start)


def add_after(text: str, header: str, anchor: str, line: str) -> str:
    """Adds `line` after `anchor`, both inside the GN target that starts with `header`."""
    start, end = target_block(text, header)
    block = text[start:end]
    if line in block:
        return text
    if block.count(anchor) != 1:
        raise RuntimeError(f"Expected {anchor.strip()} once in {header.strip()}")
    return text[:start] + block.replace(anchor, anchor + line, 1) + text[end:]


def main() -> None:
    if len(sys.argv) != 2:
        print("Usage: apply-android-simulcast-hooks.py <chromium-webrtc-src-dir>", file=sys.stderr)
        sys.exit(1)

    android = Path(sys.argv[1]) / "sdk/android"
    build_gn = android / "BUILD.gn"
    text = build_gn.read_text(encoding="utf-8")

    java_anchor = '      "api/org/webrtc/VideoEncoderFallback.java",\n'
    java_line = '      "api/org/webrtc/SimulcastVideoEncoder.java",\n'
    text = add_after(text, 'rtc_android_library("video_java") {', java_anchor, java_line)
    text = add_after(text, 'generate_jni("generated_video_jni") {', java_anchor, java_line)
    text = add_after(
        text,
        'rtc_library("video_jni") {',
        '      "src/jni/nv21_buffer.cc",\n',
        '      "src/jni/simulcast_video_encoder.cc",\n',
    )
    text = add_after(
        text,
        'rtc_library("video_jni") {',
        '      "../../common_video",\n',
        '      "../../media:rtc_simulcast_encoder_adapter",\n',
    )

    (android / "api/org/webrtc/SimulcastVideoEncoder.java").write_text(JAVA, encoding="utf-8")
    (android / "src/jni/simulcast_video_encoder.cc").write_text(CC, encoding="utf-8")
    build_gn.write_text(text, encoding="utf-8")
    print("Applied nitro-ui-webrtc Android SimulcastVideoEncoder hook")


if __name__ == "__main__":
    main()
