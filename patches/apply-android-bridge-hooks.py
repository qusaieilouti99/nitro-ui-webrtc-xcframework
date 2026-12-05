#!/usr/bin/env python3
"""
Applies minimal, additive, ABI-stable C plugin bridge hooks to upstream Chromium WebRTC's
Android SDK:
  - sdk/android/api/org/webrtc/RtpSender.java
  - sdk/android/src/jni/pc/rtp_sender.cc
  - sdk/android/api/org/webrtc/RtpReceiver.java
  - sdk/android/src/jni/pc/rtp_receiver.cc

Exposes on `org.webrtc.RtpSender`:
  - `setNitroFrameEncryptorBridge(long bridgePointer)` & `setNativeFrameEncryptorPointer(long)`
    (pure-C `NitroFrameCryptorBridge*`, magic `0x4E574331` / 'NWC1', v1 + v2; no raw pointer fallback)
  - `setNativeFrameTransformerPointer(long bridgePointer)` & `setNitroFrameTransformerBridge(long)`
    (pure-C `NitroEncodedFrameTransformerBridge*`, magic `0x4E575431` / 'NWT1', v1)

Exposes on `org.webrtc.RtpReceiver`:
  - `setNitroFrameDecryptorBridge(long bridgePointer)` & `setNativeFrameDecryptorPointer(long)`
    (pure-C `NitroFrameCryptorBridge*`, magic `0x4E574331` / 'NWC1', v1 + v2; no raw pointer fallback)
  - `setNativeFrameTransformerPointer(long bridgePointer)` & `setNitroFrameTransformerBridge(long)`
    (pure-C `NitroEncodedFrameTransformerBridge*`, magic `0x4E575431` / 'NWT1', v1)

Supports both Chromium M159+ (`@NativeMethods interface Natives` + `NativeLifecycleLock` +
`std::span` + `GetRtpTimestampInfo()`) and older branches (legacy `native*` JNI + `ArrayView`),
as well as both `namespace webrtc {\nnamespace jni {` and `namespace webrtc::jni {`.
Compiles cleanly with `-fno-rtti`.
"""

from pathlib import Path
import re
import sys


SENDER_JAVA_PUBLIC_JNI_ZERO = """
  public void setNitroFrameEncryptorBridge(long bridgePointer) {
    if (bridgePointer == 0L) {
      lifecycleLock.runIfAlive(
          sender -> RtpSenderJni.get().setNitroFrameEncryptorBridge(sender, 0L));
      return;
    }
    lifecycleLock.run(
        sender -> RtpSenderJni.get().setNitroFrameEncryptorBridge(sender, bridgePointer));
  }

  public void setNativeFrameEncryptorPointer(long bridgePointer) {
    setNitroFrameEncryptorBridge(bridgePointer);
  }

  public void setNativeFrameTransformerPointer(long bridgePointer) {
    if (bridgePointer == 0L) {
      lifecycleLock.runIfAlive(
          sender -> RtpSenderJni.get().setNativeFrameTransformerPointer(sender, 0L));
      return;
    }
    lifecycleLock.run(
        sender -> RtpSenderJni.get().setNativeFrameTransformerPointer(sender, bridgePointer));
  }

  public void setNitroFrameTransformerBridge(long bridgePointer) {
    setNativeFrameTransformerPointer(bridgePointer);
  }
"""

SENDER_JAVA_NATIVES_JNI_ZERO = """
    void setNitroFrameEncryptorBridge(long rtpSender, long bridgePointer);

    void setNativeFrameTransformerPointer(long rtpSender, long bridgePointer);
"""

RECEIVER_JAVA_PUBLIC_JNI_ZERO = """
  public void setNitroFrameDecryptorBridge(long bridgePointer) {
    if (bridgePointer == 0L) {
      lifecycleLock.runIfAlive(
          receiver -> RtpReceiverJni.get().setNitroFrameDecryptorBridge(receiver, 0L));
      return;
    }
    lifecycleLock.run(
        receiver -> RtpReceiverJni.get().setNitroFrameDecryptorBridge(receiver, bridgePointer));
  }

  public void setNativeFrameDecryptorPointer(long bridgePointer) {
    setNitroFrameDecryptorBridge(bridgePointer);
  }

  public void setNativeFrameTransformerPointer(long bridgePointer) {
    if (bridgePointer == 0L) {
      lifecycleLock.runIfAlive(
          receiver -> RtpReceiverJni.get().setNativeFrameTransformerPointer(receiver, 0L));
      return;
    }
    lifecycleLock.run(
        receiver -> RtpReceiverJni.get().setNativeFrameTransformerPointer(receiver, bridgePointer));
  }

  public void setNitroFrameTransformerBridge(long bridgePointer) {
    setNativeFrameTransformerPointer(bridgePointer);
  }
"""

RECEIVER_JAVA_NATIVES_JNI_ZERO = """
    void setNitroFrameDecryptorBridge(long rtpReceiver, long bridgePointer);

    void setNativeFrameTransformerPointer(long rtpReceiver, long bridgePointer);
"""

