#!/usr/bin/env python3
"""
Applies minimal, additive, ABI-stable C plugin bridge hooks to upstream Chromium WebRTC's
iOS ObjC SDK (`sdk/objc/api/peerconnection/RTCRtpSender.{h,mm}` and `RTCRtpReceiver.{h,mm}`).

Hooks added:
  1. `setNativeFrameEncryptorPointer:` on `RTCRtpSender` &
     `setNativeFrameDecryptorPointer:` on `RTCRtpReceiver`
     Accepts ONLY ABI-stable pure-C `NitroFrameCryptorBridge*` pointers (magic `0x4E574331` /
     'NWC1', v1 + v2 with retain/release ref-counting and AAD/CSRC forwarding). No unsafe raw
     C++ pointer fallback.
  2. `setNativeFrameTransformerPointer:` on BOTH `RTCRtpSender` and `RTCRtpReceiver`
     Accepts ONLY ABI-stable pure-C `NitroEncodedFrameTransformerBridge*` pointers (magic
     `0x4E575431` / 'NWT1', v1) and wraps them in a thread-safe `webrtc::FrameTransformerInterface`
     adapter supporting both single-callback (audio) and per-SSRC sink callbacks (video/simulcast),
     keyframe/codec/CSRC metadata extraction, and MODIFIED/PASSTHROUGH/DROP actions.

Automatically adapts to upstream Chromium API migrations (`std::span` vs `webrtc::ArrayView`,
`GetRtpTimestampInfo()` vs `GetTimestamp()`, `SetFrameTransformer()` vs legacy setters) without
requiring RTTI (`-fno-rtti` safe).
"""

from pathlib import Path
import sys


SENDER_HEADER_DECL = """
/** Attaches an ABI-stable pure-C NitroFrameCryptorBridge* (magic 'NWC1', v1/v2; 0 to detach). */
- (void)setNativeFrameEncryptorPointer:(NSNumber *)pointer;

/** Attaches an ABI-stable pure-C NitroEncodedFrameTransformerBridge* (magic 'NWT1', v1; 0 to detach). */
- (void)setNativeFrameTransformerPointer:(NSNumber *)pointer;
"""

RECEIVER_HEADER_DECL = """
/** Attaches an ABI-stable pure-C NitroFrameCryptorBridge* (magic 'NWC1', v1/v2; 0 to detach). */
- (void)setNativeFrameDecryptorPointer:(NSNumber *)pointer;

/** Attaches an ABI-stable pure-C NitroEncodedFrameTransformerBridge* (magic 'NWT1', v1; 0 to detach). */
- (void)setNativeFrameTransformerPointer:(NSNumber *)pointer;
"""


