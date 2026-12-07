#!/usr/bin/env python3
"""
Applies minimal, additive, ABI-stable C `NitroAudioBridge` ('NWA1', v1) hooks to upstream
Chromium WebRTC for BOTH iOS and Android (`qusaieilouti99/nitro-ui-webrtc-xcframework`).

Hooks added:
  - iOS (`sdk/objc/api/peerconnection/RTCPeerConnectionFactory.{h,mm}` + `sdk/BUILD.gn`):
      `- (void)setNitroAudioBridgePointer:(nullable NSNumber *)pointer;`
  - Android (`sdk/android/api/org/webrtc/PeerConnectionFactory.java` +
             `sdk/android/src/jni/pc/peer_connection_factory.cc` +
             `sdk/android/BUILD.gn`):
      `public void setNitroAudioBridgePointer(long bridgePointer)`

Architecture:
  - Installs lightweight `webrtc::CustomProcessing` adapters on Chromium's
    `webrtc::BuiltinAudioProcessingBuilder`:
      * `SetCapturePostProcessing`: runs AFTER Acoustic Echo Cancellation (AEC) and BEFORE
        Opus encoding, passing zero-copy planar float `AudioBuffer::channels()` ([-32768, 32767])
        to `process_capture_float_in_place` (or int16 fallback to `process_capture_in_place`)
        and `on_capture_tap`.
      * `SetRenderPreProcessing`: passes mixed playout audio to `on_playout_tap`.
  - Dynamic attach/detach at any time (including mid-call) without recreating the factory.
  - Lock-free null fast-path when no audio bridge is attached; safe `try_retain`/`retain`/`release`
    reference counting across audio threads.
  - Compiles cleanly with `-fno-rtti`, `-Wglobal-constructors`, `-Wexit-time-destructors`,
    and `-Wunused-private-field`.

Usage:
  python3 patches/apply-audio-bridge-hooks.py /path/to/webrtc/src [--platform ios|android|all]
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

NITRO_AUDIO_BRIDGE_INCLUDES = """// --- nitro-ui-webrtc ABI-stable NitroAudioBridge ('NWA1', v1) includes ---
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include "api/audio/audio_processing.h"
#include "api/audio/builtin_audio_processing_builder.h"
#include "modules/audio_processing/audio_buffer.h"
// --- end nitro-ui-webrtc NitroAudioBridge includes ---
"""

NITRO_AUDIO_BRIDGE_CPP_BODY = r"""
// --- nitro-ui-webrtc ABI-stable NitroAudioBridge ('NWA1', v1) CustomProcessing hook ---
namespace {

constexpr uint32_t kNitroAudioBridgeMagic = 0x4E574131u;  // 'NWA1'
constexpr uint32_t kNitroAudioBridgeVersion = 1u;

struct NitroAudioBridgeAbi {
  uint32_t magic;
  uint32_t struct_size;
  uint32_t version;
  uint32_t reserved;
  void* context;

  void (*retain)(void* context);
  void (*release)(void* context);
  int (*try_retain)(void* context);

  int (*process_capture_float_in_place)(
      void* context,
      float* const* channels,
      size_t frames_per_channel,
      int32_t sample_rate_hz,
      int32_t num_channels);

  int (*process_capture_in_place)(
      void* context,
      int16_t* samples,
      size_t frames_per_channel,
      int32_t sample_rate_hz,
      int32_t num_channels);

  void (*on_capture_tap)(
      void* context,
      const float* const* channels,
      size_t frames_per_channel,
      int32_t sample_rate_hz,
      int32_t num_channels,
      int64_t timestamp_ns);