SENDER_JAVA_LEGACY = """
  public void setNitroFrameEncryptorBridge(long bridgePointer) {
    checkRtpSenderExists();
    nativeSetNitroFrameEncryptorBridge(nativeRtpSender, bridgePointer);
  }

  public void setNativeFrameEncryptorPointer(long bridgePointer) {
    setNitroFrameEncryptorBridge(bridgePointer);
  }

  public void setNativeFrameTransformerPointer(long bridgePointer) {
    checkRtpSenderExists();
    nativeSetNativeFrameTransformerPointer(nativeRtpSender, bridgePointer);
  }

  public void setNitroFrameTransformerBridge(long bridgePointer) {
    setNativeFrameTransformerPointer(bridgePointer);
  }

  private static native void nativeSetNitroFrameEncryptorBridge(
      long rtpSender, long bridgePointer);

  private static native void nativeSetNativeFrameTransformerPointer(
      long rtpSender, long bridgePointer);
"""

RECEIVER_JAVA_LEGACY = """
  public void setNitroFrameDecryptorBridge(long bridgePointer) {
    checkRtpReceiverExists();
    nativeSetNitroFrameDecryptorBridge(nativeRtpReceiver, bridgePointer);
  }

  public void setNativeFrameDecryptorPointer(long bridgePointer) {
    setNitroFrameDecryptorBridge(bridgePointer);
  }

  public void setNativeFrameTransformerPointer(long bridgePointer) {
    checkRtpReceiverExists();
    nativeSetNativeFrameTransformerPointer(nativeRtpReceiver, bridgePointer);
  }

  public void setNitroFrameTransformerBridge(long bridgePointer) {
    setNativeFrameTransformerPointer(bridgePointer);
  }

  private static native void nativeSetNitroFrameDecryptorBridge(
      long rtpReceiver, long bridgePointer);

  private static native void nativeSetNativeFrameTransformerPointer(
      long rtpReceiver, long bridgePointer);
"""


def build_includes_cpp(*, crypto_uses_span: bool, transformer_uses_span: bool) -> str:
    lines = [
        "// --- nitro-ui-webrtc ABI-stable FrameCryptor + FrameTransformer bridge includes ---",
        "#include <cstdint>",
        "#include <cstring>",
        "#include <memory>",
        "#include <mutex>",
        "#include <optional>",
        "#include <string>",
        "#include <unordered_map>",
        "#include <utility>",
        "#include <variant>",
        "#include <vector>",
    ]
    if crypto_uses_span or transformer_uses_span:
        lines.append("#include <span>")
    if (not crypto_uses_span) or (not transformer_uses_span):
        lines.append('#include "api/array_view.h"')
    lines.extend(
        [
            '#include "api/crypto/frame_decryptor_interface.h"',
            '#include "api/crypto/frame_encryptor_interface.h"',
            '#include "api/frame_transformer_interface.h"',
            '#include "api/make_ref_counted.h"',
            '#include "api/media_types.h"',
            '#include "api/scoped_refptr.h"',
            '#include "api/video/video_codec_type.h"',
            '#include "api/video/video_frame_metadata.h"',
            "// --- end nitro-ui-webrtc bridge includes ---",
            "",
        ]
    )
    return "\n".join(lines)