def build_common_preamble(
    *,
    crypto_uses_span: bool,
    transformer_uses_span: bool,
    has_rtp_timestamp_info: bool,
) -> str:
    includes = [
        "// --- nitro-ui-webrtc ABI-stable FrameCryptor (v1+v2) & FrameTransformer (v1) bridges ---",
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
        includes.append("#include <span>")
    if (not crypto_uses_span) or (not transformer_uses_span):
        includes.append('#include "api/array_view.h"')
    includes.extend(
        [
            '#include "api/crypto/frame_decryptor_interface.h"',
            '#include "api/crypto/frame_encryptor_interface.h"',
            '#include "api/frame_transformer_interface.h"',
            '#include "api/make_ref_counted.h"',
            '#include "api/media_types.h"',
            '#include "api/scoped_refptr.h"',
            '#include "api/video/video_codec_type.h"',
            '#include "api/video/video_frame_metadata.h"',
        ]
    )

    crypto_const_view = (
        "std::span<const uint8_t>" if crypto_uses_span else "webrtc::ArrayView<const uint8_t>"
    )
    crypto_mut_view = (
        "std::span<uint8_t>" if crypto_uses_span else "webrtc::ArrayView<uint8_t>"
    )
    transform_const_view = (
        "std::span<const uint8_t>"
        if transformer_uses_span
        else "webrtc::ArrayView<const uint8_t>"
    )
    timestamp_expr = (
        "std::visit([](const auto& ts) -> uint32_t { return ts.value; }, "
        "frame->GetRtpTimestampInfo())"
        if has_rtp_timestamp_info
        else "frame->GetTimestamp()"
    )

    return (
        "\n".join(includes)
        + f"""

namespace {{
constexpr uint32_t kNitroFrameCryptorBridgeMagic = 0x4E574331u;            // 'NWC1'
constexpr uint32_t kNitroEncodedFrameTransformerBridgeMagic = 0x4E575431u; // 'NWT1'

constexpr int kNitroEncodedTransformModified = 0;
constexpr int kNitroEncodedTransformPassthrough = 1;

using NitroCryptoConstByteView = {crypto_const_view};
using NitroCryptoMutableByteView = {crypto_mut_view};
using NitroTransformConstByteView = {transform_const_view};

inline int mapNitroMediaType(webrtc::MediaType media_type) {{
  switch (media_type) {{
    case webrtc::MediaType::AUDIO:
      return 0;
    case webrtc::MediaType::VIDEO:
      return 1;
    case webrtc::MediaType::DATA:
      return 2;
    default:
      return -1;
  }}
}}

inline int32_t mapNitroVideoCodec(webrtc::VideoCodecType codec) {{
  switch (codec) {{
    case webrtc::kVideoCodecVP8:
      return 1;  // NITRO_VIDEO_CODEC_VP8
    case webrtc::kVideoCodecVP9:
      return 2;  // NITRO_VIDEO_CODEC_VP9
    case webrtc::kVideoCodecAV1:
      return 3;  // NITRO_VIDEO_CODEC_AV1
    case webrtc::kVideoCodecH264:
      return 4;  // NITRO_VIDEO_CODEC_H264
    case webrtc::kVideoCodecH265:
      return 5;  // NITRO_VIDEO_CODEC_H265
    case webrtc::kVideoCodecGeneric:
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

class NitroBridgeFrameTransformer : public webrtc::FrameTransformerInterface {{
 public:
  NitroBridgeFrameTransformer(const NitroEncodedFrameTransformerBridgeC* bridge,
                              webrtc::MediaType media_type)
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
      std::unique_ptr<webrtc::TransformableFrameInterface> frame) override {{
    if (!frame || !bridge_ || !bridge_->transform) {{
      return;
    }}

    const uint32_t ssrc = frame->GetSsrc();
    webrtc::scoped_refptr<webrtc::TransformedFrameCallback> callback;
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
    const bool is_video = (media_type_ == webrtc::MediaType::VIDEO);
    const bool is_audio = (media_type_ == webrtc::MediaType::AUDIO);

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

    // Keep VideoFrameMetadata alive across the bridge_->transform() invocation so
    // meta.csrcs points to valid memory for the duration of the callback.
    std::optional<webrtc::VideoFrameMetadata> video_meta;
    if (is_video) {{
      auto* video_frame =
          static_cast<webrtc::TransformableVideoFrameInterface*>(frame.get());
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
          static_cast<webrtc::TransformableAudioFrameInterface*>(frame.get());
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
        return;  // Plugin reported invalid written length; drop safely.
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
      webrtc::scoped_refptr<webrtc::TransformedFrameCallback> callback)
      override {{
    std::lock_guard<std::mutex> lock(callback_mutex_);
    default_callback_ = std::move(callback);
  }}

  void RegisterTransformedFrameSinkCallback(
      webrtc::scoped_refptr<webrtc::TransformedFrameCallback> callback,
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
  const webrtc::MediaType media_type_;
  std::mutex callback_mutex_;
  webrtc::scoped_refptr<webrtc::TransformedFrameCallback> default_callback_;
  std::unordered_map<uint32_t,
                     webrtc::scoped_refptr<webrtc::TransformedFrameCallback>>
      sink_callbacks_;
}};
"""
    )


def build_sender_bridge_cpp(common_preamble: str) -> str:
    return common_preamble + r"""
class NitroBridgeFrameEncryptor : public webrtc::FrameEncryptorInterface {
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

  int Encrypt(webrtc::MediaType media_type,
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

  size_t GetMaxCiphertextByteSize(webrtc::MediaType media_type,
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


def build_receiver_bridge_cpp(common_preamble: str) -> str:
    return common_preamble + r"""
class NitroBridgeFrameDecryptor : public webrtc::FrameDecryptorInterface {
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

  Result Decrypt(webrtc::MediaType media_type,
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

  size_t GetMaxPlaintextByteSize(webrtc::MediaType media_type,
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


def build_sender_methods_mm(has_set_frame_transformer: bool) -> str:
    setter = (
        "SetFrameTransformer"
        if has_set_frame_transformer
        else "SetEncoderToPacketizerFrameTransformer"
    )
    return f"""
- (void)setNativeFrameEncryptorPointer:(NSNumber *)pointer {{
  if (!_nativeRtpSender) {{
    return;
  }}
  int64_t addr = pointer.longLongValue;
  if (addr == 0) {{
    _nativeRtpSender->SetFrameEncryptor(nullptr);
    return;
  }}
  uint32_t magic = 0;
  std::memcpy(&magic, reinterpret_cast<const void *>(addr), sizeof(magic));
  if (magic != kNitroFrameCryptorBridgeMagic) {{
    RTCLogError(@"RTCRtpSender: rejected invalid NitroFrameCryptorBridge magic 0x%08x", magic);
    return;
  }}
  const auto *bridge = reinterpret_cast<const NitroFrameCryptorBridgeC *>(addr);
  if (bridge->version < 1) {{
    RTCLogError(@"RTCRtpSender: rejected unsupported NitroFrameCryptorBridge version %u", bridge->version);
    return;
  }}
  if (bridge->version >= 2) {{
    if (!bridge->encrypt_v2 && !bridge->encrypt) {{
      return;
    }}
  }} else if (!bridge->encrypt) {{
    return;
  }}
  _nativeRtpSender->SetFrameEncryptor(
      webrtc::make_ref_counted<NitroBridgeFrameEncryptor>(bridge));
}}

- (void)setNativeFrameTransformerPointer:(NSNumber *)pointer {{
  if (!_nativeRtpSender) {{
    return;
  }}
  int64_t addr = pointer.longLongValue;
  if (addr == 0) {{
    _nativeRtpSender->{setter}(nullptr);
    return;
  }}
  uint32_t header[3] = {{0, 0, 0}};
  std::memcpy(header, reinterpret_cast<const void *>(addr), sizeof(header));
  if (header[0] != kNitroEncodedFrameTransformerBridgeMagic ||
      header[1] < sizeof(NitroEncodedFrameTransformerBridgeC) ||
      header[2] < 1u) {{
    RTCLogError(
        @"RTCRtpSender: rejected invalid NitroEncodedFrameTransformerBridge (magic=0x%08x size=%u version=%u)",
        header[0], header[1], header[2]);
    return;
  }}
  const auto *bridge =
      reinterpret_cast<const NitroEncodedFrameTransformerBridgeC *>(addr);
  if (!bridge->transform) {{
    return;
  }}
  _nativeRtpSender->{setter}(
      webrtc::make_ref_counted<NitroBridgeFrameTransformer>(
          bridge, _nativeRtpSender->media_type()));
}}
"""


def build_receiver_methods_mm(has_set_frame_transformer: bool) -> str:
    setter = (
        "SetFrameTransformer"
        if has_set_frame_transformer
        else "SetDepacketizerToDecoderFrameTransformer"
    )
    return f"""
- (void)setNativeFrameDecryptorPointer:(NSNumber *)pointer {{
  if (!_nativeRtpReceiver) {{
    return;
  }}
  int64_t addr = pointer.longLongValue;
  if (addr == 0) {{
    _nativeRtpReceiver->SetFrameDecryptor(nullptr);
    return;
  }}
  uint32_t magic = 0;
  std::memcpy(&magic, reinterpret_cast<const void *>(addr), sizeof(magic));
  if (magic != kNitroFrameCryptorBridgeMagic) {{
    RTCLogError(@"RTCRtpReceiver: rejected invalid NitroFrameCryptorBridge magic 0x%08x", magic);
    return;
  }}
  const auto *bridge = reinterpret_cast<const NitroFrameCryptorBridgeC *>(addr);
  if (bridge->version < 1) {{
    RTCLogError(@"RTCRtpReceiver: rejected unsupported NitroFrameCryptorBridge version %u", bridge->version);
    return;
  }}
  if (bridge->version >= 2) {{
    if (!bridge->decrypt_v2 && !bridge->decrypt) {{
      return;
    }}
  }} else if (!bridge->decrypt) {{
    return;
  }}
  _nativeRtpReceiver->SetFrameDecryptor(
      webrtc::make_ref_counted<NitroBridgeFrameDecryptor>(bridge));
}}

- (void)setNativeFrameTransformerPointer:(NSNumber *)pointer {{
  if (!_nativeRtpReceiver) {{
    return;
  }}
  int64_t addr = pointer.longLongValue;
  if (addr == 0) {{
    _nativeRtpReceiver->{setter}(nullptr);
    return;
  }}
  uint32_t header[3] = {{0, 0, 0}};
  std::memcpy(header, reinterpret_cast<const void *>(addr), sizeof(header));
  if (header[0] != kNitroEncodedFrameTransformerBridgeMagic ||
      header[1] < sizeof(NitroEncodedFrameTransformerBridgeC) ||
      header[2] < 1u) {{
    RTCLogError(
        @"RTCRtpReceiver: rejected invalid NitroEncodedFrameTransformerBridge (magic=0x%08x size=%u version=%u)",
        header[0], header[1], header[2]);
    return;
  }}
  const auto *bridge =
      reinterpret_cast<const NitroEncodedFrameTransformerBridgeC *>(addr);
  if (!bridge->transform) {{
    return;
  }}
  _nativeRtpReceiver->{setter}(
      webrtc::make_ref_counted<NitroBridgeFrameTransformer>(
          bridge, _nativeRtpReceiver->media_type()));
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


def patch_header(path: Path, marker: str, declaration: str) -> None:
    text = path.read_text(encoding="utf-8")
    if marker in text:
        print(f"Already patched: {path}")
        return
    idx = text.rfind("@end")
    if idx == -1:
        raise RuntimeError(f"Could not find @end in {path}")
    patched = text[:idx] + declaration + "\n" + text[idx:]
    path.write_text(patched, encoding="utf-8")
    print(f"Patched header: {path}")


def patch_mm(path: Path, marker: str, preamble: str, method_impl: str) -> None:
    text = path.read_text(encoding="utf-8")
    if marker in text:
        print(f"Already patched: {path}")
        return
    impl_idx = text.find("@implementation")
    if impl_idx == -1:
        raise RuntimeError(f"Could not find @implementation in {path}")
    text = text[:impl_idx] + preamble + "\n" + text[impl_idx:]
    end_idx = text.rfind("@end")
    if end_idx == -1:
        raise RuntimeError(f"Could not find @end in {path}")
    text = text[:end_idx] + method_impl + "\n" + text[end_idx:]
    path.write_text(text, encoding="utf-8")
    print(f"Patched implementation: {path}")


def main() -> None:
    if len(sys.argv) != 2:
        print("Usage: apply-ios-bridge-hooks.py <chromium-webrtc-src-dir>", file=sys.stderr)
        sys.exit(1)

    src = Path(sys.argv[1])
    pc_dir = src / "sdk/objc/api/peerconnection"
    sender_h = pc_dir / "RTCRtpSender.h"
    sender_mm = pc_dir / "RTCRtpSender.mm"
    receiver_h = pc_dir / "RTCRtpReceiver.h"
    receiver_mm = pc_dir / "RTCRtpReceiver.mm"

    for p in (sender_h, sender_mm, receiver_h, receiver_mm):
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

    common = build_common_preamble(
        crypto_uses_span=crypto_uses_span,
        transformer_uses_span=transformer_uses_span,
        has_rtp_timestamp_info=has_rtp_timestamp_info,
    )

    patch_header(sender_h, "setNativeFrameTransformerPointer:", SENDER_HEADER_DECL)
    patch_mm(
        sender_mm,
        "setNativeFrameTransformerPointer:",
        build_sender_bridge_cpp(common),
        build_sender_methods_mm(has_set_frame_transformer),
    )
    patch_header(receiver_h, "setNativeFrameTransformerPointer:", RECEIVER_HEADER_DECL)
    patch_mm(
        receiver_mm,
        "setNativeFrameTransformerPointer:",
        build_receiver_bridge_cpp(common),
        build_receiver_methods_mm(has_set_frame_transformer),
    )
    print(
        "Successfully applied nitro-ui-webrtc iOS FrameCryptor v2 + FrameTransformer v1 bridge hooks!"
    )


if __name__ == "__main__":
    main()