  void (*on_playout_tap)(
      void* context,
      const float* const* channels,
      size_t frames_per_channel,
      int32_t sample_rate_hz,
      int32_t num_channels,
      int64_t timestamp_ns);
};

inline bool nitroValidateAudioBridgeRaw(int64_t raw_ptr) {
  if (raw_ptr == 0) {
    return false;
  }
  uint32_t header[3] = {0, 0, 0};
  std::memcpy(
      header,
      reinterpret_cast<const void*>(static_cast<uintptr_t>(raw_ptr)),
      sizeof(header));
  const size_t min_size =
      offsetof(NitroAudioBridgeAbi, on_playout_tap) +
      sizeof(NitroAudioBridgeAbi::on_playout_tap);
  return header[0] == kNitroAudioBridgeMagic &&
         header[1] >= min_size &&
         header[2] >= kNitroAudioBridgeVersion;
}

inline bool nitroRetainAudioBridge(const NitroAudioBridgeAbi* bridge) {
  if (bridge->try_retain != nullptr && bridge->release != nullptr) {
    return bridge->try_retain(bridge->context) != 0;
  }
  if (bridge->retain != nullptr && bridge->release != nullptr) {
    bridge->retain(bridge->context);
    return true;
  }
  return false;
}

inline void nitroReleaseAudioBridge(const NitroAudioBridgeAbi* bridge) {
  if (bridge != nullptr && bridge->release != nullptr) {
    bridge->release(bridge->context);
  }
}

class NitroAudioBridgeHolder {
 public:
  ~NitroAudioBridgeHolder() { SetBridgePointer(0); }

  void SetBridgePointer(int64_t raw_ptr) {
    const NitroAudioBridgeAbi* incoming = nullptr;
    if (raw_ptr != 0) {
      if (!nitroValidateAudioBridgeRaw(raw_ptr)) {
        return;
      }
      const auto* candidate =
          reinterpret_cast<const NitroAudioBridgeAbi*>(static_cast<uintptr_t>(raw_ptr));
      if (nitroRetainAudioBridge(candidate)) {
        incoming = candidate;
      } else {
        return;
      }
    }

    const NitroAudioBridgeAbi* previous = nullptr;
    {
      std::lock_guard<std::mutex> lock(mutex_);
      previous = active_;
      active_ = incoming;
      has_active_.store(incoming != nullptr, std::memory_order_release);
    }
    // Release old bridge strictly outside mutex_ to prevent deadlock on last-ref teardown.
    nitroReleaseAudioBridge(previous);
  }

  const NitroAudioBridgeAbi* AcquireActive() {
    if (!has_active_.load(std::memory_order_acquire)) {
      return nullptr;
    }
    std::lock_guard<std::mutex> lock(mutex_);
    if (active_ == nullptr) {
      return nullptr;
    }
    if (!nitroRetainAudioBridge(active_)) {
      return nullptr;
    }
    return active_;
  }

  static void ReleaseActive(const NitroAudioBridgeAbi* bridge) {
    nitroReleaseAudioBridge(bridge);
  }

 private:
  std::mutex mutex_;
  const NitroAudioBridgeAbi* active_ = nullptr;
  std::atomic<bool> has_active_{false};
};

class NitroCapturePostProcessing final : public ::webrtc::CustomProcessing {
 public:
  explicit NitroCapturePostProcessing(std::shared_ptr<NitroAudioBridgeHolder> holder)
      : holder_(std::move(holder)) {}

  void Initialize(int sample_rate_hz, int num_channels) override {
    sample_rate_hz_ = sample_rate_hz;
    (void)num_channels;
  }

  void Process(::webrtc::AudioBuffer* audio) override {
    if (audio == nullptr || holder_ == nullptr) {
      return;
    }
    const NitroAudioBridgeAbi* bridge = holder_->AcquireActive();
    if (bridge == nullptr) {
      return;
    }

    const size_t frames = audio->num_frames();
    const int32_t channels = static_cast<int32_t>(audio->num_channels());
    const int32_t rate =
        sample_rate_hz_ > 0 ? sample_rate_hz_ : static_cast<int32_t>(frames * 100);
    float* const* channel_ptrs = audio->channels();

    if (bridge->process_capture_float_in_place != nullptr) {
      (void)bridge->process_capture_float_in_place(
          bridge->context, channel_ptrs, frames, rate, channels);
    } else if (bridge->process_capture_in_place != nullptr && frames > 0 && channels > 0) {
      const size_t total = frames * static_cast<size_t>(channels);
      if (pcm16_scratch_.size() < total) {
        pcm16_scratch_.resize(total);
      }
      for (size_t f = 0; f < frames; ++f) {
        for (int32_t c = 0; c < channels; ++c) {
          const float clamped =
              std::clamp(std::round(channel_ptrs[c][f]), -32768.0f, 32767.0f);
          pcm16_scratch_[f * static_cast<size_t>(channels) + static_cast<size_t>(c)] =
              static_cast<int16_t>(clamped);
        }
      }
      if (bridge->process_capture_in_place(
              bridge->context, pcm16_scratch_.data(), frames, rate, channels) == 0) {
        for (size_t f = 0; f < frames; ++f) {
          for (int32_t c = 0; c < channels; ++c) {
            channel_ptrs[c][f] = static_cast<float>(
                pcm16_scratch_[f * static_cast<size_t>(channels) + static_cast<size_t>(c)]);
          }
        }
      }
    }

    if (bridge->on_capture_tap != nullptr) {
      const int64_t ts_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
                                std::chrono::steady_clock::now().time_since_epoch())
                                .count();
      bridge->on_capture_tap(
          bridge->context,
          const_cast<const float* const*>(channel_ptrs),
          frames,
          rate,
          channels,
          ts_ns);
    }