def build_common_bridge_cpp(
    *,
    crypto_uses_span: bool,
    transformer_uses_span: bool,
    has_rtp_timestamp_info: bool,
) -> str:
    crypto_const_view = (
        "std::span<const uint8_t>" if crypto_uses_span else "::webrtc::ArrayView<const uint8_t>"
    )
    crypto_mut_view = (
        "std::span<uint8_t>" if crypto_uses_span else "::webrtc::ArrayView<uint8_t>"
    )
    transform_const_view = (
        "std::span<const uint8_t>"
        if transformer_uses_span
        else "::webrtc::ArrayView<const uint8_t>"
    )
    timestamp_expr = (
        "std::visit([](const auto& ts) -> uint32_t { return ts.value; }, "
        "frame->GetRtpTimestampInfo())"
        if has_rtp_timestamp_info
        else "frame->GetTimestamp()"
    )

    return f"""
// --- nitro-ui-webrtc ABI-stable FrameCryptor (v1+v2) & FrameTransformer (v1) bridges ---
namespace {{
constexpr uint32_t kNitroFrameCryptorBridgeMagic = 0x4E574331u;             // 'NWC1'
constexpr uint32_t kNitroEncodedFrameTransformerBridgeMagic = 0x4E575431u;  // 'NWT1'

constexpr int kNitroEncodedTransformModified = 0;
constexpr int kNitroEncodedTransformPassthrough = 1;

using NitroCryptoConstByteView = {crypto_const_view};
using NitroCryptoMutableByteView = {crypto_mut_view};
using NitroTransformConstByteView = {transform_const_view};

inline int mapNitroMediaType(::webrtc::MediaType media_type) {{
  switch (media_type) {{
    case ::webrtc::MediaType::AUDIO:
      return 0;
    case ::webrtc::MediaType::VIDEO:
      return 1;
    case ::webrtc::MediaType::DATA:
      return 2;
    default:
      return -1;
  }}
}}

inline int32_t mapNitroVideoCodec(::webrtc::VideoCodecType codec) {{
  switch (codec) {{
    case ::webrtc::kVideoCodecVP8:
      return 1;  // NITRO_VIDEO_CODEC_VP8
    case ::webrtc::kVideoCodecVP9:
      return 2;  // NITRO_VIDEO_CODEC_VP9
    case ::webrtc::kVideoCodecAV1:
      return 3;  // NITRO_VIDEO_CODEC_AV1
    case ::webrtc::kVideoCodecH264:
      return 4;  // NITRO_VIDEO_CODEC_H264
    case ::webrtc::kVideoCodecH265:
      return 5;  // NITRO_VIDEO_CODEC_H265
    case ::webrtc::kVideoCodecGeneric:
    default:
      return 0;  // NITRO_VIDEO_CODEC_UNKNOWN
  }}
}}

inline std::string asciiLower(const std::string& input) {{
  std::string out;
  out.reserve(input.size());
  for (char ch : input) {{
    if (ch >= 'A' && ch <= 'Z') {{
      out.push_back(static_cast<char>(ch - 'A' + 'a'));
    }} else {{
      out.push_back(ch);
    }}
  }}
  return out;
}}

inline int32_t inferNitroCodecFromMimeType(const std::string& mime_type) {{
  const std::string lower = asciiLower(mime_type);
  if (lower.find("vp8") != std::string::npos) return 1;
  if (lower.find("vp9") != std::string::npos) return 2;
  if (lower.find("av1") != std::string::npos) return 3;
  if (lower.find("h264") != std::string::npos || lower.find("avc") != std::string::npos) return 4;
  if (lower.find("h265") != std::string::npos || lower.find("hevc") != std::string::npos) return 5;
  if (lower.find("opus") != std::string::npos) return 6;
  return 0;
}}

struct NitroFrameCryptorBridgeC {{
  // v1 ABI (fields 1..7)
  uint32_t magic;
  uint32_t version;
  void* context;
  int (*encrypt)(void* ctx,
                 int media_type,
                 uint32_t ssrc,
                 const uint8_t* in_data,
                 size_t in_size,
                 uint8_t* out_data,
                 size_t out_capacity,
                 size_t* out_written);
  int (*decrypt)(void* ctx,
                 int media_type,
                 uint32_t ssrc,
                 const uint8_t* in_data,
                 size_t in_size,
                 uint8_t* out_data,
                 size_t out_capacity,
                 size_t* out_written);
  size_t (*max_ciphertext_byte_size)(void* ctx, size_t plaintext_size);
  size_t (*max_plaintext_byte_size)(void* ctx, size_t ciphertext_size);

  // v2 ABI (only read when version >= 2)
  void (*retain)(void* ctx);
  void (*release)(void* ctx);
  int (*encrypt_v2)(void* ctx,
                    int media_type,
                    uint32_t ssrc,
                    const uint8_t* aad,
                    size_t aad_size,
                    const uint8_t* in_data,
                    size_t in_size,
                    uint8_t* out_data,
                    size_t out_capacity,
                    size_t* out_written);
  int (*decrypt_v2)(void* ctx,
                    int media_type,
                    uint32_t ssrc,
                    const uint32_t* csrcs,
                    size_t csrc_count,
                    const uint8_t* aad,
                    size_t aad_size,
                    const uint8_t* in_data,
                    size_t in_size,
                    uint8_t* out_data,
                    size_t out_capacity,
                    size_t* out_written);
}};

struct NitroEncodedFrameMetadataC {{
  int32_t media_type;
  int32_t video_codec;
  uint8_t is_keyframe;
  uint8_t payload_type;
  uint16_t reserved;
  uint32_t ssrc;
  uint32_t timestamp;
  uint32_t reserved2;
  const uint32_t* csrcs;
  size_t csrc_count;
}};

struct NitroEncodedFrameTransformerBridgeC {{
  uint32_t magic;
  uint32_t struct_size;
  uint32_t version;
  uint32_t reserved;
  void* context;
  void (*retain)(void* ctx);
  void (*release)(void* ctx);
  int (*transform)(void* ctx,
                   const NitroEncodedFrameMetadataC* metadata,
                   const uint8_t* in_data,
                   size_t in_size,
                   uint8_t* out_data,
                   size_t out_capacity,
                   size_t* out_written);
  size_t (*max_output_byte_size)(void* ctx, size_t input_size);
}};

class NitroBridgeFrameTransformer : public ::webrtc::FrameTransformerInterface {{
 public:
  NitroBridgeFrameTransformer(const NitroEncodedFrameTransformerBridgeC* bridge,
                              ::webrtc::MediaType media_type)
      : bridge_(bridge), media_type_(media_type) {{
    if (bridge_ && bridge_->retain) {{
      bridge_->retain(bridge_->context);
    }}
  }}

  ~NitroBridgeFrameTransformer() override {{
    if (bridge_ && bridge_->release) {{
      bridge_->release(bridge_->context);
    }}
  }}

  void Transform(
      std::unique_ptr<::webrtc::TransformableFrameInterface> frame) override {{
    if (!frame || !bridge_ || !bridge_->transform) {{
      return;
    }}

    const uint32_t ssrc = frame->GetSsrc();
    ::webrtc::scoped_refptr<::webrtc::TransformedFrameCallback> callback;
    {{
      std::lock_guard<std::mutex> lock(callback_mutex_);
      auto it = sink_callbacks_.find(ssrc);
      if (it != sink_callbacks_.end()) {{
        callback = it->second;
      }} else {{
        callback = default_callback_;
      }}
    }}
    if (!callback) {{
      return;
    }}

    NitroEncodedFrameMetadataC meta{{}};
    const std::string mime = frame->GetMimeType();
    const std::string mime_lower = asciiLower(mime);
    const bool is_video = (media_type_ == ::webrtc::MediaType::VIDEO);
    const bool is_audio = (media_type_ == ::webrtc::MediaType::AUDIO);

    if (is_video) {{
      meta.media_type = 1;  // NITRO_ENCODED_MEDIA_VIDEO
    }} else if (is_audio) {{
      meta.media_type = 0;  // NITRO_ENCODED_MEDIA_AUDIO
    }} else if (mime_lower.rfind("video/", 0) == 0) {{
      meta.media_type = 1;
    }} else if (mime_lower.rfind("audio/", 0) == 0) {{
      meta.media_type = 0;
    }} else {{
      meta.media_type = 2;  // NITRO_ENCODED_MEDIA_DATA
    }}

    meta.payload_type = frame->GetPayloadType();
    meta.ssrc = ssrc;
    meta.timestamp = {timestamp_expr};

    std::optional<::webrtc::VideoFrameMetadata> video_meta;
    if (is_video) {{
      auto* video_frame =
          static_cast<::webrtc::TransformableVideoFrameInterface*>(frame.get());
      meta.is_keyframe = video_frame->IsKeyFrame() ? 1u : 0u;
      video_meta.emplace(video_frame->Metadata());
      meta.video_codec = mapNitroVideoCodec(video_meta->GetCodec());
      if (meta.video_codec == 0) {{
        meta.video_codec = inferNitroCodecFromMimeType(mime);
      }}
      const auto& csrcs = video_meta->GetCsrcs();
      meta.csrcs = csrcs.empty() ? nullptr : csrcs.data();
      meta.csrc_count = csrcs.size();
    }} else if (is_audio) {{
      auto* audio_frame =
          static_cast<::webrtc::TransformableAudioFrameInterface*>(frame.get());
      meta.is_keyframe = 0u;
      meta.video_codec = inferNitroCodecFromMimeType(mime);
      const auto csrcs = audio_frame->GetContributingSources();
      meta.csrcs = csrcs.empty() ? nullptr : csrcs.data();
      meta.csrc_count = csrcs.size();
    }} else {{
      meta.is_keyframe = 0u;
      meta.video_codec = inferNitroCodecFromMimeType(mime);
    }}

    const auto in_data = frame->GetData();
    size_t out_capacity = in_data.size();
    if (bridge_->max_output_byte_size) {{
      out_capacity =
          bridge_->max_output_byte_size(bridge_->context, in_data.size());
    }}
    if (out_capacity == 0 && !in_data.empty()) {{
      out_capacity = in_data.size();
    }}

    std::vector<uint8_t> out_buffer(out_capacity);
    size_t out_written = 0;
    const int action = bridge_->transform(
        bridge_->context,
        &meta,
        in_data.empty() ? nullptr : in_data.data(),
        in_data.size(),
        out_buffer.empty() ? nullptr : out_buffer.data(),
        out_buffer.size(),
        &out_written);

    if (action == kNitroEncodedTransformModified) {{
      if (out_written > out_buffer.size()) {{
        return;
      }}
      frame->SetData(NitroTransformConstByteView(
          out_written > 0 ? out_buffer.data() : nullptr, out_written));
      callback->OnTransformedFrame(std::move(frame));
    }} else if (action == kNitroEncodedTransformPassthrough) {{
      callback->OnTransformedFrame(std::move(frame));
    }}
    // NITRO_ENCODED_TRANSFORM_DROP (2) or error (< 0): drop frame cleanly.
  }}

  void RegisterTransformedFrameCallback(
      ::webrtc::scoped_refptr<::webrtc::TransformedFrameCallback> callback)
      override {{
    std::lock_guard<std::mutex> lock(callback_mutex_);
    default_callback_ = std::move(callback);
  }}

  void RegisterTransformedFrameSinkCallback(
      ::webrtc::scoped_refptr<::webrtc::TransformedFrameCallback> callback,
      uint32_t ssrc) override {{
    std::lock_guard<std::mutex> lock(callback_mutex_);
    sink_callbacks_[ssrc] = std::move(callback);
  }}

  void UnregisterTransformedFrameCallback() override {{
    std::lock_guard<std::mutex> lock(callback_mutex_);
    default_callback_ = nullptr;
  }}

  void UnregisterTransformedFrameSinkCallback(uint32_t ssrc) override {{
    std::lock_guard<std::mutex> lock(callback_mutex_);
    sink_callbacks_.erase(ssrc);
  }}

 private:
  const NitroEncodedFrameTransformerBridgeC* bridge_;
  const ::webrtc::MediaType media_type_;
  std::mutex callback_mutex_;
  ::webrtc::scoped_refptr<::webrtc::TransformedFrameCallback> default_callback_;
  std::unordered_map<
      uint32_t,
      ::webrtc::scoped_refptr<::webrtc::TransformedFrameCallback>>
      sink_callbacks_;
}};
"""


def build_sender_bridge_cpp(common_bridge: str) -> str:
    return common_bridge + r"""
class NitroBridgeFrameEncryptor : public ::webrtc::FrameEncryptorInterface {
 public:
  explicit NitroBridgeFrameEncryptor(const NitroFrameCryptorBridgeC* bridge)
      : bridge_(bridge) {
    if (bridge_ && bridge_->version >= 2 && bridge_->retain) {
      bridge_->retain(bridge_->context);
    }
  }

  ~NitroBridgeFrameEncryptor() override {
    if (bridge_ && bridge_->version >= 2 && bridge_->release) {
      bridge_->release(bridge_->context);
    }
  }

  int Encrypt(::webrtc::MediaType media_type,
              uint32_t ssrc,
              NitroCryptoConstByteView additional_data,
              NitroCryptoConstByteView frame,
              NitroCryptoMutableByteView encrypted_frame,
              size_t* bytes_written) override {
    if (!bridge_) return -1;
    const int mapped_media = mapNitroMediaType(media_type);
    if (bridge_->version >= 2 && bridge_->encrypt_v2) {
      return bridge_->encrypt_v2(
          bridge_->context,
          mapped_media,
          ssrc,
          additional_data.empty() ? nullptr : additional_data.data(),
          additional_data.size(),
          frame.empty() ? nullptr : frame.data(),
          frame.size(),
          encrypted_frame.empty() ? nullptr : encrypted_frame.data(),
          encrypted_frame.size(),
          bytes_written);
    }
    if (!bridge_->encrypt) return -1;
    return bridge_->encrypt(
        bridge_->context,
        mapped_media,
        ssrc,
        frame.empty() ? nullptr : frame.data(),
        frame.size(),
        encrypted_frame.empty() ? nullptr : encrypted_frame.data(),
        encrypted_frame.size(),
        bytes_written);
  }

  size_t GetMaxCiphertextByteSize(::webrtc::MediaType media_type,
                                  size_t frame_size) override {
    (void)media_type;
    if (!bridge_ || !bridge_->max_ciphertext_byte_size) return frame_size * 3 + 128;
    return bridge_->max_ciphertext_byte_size(bridge_->context, frame_size);
  }

 private:
  const NitroFrameCryptorBridgeC* bridge_;
};
}  // namespace
// --- end nitro-ui-webrtc bridges ---
"""