    NitroAudioBridgeHolder::ReleaseActive(bridge);
  }

  std::string ToString() const override { return "NitroCapturePostProcessing"; }

 private:
  std::shared_ptr<NitroAudioBridgeHolder> holder_;
  int32_t sample_rate_hz_ = 48000;
  std::vector<int16_t> pcm16_scratch_;
};

class NitroRenderPreProcessing final : public ::webrtc::CustomProcessing {
 public:
  explicit NitroRenderPreProcessing(std::shared_ptr<NitroAudioBridgeHolder> holder)
      : holder_(std::move(holder)) {}

  void Initialize(int sample_rate_hz, int num_channels) override {
    sample_rate_hz_ = sample_rate_hz;
    (void)num_channels;
  }

  void Process(::webrtc::AudioBuffer* audio) override {
    if (audio == nullptr || holder_ == nullptr) {
      return;
    }
    const NitroAudioBridgeAbi* bridge = holder_->AcquireActive();
    if (bridge == nullptr) {
      return;
    }
    if (bridge->on_playout_tap != nullptr) {
      const size_t frames = audio->num_frames();
      const int32_t channels = static_cast<int32_t>(audio->num_channels());
      const int32_t rate =
          sample_rate_hz_ > 0 ? sample_rate_hz_ : static_cast<int32_t>(frames * 100);
      const int64_t ts_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
                                std::chrono::steady_clock::now().time_since_epoch())
                                .count();
      bridge->on_playout_tap(
          bridge->context,
          const_cast<const float* const*>(audio->channels()),
          frames,
          rate,
          channels,
          ts_ns);
    }
    NitroAudioBridgeHolder::ReleaseActive(bridge);
  }

  std::string ToString() const override { return "NitroRenderPreProcessing"; }

 private:
  std::shared_ptr<NitroAudioBridgeHolder> holder_;
  int32_t sample_rate_hz_ = 48000;
};

inline std::shared_ptr<NitroAudioBridgeHolder>& GetGlobalNitroAudioBridgeHolder() {
  static auto* holder = new std::shared_ptr<NitroAudioBridgeHolder>(
      std::make_shared<NitroAudioBridgeHolder>());
  return *holder;
}

inline std::unique_ptr<::webrtc::AudioProcessingBuilderInterface>
CreateNitroAudioProcessingBuilder() {
  auto holder = GetGlobalNitroAudioBridgeHolder();
  auto builder = std::make_unique<::webrtc::BuiltinAudioProcessingBuilder>();
  builder->SetCapturePostProcessing(std::make_unique<NitroCapturePostProcessing>(holder));
  builder->SetRenderPreProcessing(std::make_unique<NitroRenderPreProcessing>(holder));
  return builder;
}

}  // namespace
// --- end nitro-ui-webrtc NitroAudioBridge ('NWA1', v1) hook ---
"""

IOS_FACTORY_HEADER_DECL = """
/** Attaches an ABI-stable pure-C NitroAudioBridge* (magic 'NWA1', v1; 0 or nil to detach). */
- (void)setNitroAudioBridgePointer:(nullable NSNumber *)pointer;
"""

IOS_FACTORY_MM_IMPL = """
- (void)setNitroAudioBridgePointer:(nullable NSNumber *)pointer {
  const int64_t rawPtr = pointer ? [pointer longLongValue] : 0;
  GetGlobalNitroAudioBridgeHolder()->SetBridgePointer(rawPtr);
}
"""

ANDROID_FACTORY_JAVA_PUBLIC_JNI_ZERO = """
  public void setNitroAudioBridgePointer(long bridgePointer) {
    PeerConnectionFactoryJni.get().setNitroAudioBridgePointer(bridgePointer);
  }