def build_receiver_bridge_cpp(common_bridge: str) -> str:
    return common_bridge + r"""
class NitroBridgeFrameDecryptor : public ::webrtc::FrameDecryptorInterface {
 public:
  explicit NitroBridgeFrameDecryptor(const NitroFrameCryptorBridgeC* bridge)
      : bridge_(bridge) {
    if (bridge_ && bridge_->version >= 2 && bridge_->retain) {
      bridge_->retain(bridge_->context);
    }
  }

  ~NitroBridgeFrameDecryptor() override {
    if (bridge_ && bridge_->version >= 2 && bridge_->release) {
      bridge_->release(bridge_->context);
    }
  }

  Result Decrypt(::webrtc::MediaType media_type,
                 const std::vector<uint32_t>& csrcs,
                 NitroCryptoConstByteView additional_data,
                 NitroCryptoConstByteView encrypted_frame,
                 NitroCryptoMutableByteView frame) override {
    if (!bridge_) {
      return Result(Status::kFailedToDecrypt, 0);
    }
    const int mapped_media = mapNitroMediaType(media_type);
    size_t written = 0;
    int rc = -1;
    if (bridge_->version >= 2 && bridge_->decrypt_v2) {
      rc = bridge_->decrypt_v2(
          bridge_->context,
          mapped_media,
          0,
          csrcs.empty() ? nullptr : csrcs.data(),
          csrcs.size(),
          additional_data.empty() ? nullptr : additional_data.data(),
          additional_data.size(),
          encrypted_frame.empty() ? nullptr : encrypted_frame.data(),
          encrypted_frame.size(),
          frame.empty() ? nullptr : frame.data(),
          frame.size(),
          &written);
    } else if (bridge_->decrypt) {
      rc = bridge_->decrypt(
          bridge_->context,
          mapped_media,
          0,
          encrypted_frame.empty() ? nullptr : encrypted_frame.data(),
          encrypted_frame.size(),
          frame.empty() ? nullptr : frame.data(),
          frame.size(),
          &written);
    }
    if (rc == 0) {
      return Result(Status::kOk, written);
    }
    return Result(Status::kFailedToDecrypt, 0);
  }

  size_t GetMaxPlaintextByteSize(::webrtc::MediaType media_type,
                                 size_t encrypted_frame_size) override {
    (void)media_type;
    if (!bridge_ || !bridge_->max_plaintext_byte_size) return encrypted_frame_size;
    return bridge_->max_plaintext_byte_size(bridge_->context, encrypted_frame_size);
  }

 private:
  const NitroFrameCryptorBridgeC* bridge_;
};
}  // namespace
// --- end nitro-ui-webrtc bridges ---
"""


def build_sender_jni_methods(has_set_frame_transformer: bool) -> str:
    setter = (
        "SetFrameTransformer"
        if has_set_frame_transformer
        else "SetEncoderToPacketizerFrameTransformer"
    )
    return f"""
static void JNI_RtpSender_SetNitroFrameEncryptorBridge(
    JNIEnv* jni,
    jlong j_rtp_sender_pointer,
    jlong j_bridge_pointer) {{
  (void)jni;
  auto* sender = reinterpret_cast<::webrtc::RtpSenderInterface*>(j_rtp_sender_pointer);
  if (!sender) {{
    return;
  }}
  if (j_bridge_pointer == 0) {{
    sender->SetFrameEncryptor(nullptr);
    return;
  }}
  uint32_t magic = 0;
  std::memcpy(&magic, reinterpret_cast<const void*>(j_bridge_pointer), sizeof(magic));
  if (magic != kNitroFrameCryptorBridgeMagic) {{
    return;
  }}
  const auto* bridge = reinterpret_cast<const NitroFrameCryptorBridgeC*>(j_bridge_pointer);
  if (bridge->version < 1) {{
    return;
  }}
  if (bridge->version >= 2) {{
    if (!bridge->encrypt_v2 && !bridge->encrypt) {{
      return;
    }}
  }} else if (!bridge->encrypt) {{
    return;
  }}
  sender->SetFrameEncryptor(::webrtc::make_ref_counted<NitroBridgeFrameEncryptor>(bridge));
}}

static void JNI_RtpSender_SetNativeFrameTransformerPointer(
    JNIEnv* jni,
    jlong j_rtp_sender_pointer,
    jlong j_bridge_pointer) {{
  (void)jni;
  auto* sender = reinterpret_cast<::webrtc::RtpSenderInterface*>(j_rtp_sender_pointer);
  if (!sender) {{
    return;
  }}
  if (j_bridge_pointer == 0) {{
    sender->{setter}(nullptr);
    return;
  }}
  uint32_t header[3] = {{0, 0, 0}};
  std::memcpy(header, reinterpret_cast<const void*>(j_bridge_pointer), sizeof(header));
  if (header[0] != kNitroEncodedFrameTransformerBridgeMagic ||
      header[1] < sizeof(NitroEncodedFrameTransformerBridgeC) ||
      header[2] < 1u) {{
    return;
  }}
  const auto* bridge =
      reinterpret_cast<const NitroEncodedFrameTransformerBridgeC*>(j_bridge_pointer);
  if (!bridge->transform) {{
    return;
  }}
  sender->{setter}(
      ::webrtc::make_ref_counted<NitroBridgeFrameTransformer>(bridge, sender->media_type()));
}}
"""


def build_receiver_jni_methods(has_set_frame_transformer: bool) -> str:
    setter = (
        "SetFrameTransformer"
        if has_set_frame_transformer
        else "SetDepacketizerToDecoderFrameTransformer"
    )
    return f"""
static void JNI_RtpReceiver_SetNitroFrameDecryptorBridge(
    JNIEnv* jni,
    jlong j_rtp_receiver_pointer,
    jlong j_bridge_pointer) {{
  (void)jni;
  auto* receiver = reinterpret_cast<::webrtc::RtpReceiverInterface*>(j_rtp_receiver_pointer);
  if (!receiver) {{
    return;
  }}
  if (j_bridge_pointer == 0) {{
    receiver->SetFrameDecryptor(nullptr);
    return;
  }}
  uint32_t magic = 0;
  std::memcpy(&magic, reinterpret_cast<const void*>(j_bridge_pointer), sizeof(magic));
  if (magic != kNitroFrameCryptorBridgeMagic) {{
    return;
  }}
  const auto* bridge = reinterpret_cast<const NitroFrameCryptorBridgeC*>(j_bridge_pointer);
  if (bridge->version < 1) {{
    return;
  }}
  if (bridge->version >= 2) {{
    if (!bridge->decrypt_v2 && !bridge->decrypt) {{
      return;
    }}
  }} else if (!bridge->decrypt) {{
    return;
  }}
  receiver->SetFrameDecryptor(::webrtc::make_ref_counted<NitroBridgeFrameDecryptor>(bridge));
}}

static void JNI_RtpReceiver_SetNativeFrameTransformerPointer(
    JNIEnv* jni,
    jlong j_rtp_receiver_pointer,
    jlong j_bridge_pointer) {{
  (void)jni;
  auto* receiver = reinterpret_cast<::webrtc::RtpReceiverInterface*>(j_rtp_receiver_pointer);
  if (!receiver) {{
    return;
  }}
  if (j_bridge_pointer == 0) {{
    receiver->{setter}(nullptr);
    return;
  }}
  uint32_t header[3] = {{0, 0, 0}};
  std::memcpy(header, reinterpret_cast<const void*>(j_bridge_pointer), sizeof(header));
  if (header[0] != kNitroEncodedFrameTransformerBridgeMagic ||
      header[1] < sizeof(NitroEncodedFrameTransformerBridgeC) ||
      header[2] < 1u) {{
    return;
  }}
  const auto* bridge =
      reinterpret_cast<const NitroEncodedFrameTransformerBridgeC*>(j_bridge_pointer);
  if (!bridge->transform) {{
    return;
  }}
  receiver->{setter}(
      ::webrtc::make_ref_counted<NitroBridgeFrameTransformer>(bridge, receiver->media_type()));
}}
"""


def detect_upstream_api(src: Path) -> tuple[bool, bool, bool, bool]:
    encryptor_h = src / "api/crypto/frame_encryptor_interface.h"
    transformer_h = src / "api/frame_transformer_interface.h"
    sender_iface_h = src / "api/rtp_sender_interface.h"

    crypto_text = encryptor_h.read_text(encoding="utf-8") if encryptor_h.exists() else ""
    transformer_text = transformer_h.read_text(encoding="utf-8") if transformer_h.exists() else ""
    sender_iface_text = sender_iface_h.read_text(encoding="utf-8") if sender_iface_h.exists() else ""

    crypto_uses_span = ("std::span<" in crypto_text) or (not crypto_text)
    transformer_uses_span = ("std::span<" in transformer_text) or (not transformer_text)
    has_rtp_timestamp_info = ("GetRtpTimestampInfo" in transformer_text) or (not transformer_text)
    has_set_frame_transformer = ("SetFrameTransformer(" in sender_iface_text) or (not sender_iface_text)
    return (
        crypto_uses_span,
        transformer_uses_span,
        has_rtp_timestamp_info,
        has_set_frame_transformer,
    )