"""

ANDROID_FACTORY_JAVA_NATIVES_JNI_ZERO = """
    void setNitroAudioBridgePointer(long bridgePointer);
"""

ANDROID_FACTORY_JAVA_LEGACY = """
  public void setNitroAudioBridgePointer(long bridgePointer) {
    nativeSetNitroAudioBridgePointer(bridgePointer);
  }

  private static native void nativeSetNitroAudioBridgePointer(long bridgePointer);
"""

ANDROID_FACTORY_JNI_IMPL = """
static void JNI_PeerConnectionFactory_SetNitroAudioBridgePointer(
    JNIEnv* jni,
    jlong bridgePointer) {
  (void)jni;
  GetGlobalNitroAudioBridgeHolder()->SetBridgePointer(static_cast<int64_t>(bridgePointer));
}
"""


def add_gn_dep(gn_path: Path, target_marker: str, anchor_dep: str, new_dep: str) -> None:
  text = gn_path.read_text(encoding="utf-8")
  target_idx = text.find(target_marker)
  if target_idx == -1:
    raise RuntimeError(f"Could not find target `{target_marker}` in {gn_path}")
  deps_idx = text.find("deps = [", target_idx)
  if deps_idx == -1:
    raise RuntimeError(f"Could not find `deps = [` inside `{target_marker}` in {gn_path}")
  deps_end = text.find("]", deps_idx)
  if deps_end == -1:
    raise RuntimeError(f"Could not find closing `]` for deps in `{target_marker}` in {gn_path}")

  deps_block = text[deps_idx:deps_end]
  if new_dep in deps_block:
    print(f"[gn] Already has {new_dep} in {gn_path} ({target_marker})")
    return
  if anchor_dep not in deps_block:
    raise RuntimeError(
        f"Could not find anchor dep `{anchor_dep}` inside `{target_marker}` in {gn_path}"
    )
  updated_block = deps_block.replace(anchor_dep, f"{anchor_dep}\n        {new_dep}", 1)
  # Match indentation of anchor_dep line cleanly.
  anchor_line_match = re.search(rf"^([ \t]*){re.escape(anchor_dep)}", deps_block, re.MULTILINE)
  if anchor_line_match:
    indent = anchor_line_match.group(1)
    updated_block = deps_block.replace(anchor_dep, f"{anchor_dep}\n{indent}{new_dep}", 1)

  gn_path.write_text(text[:deps_idx] + updated_block + text[deps_end:], encoding="utf-8")
  print(f"[gn] Added {new_dep} to {target_marker} in {gn_path}")


def patch_ios(webrtc_src: Path) -> None:
  header_path = webrtc_src / "sdk/objc/api/peerconnection/RTCPeerConnectionFactory.h"
  mm_path = webrtc_src / "sdk/objc/api/peerconnection/RTCPeerConnectionFactory.mm"
  sdk_gn_path = webrtc_src / "sdk/BUILD.gn"

  for p in (header_path, mm_path, sdk_gn_path):
    if not p.exists():
      raise FileNotFoundError(f"Expected upstream iOS WebRTC file not found: {p}")

  header_text = header_path.read_text(encoding="utf-8")
  if "setNitroAudioBridgePointer:" not in header_text:
    idx = header_text.rfind("@end")
    if idx == -1:
      raise RuntimeError(f"Could not find @end in {header_path}")
    header_text = header_text[:idx] + IOS_FACTORY_HEADER_DECL + "\n" + header_text[idx:]
    header_path.write_text(header_text, encoding="utf-8")
    print(f"[ios] Patched {header_path}")
  else:
    print(f"[ios] Already patched {header_path}")

  mm_text = mm_path.read_text(encoding="utf-8")
  if "GetGlobalNitroAudioBridgeHolder" not in mm_text:
    # 1. Replace upstream `std::make_unique<webrtc::BuiltinAudioProcessingBuilder>()` inside
    #    `initWithMediaAndDependencies:` BEFORE inserting our preamble (which constructs it).
    builder_re = re.compile(
        r"std::make_unique<\s*(?:::)?webrtc::BuiltinAudioProcessingBuilder\s*>\s*\(\s*\)"
    )
    if builder_re.search(mm_text):
      mm_text, count = builder_re.subn("CreateNitroAudioProcessingBuilder()", mm_text, count=1)
      if count != 1:
        raise RuntimeError(f"Expected to replace BuiltinAudioProcessingBuilder in {mm_path}")
    else:
      create_match = re.search(
          r"CreateModularPeerConnectionFactory\s*\(\s*std::move\s*\(\s*dependencies\s*\)\s*\)",
          mm_text,
      )
      if not create_match:
        raise RuntimeError(
            f"Could not locate BuiltinAudioProcessingBuilder or CreateModularPeerConnectionFactory in {mm_path}"
        )
      line_start = mm_text.rfind("\n", 0, create_match.start()) + 1
      fallback_hook = (
          "  if (dependencies.audio_processing_builder == nullptr) {\n"
          "    dependencies.audio_processing_builder = CreateNitroAudioProcessingBuilder();\n"
          "  }\n"
      )
      mm_text = mm_text[:line_start] + fallback_hook + mm_text[line_start:]

    # 2. Insert #includes + anonymous-namespace bridge right before `@implementation`.
    impl_match = re.search(
        r"@implementation\s+RTC_OBJC_TYPE\s*\(\s*RTCPeerConnectionFactory\s*\)",
        mm_text,
    )
    if not impl_match:
      raise RuntimeError(f"Could not locate @implementation RTCPeerConnectionFactory in {mm_path}")
    mm_text = (
        mm_text[: impl_match.start()]
        + NITRO_AUDIO_BRIDGE_INCLUDES
        + NITRO_AUDIO_BRIDGE_CPP_BODY
        + "\n"
        + mm_text[impl_match.start() :]
    )

    # 3. Insert ObjC selector right before `@end`.
    end_idx = mm_text.rfind("@end")
    if end_idx == -1:
      raise RuntimeError(f"Could not find @end in {mm_path}")
    mm_text = mm_text[:end_idx] + IOS_FACTORY_MM_IMPL + "\n" + mm_text[end_idx:]
    mm_path.write_text(mm_text, encoding="utf-8")
    print(f"[ios] Patched {mm_path}")
  else:
    print(f"[ios] Already patched {mm_path}")

  add_gn_dep(
      sdk_gn_path,
      'rtc_library("peerconnectionfactory_base_objc")',
      '"../api/audio:builtin_audio_processing_builder",',
      '"../modules/audio_processing:audio_buffer",',
  )


def patch_android(webrtc_src: Path) -> None:
  java_path = webrtc_src / "sdk/android/api/org/webrtc/PeerConnectionFactory.java"
  cc_path = webrtc_src / "sdk/android/src/jni/pc/peer_connection_factory.cc"
  android_gn_path = webrtc_src / "sdk/android/BUILD.gn"

  for p in (java_path, cc_path, android_gn_path):
    if not p.exists():
      raise FileNotFoundError(f"Expected upstream Android WebRTC file not found: {p}")

  java_text = java_path.read_text(encoding="utf-8")
  if "setNitroAudioBridgePointer" not in java_text:
    natives_match = re.search(r"@NativeMethods\s+interface\s+Natives\s*\{", java_text)
    if natives_match:
      public_insert = natives_match.start()
      java_text = (
          java_text[:public_insert]
          + ANDROID_FACTORY_JAVA_PUBLIC_JNI_ZERO
          + "\n  "
          + java_text[public_insert:]
      )
      natives_match = re.search(r"@NativeMethods\s+interface\s+Natives\s*\{", java_text)
      assert natives_match is not None
      close_natives_idx = java_text.find("}", natives_match.end())
      if close_natives_idx == -1:
        raise RuntimeError(f"Could not find closing brace for @NativeMethods in {java_path}")
      java_text = (
          java_text[:close_natives_idx]
          + ANDROID_FACTORY_JAVA_NATIVES_JNI_ZERO
          + "  "
          + java_text[close_natives_idx:]
      )
      java_path.write_text(java_text, encoding="utf-8")
      print(f"[android] Patched {java_path} (jni_zero)")
    else:
      last_brace = java_text.rfind("}")
      if last_brace == -1:
        raise RuntimeError(f"Could not find closing brace in {java_path}")
      java_text = (
          java_text[:last_brace] + ANDROID_FACTORY_JAVA_LEGACY + "\n" + java_text[last_brace:]
      )
      java_path.write_text(java_text, encoding="utf-8")
      print(f"[android] Patched {java_path} (legacy native)")
  else:
    print(f"[android] Already patched {java_path}")

  cc_text = cc_path.read_text(encoding="utf-8")
  if "GetGlobalNitroAudioBridgeHolder" not in cc_text:
    # 1. Replace upstream `std::make_unique<BuiltinAudioProcessingBuilder>()` in
    #    `CreatePeerConnectionFactoryForJava(...)` BEFORE inserting our preamble.
    builder_re = re.compile(
        r"std::make_unique<\s*(?:(?:::)?webrtc::)?BuiltinAudioProcessingBuilder\s*>\s*\(\s*\)"
    )
    if builder_re.search(cc_text):
      cc_text, count = builder_re.subn("CreateNitroAudioProcessingBuilder()", cc_text, count=1)
      if count != 1:
        raise RuntimeError(f"Expected to replace BuiltinAudioProcessingBuilder in {cc_path}")
    else:
      create_match = re.search(
          r"CreateModularPeerConnectionFactory\s*\(\s*std::move\s*\(\s*dependencies\s*\)\s*\)",
          cc_text,
      )
      if not create_match:
        raise RuntimeError(
            f"Could not locate BuiltinAudioProcessingBuilder or CreateModularPeerConnectionFactory in {cc_path}"
        )
      line_start = cc_text.rfind("\n", 0, create_match.start()) + 1
      fallback_hook = (
          "  if (!dependencies.audio_processing_builder) {\n"
          "    dependencies.audio_processing_builder = CreateNitroAudioProcessingBuilder();\n"
          "  }\n"
      )
      cc_text = cc_text[:line_start] + fallback_hook + cc_text[line_start:]

    # 2. Insert #includes at file scope BEFORE `namespace webrtc {` or `namespace webrtc::jni {`.
    webrtc_ns_match = re.search(r"namespace\s+webrtc(?:\s*::\s*jni)?\s*\{", cc_text)
    if not webrtc_ns_match:
      raise RuntimeError(f"Could not find namespace webrtc in {cc_path}")
    cc_text = (
        cc_text[: webrtc_ns_match.start()]
        + NITRO_AUDIO_BRIDGE_INCLUDES
        + "\n"
        + cc_text[webrtc_ns_match.start() :]
    )

    # 3. Insert anonymous-namespace bridge right AFTER `namespace jni {` or `namespace webrtc::jni {`.
    jni_open_match = re.search(r"namespace\s+(?:webrtc\s*::\s*)?jni\s*\{", cc_text)
    if not jni_open_match:
      raise RuntimeError(f"Could not locate namespace jni / webrtc::jni in {cc_path}")
    cc_text = (
        cc_text[: jni_open_match.end()]
        + "\n"
        + NITRO_AUDIO_BRIDGE_CPP_BODY
        + "\n"
        + cc_text[jni_open_match.end() :]
    )

    # 4. Insert JNI entrypoint strictly INSIDE `namespace jni` (before `}  // namespace jni`).
    close_matches = list(re.finditer(r"\}\s*//\s*namespace\s+(?:webrtc\s*::\s*)?jni\b", cc_text))
    if not close_matches:
      raise RuntimeError(f"Could not locate closing namespace jni comment in {cc_path}")
    end_idx = close_matches[-1].start()
    cc_text = cc_text[:end_idx] + ANDROID_FACTORY_JNI_IMPL + "\n" + cc_text[end_idx:]

    cc_path.write_text(cc_text, encoding="utf-8")
    print(f"[android] Patched {cc_path}")
  else:
    print(f"[android] Already patched {cc_path}")

  add_gn_dep(
      android_gn_path,
      'rtc_library("peerconnection_jni")',
      '"../../api/audio:builtin_audio_processing_builder",',
      '"../../modules/audio_processing:audio_buffer",',
  )


def main() -> int:
  parser = argparse.ArgumentParser(description="Apply NitroAudioBridge (NWA1) hooks to WebRTC")
  parser.add_argument("webrtc_src", type=Path, help="Path to Chromium WebRTC src/ checkout")
  parser.add_argument(
      "--platform",
      choices=["ios", "android", "all"],
      default="all",
      help="Target platform(s) to patch",
  )
  args = parser.parse_args()

  if args.platform in ("ios", "all"):
    patch_ios(args.webrtc_src)
  if args.platform in ("android", "all"):
    patch_android(args.webrtc_src)
  return 0


if __name__ == "__main__":
  sys.exit(main())