def patch_java(
    path: Path,
    marker: str,
    public_jni_zero: str,
    natives_jni_zero: str,
    legacy_snippet: str,
) -> None:
    text = path.read_text(encoding="utf-8")
    if marker in text:
        print(f"Already patched: {path}")
        return

    natives_match = re.search(r"@NativeMethods\s+interface\s+Natives\s*\{", text)
    if natives_match:
        # Insert public methods right before `@NativeMethods`
        public_insert = natives_match.start()
        text = text[:public_insert] + public_jni_zero + "\n  " + text[public_insert:]
        # Re-locate `@NativeMethods interface Natives {` and insert native declarations before its `}`
        natives_match = re.search(r"@NativeMethods\s+interface\s+Natives\s*\{", text)
        assert natives_match is not None
        close_natives_idx = text.find("}", natives_match.end())
        if close_natives_idx == -1:
            raise RuntimeError(f"Could not find closing brace for @NativeMethods in {path}")
        text = text[:close_natives_idx] + natives_jni_zero + "  " + text[close_natives_idx:]
        path.write_text(text, encoding="utf-8")
        print(f"Patched Java (jni_zero @NativeMethods): {path}")
        return

    idx = text.rfind("}")
    if idx == -1:
        raise RuntimeError(f"Could not find closing brace in {path}")
    path.write_text(text[:idx] + legacy_snippet + "\n" + text[idx:], encoding="utf-8")
    print(f"Patched Java (legacy native): {path}")


def patch_cc(
    path: Path,
    marker: str,
    includes_cpp: str,
    bridge_cpp: str,
    fn_impl: str,
) -> None:
    text = path.read_text(encoding="utf-8")
    if marker in text:
        print(f"Already patched: {path}")
        return

    # 1. Insert #includes at file scope BEFORE `namespace webrtc {` or `namespace webrtc::jni {`.
    webrtc_ns_match = re.search(r"namespace\s+webrtc(?:\s*::\s*jni)?\s*\{", text)
    if not webrtc_ns_match:
        raise RuntimeError(f"Could not find namespace webrtc in {path}")
    text = text[: webrtc_ns_match.start()] + includes_cpp + "\n" + text[webrtc_ns_match.start() :]

    # 2. Insert anonymous-namespace bridge classes right AFTER `namespace jni {` or
    # `namespace webrtc::jni {`.
    jni_open_match = re.search(r"namespace\s+(?:webrtc\s*::\s*)?jni\s*\{", text)
    if not jni_open_match:
        raise RuntimeError(f"Could not find namespace jni / webrtc::jni in {path}")
    text = text[: jni_open_match.end()] + "\n" + bridge_cpp + "\n" + text[jni_open_match.end() :]

    # 3. Insert JNI functions right BEFORE closing `}  // namespace jni` or
    # `}  // namespace webrtc::jni`.
    close_matches = list(re.finditer(r"\}\s*//\s*namespace\s+(?:webrtc\s*::\s*)?jni\b", text))
    if not close_matches:
        raise RuntimeError(f"Could not find closing namespace jni / webrtc::jni in {path}")
    end_idx = close_matches[-1].start()
    text = text[:end_idx] + fn_impl + "\n" + text[end_idx:]

    path.write_text(text, encoding="utf-8")
    print(f"Patched JNI C++: {path}")


def patch_build_gn(path: Path) -> None:
    """Fix upstream Chromium M151+ jni_zero packaging in sdk/android/BUILD.gn.

    In M151+, WebRTC migrated Android JNI to jni_zero (`@NativeMethods`), which splits
    generated `*Jni.class` stubs into separate `:generated_*_jni_java` targets and generates
    `org.jni_zero.GEN_JNI` + `J.N` via `:libjingle_peerconnection_so__jni_registration`.
    Upstream `dist_jar("libwebrtc")` still sets `direct_deps_only = true` and omits the
    JNI registration jar, leaving standalone `libwebrtc.aar` builds missing `*Jni` and `J.N`.
    """
    text = path.read_text(encoding="utf-8")
    if "libwebrtc_jni_registration_java" in text:
        print(f"Already patched jni_zero AAR packaging: {path}")
        return
    if "third_party/jni_zero" not in text:
        print(f"Skipping jni_zero BUILD.gn patch (legacy pre-jni_zero branch): {path}")
        return

    # 1. Insert `libwebrtc_jni_registration_java` right before `dist_jar("libwebrtc")`.
    dist_marker = '  dist_jar("libwebrtc") {'
    if dist_marker not in text:
        raise RuntimeError(f'Could not find `{dist_marker}` in {path}')

    # Use `java_library` (not `rtc_android_library`/`android_library`) because Chromium's
    # `android_library` template automatically strips `*/*GEN_JNI.class` whenever `srcjar_deps`
    # matches `*jni*`. We need BOTH `org/jni_zero/GEN_JNI.class` and `J/N.class` in the AAR.
    reg_target = (
        '  java_library("libwebrtc_jni_registration_java") {\n'
        '    supports_android = true\n'
        '    requires_android = true\n'
        '    srcjar_deps = [ ":libjingle_peerconnection_so__jni_registration" ]\n'
        '    deps = [ "//third_party/jni_zero:gendeps_java" ]\n'
        '  }\n\n'
    )
    text = text.replace(dist_marker, reg_target + dist_marker, 1)

    # 2. Switch `dist_jar("libwebrtc")` to collect transitive jni_zero / `*Jni` jars,
    #    exclude AndroidX/Kotlin/META-INF so apps never hit duplicate classes, and include
    #    `:libwebrtc_jni_registration_java` (`org.jni_zero.GEN_JNI` + `J.N`).
    dist_start = text.index(dist_marker)
    dist_end = text.index("\n  }\n", dist_start) + len("\n  }\n")
    dist_block = text[dist_start:dist_end]

    if "direct_deps_only = true" not in dist_block:
        raise RuntimeError(f'Expected `direct_deps_only = true` inside dist_jar("libwebrtc") in {path}')
    dist_block = dist_block.replace(
        "    direct_deps_only = true",
        "    direct_deps_only = false\n"
        "    jar_excluded_patterns = [\n"
        '      "androidx/*",\n'
        '      "kotlin/*",\n'
        '      "kotlinx/*",\n'
        '      "org/intellij/*",\n'
        '      "org/jetbrains/*",\n'
        '      "META-INF/*",\n'
        "    ]",
        1,
    )
    if '":libwebrtc_jni_registration_java"' not in dist_block:
        deps_close = dist_block.rfind("    ]")
        if deps_close == -1:
            raise RuntimeError(f'Could not locate deps list end in dist_jar("libwebrtc") in {path}')
        dist_block = (
            dist_block[:deps_close]
            + '      ":libwebrtc_jni_registration_java",\n'
            + dist_block[deps_close:]
        )
    text = text[:dist_start] + dist_block + text[dist_end:]

    # 3. Ensure `:libaom_av1_encoder_jni` and `:libaom_av1_encoder_java` are registered in
    #    `libjingle_peerconnection_so` whenever `libaom_av1_encoder_java` is shipped in
    #    `libwebrtc`, so `LibaomAv1EncoderJni` has matching native symbols in `J.N`.
    so_marker = '  rtc_shared_library("libjingle_peerconnection_so") {'
    if so_marker in text and '":libaom_av1_encoder_java"' in dist_block and 'rtc_library("libaom_av1_encoder_jni")' in text:
        so_start = text.index(so_marker)
        so_end = text.index("\n  }\n", so_start) + len("\n  }\n")
        so_block = text[so_start:so_end]
        if '":libaom_av1_encoder_jni"' not in so_block and '":dav1d_av1_jni",' in so_block:
            so_block = so_block.replace(
                '      ":dav1d_av1_jni",\n',
                '      ":dav1d_av1_jni",\n      ":libaom_av1_encoder_jni",\n',
                1,
            )
        if '":libaom_av1_encoder_java"' not in so_block and 'java_targets = [ ":libjingle_peerconnection_metrics_default_java" ]' in so_block:
            so_block = so_block.replace(
                '    java_targets = [ ":libjingle_peerconnection_metrics_default_java" ]',
                '    java_targets = [\n'
                '      ":libjingle_peerconnection_metrics_default_java",\n'
                '      ":libaom_av1_encoder_java",\n'
                '    ]',
                1,
            )
        text = text[:so_start] + so_block + text[so_end:]

    path.write_text(text, encoding="utf-8")
    print(f"Patched jni_zero AAR packaging: {path}")


def main() -> None:
    if len(sys.argv) != 2:
        print("Usage: apply-android-bridge-hooks.py <chromium-webrtc-src-dir>", file=sys.stderr)
        sys.exit(1)

    src = Path(sys.argv[1])
    sender_java = src / "sdk/android/api/org/webrtc/RtpSender.java"
    sender_cc = src / "sdk/android/src/jni/pc/rtp_sender.cc"
    receiver_java = src / "sdk/android/api/org/webrtc/RtpReceiver.java"
    receiver_cc = src / "sdk/android/src/jni/pc/rtp_receiver.cc"
    build_gn = src / "sdk/android/BUILD.gn"

    for p in (sender_java, sender_cc, receiver_java, receiver_cc, build_gn):
        if not p.exists():
            raise FileNotFoundError(f"Expected upstream WebRTC file not found: {p}")

    (
        crypto_uses_span,
        transformer_uses_span,
        has_rtp_timestamp_info,
        has_set_frame_transformer,
    ) = detect_upstream_api(src)
    print(
        "Detected Chromium WebRTC APIs: "
        f"crypto_uses_span={crypto_uses_span}, "
        f"transformer_uses_span={transformer_uses_span}, "
        f"has_rtp_timestamp_info={has_rtp_timestamp_info}, "
        f"has_set_frame_transformer={has_set_frame_transformer}"
    )

    includes = build_includes_cpp(
        crypto_uses_span=crypto_uses_span,
        transformer_uses_span=transformer_uses_span,
    )
    common = build_common_bridge_cpp(
        crypto_uses_span=crypto_uses_span,
        transformer_uses_span=transformer_uses_span,
        has_rtp_timestamp_info=has_rtp_timestamp_info,
    )

    patch_java(
        sender_java,
        "setNativeFrameTransformerPointer",
        SENDER_JAVA_PUBLIC_JNI_ZERO,
        SENDER_JAVA_NATIVES_JNI_ZERO,
        SENDER_JAVA_LEGACY,
    )
    patch_cc(
        sender_cc,
        "JNI_RtpSender_SetNativeFrameTransformerPointer",
        includes,
        build_sender_bridge_cpp(common),
        build_sender_jni_methods(has_set_frame_transformer),
    )
    patch_java(
        receiver_java,
        "setNativeFrameTransformerPointer",
        RECEIVER_JAVA_PUBLIC_JNI_ZERO,
        RECEIVER_JAVA_NATIVES_JNI_ZERO,
        RECEIVER_JAVA_LEGACY,
    )
    patch_cc(
        receiver_cc,
        "JNI_RtpReceiver_SetNativeFrameTransformerPointer",
        includes,
        build_receiver_bridge_cpp(common),
        build_receiver_jni_methods(has_set_frame_transformer),
    )
    patch_build_gn(build_gn)
    print(
        "Successfully applied nitro-ui-webrtc Android FrameCryptor v2 + FrameTransformer v1 bridge hooks!"
    )


if __name__ == "__main__":
    main()
