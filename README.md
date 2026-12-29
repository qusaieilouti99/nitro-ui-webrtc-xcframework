# nitro-ui-webrtc-xcframework

Dedicated dual-platform Chromium WebRTC engine build & binary distribution repository for [`nitro-ui-webrtc`](https://github.com/qusaieilouti99/nitro-ui-webrtc).

Builds **upstream Chromium WebRTC** for both **iOS (`WebRTC.xcframework` + dSYMs)** and **Android (`libwebrtc.aar` for `arm64-v8a`, `armeabi-v7a`, `x86_64` with bundled R8/ProGuard keep rules)** from the exact same Chromium `branch-heads/<branch>` commit, applying only **minimal, additive pure-C ABI plugin bridges** so downstream native plugins never couple to Chromium's internal C++ ABI.

## Additive C-ABI Plugin Bridges

Upstream Chromium WebRTC's media, ICE, DTLS/SRTP, congestion control, and codec pipelines are untouched. Our build scripts apply small, additive SDK wrapper patches (`patches/apply-ios-bridge-hooks.py`, `patches/apply-android-bridge-hooks.py`, `patches/apply-audio-bridge-hooks.py`, and `patches/apply-android-simulcast-hooks.py`) exposing:

1. **`NitroFrameCryptorBridge` (v1 + v2, magic `0x4E574331` / `'NWC1'`)**
   - iOS: `-[RTCRtpSender setNativeFrameEncryptorPointer:]` and `-[RTCRtpReceiver setNativeFrameDecryptorPointer:]`
   - Android: `RtpSender.setNitroFrameEncryptorBridge(long)` (`setNativeFrameEncryptorPointer(long)`) and `RtpReceiver.setNitroFrameDecryptorBridge(long)` (`setNativeFrameDecryptorPointer(long)`)
   - Wraps `webrtc::FrameEncryptorInterface` / `webrtc::FrameDecryptorInterface` with v2 `retain`/`release` ref-counting and AAD/CSRC forwarding. Rejects non-bridge pointers (no raw C++ pointer fallback).
2. **`NitroEncodedFrameTransformerBridge` (v1, magic `0x4E575431` / `'NWT1'`)**
   - iOS: `-[RTCRtpSender setNativeFrameTransformerPointer:]` and `-[RTCRtpReceiver setNativeFrameTransformerPointer:]`
   - Android: `RtpSender.setNativeFrameTransformerPointer(long)` (`setNitroFrameTransformerBridge(long)`) and `RtpReceiver.setNativeFrameTransformerPointer(long)` (`setNitroFrameTransformerBridge(long)`)
   - Wraps `webrtc::FrameTransformerInterface` (supporting audio single-callback and video/simulcast per-SSRC sink callbacks, keyframe/codec/CSRC metadata, and `MODIFIED` / `PASSTHROUGH` / `DROP` actions).
3. **`NitroAudioBridge` (v1, magic `0x4E574131` / `'NWA1'`)**
   - iOS: `-[RTCPeerConnectionFactory setNitroAudioBridgePointer:]`
   - Android: `PeerConnectionFactory.setNitroAudioBridgePointer(long)`
   - Installs lightweight `webrtc::CustomProcessing` adapters on `webrtc::BuiltinAudioProcessingBuilder` (`SetCapturePostProcessing` after AEC + `SetRenderPreProcessing` on playout) with a lock-free null fast-path and `try_retain`/`retain`/`release` ref-counting.
4. **`SimulcastVideoEncoder` (Android)**
   - `new SimulcastVideoEncoder(hardwareFactory, softwareFactoryOrNull, codecInfo)`
   - Makes Chromium's own `webrtc::SimulcastEncoderAdapter` available to Java encoder factories, so a hardware encoder can send H264 or VP8 in several sizes. Upstream's Java SDK has no way to create it, and an H264 sender with three encodings sends only the first.
   - The encoders that `hardwareFactory` creates must scale each frame to the size given to `initEncode`, run on a thread of their own, and report a resolution alignment of 1.

## iOS Symbol Isolation

`scripts/build-ios.sh` intentionally omits `rtc_enable_symbol_export=true` (keeping Chromium's default `rtc_enable_objc_symbol_export=true`) so internal BoringSSL, Abseil, and libyuv C++ symbols remain hidden inside `WebRTC.framework` and cannot collide with host app dependencies (Firebase, gRPC, OpenSSL/BoringSSL, React Native).

## Usage

### iOS (SwiftPM)

```swift
dependencies: [
  .package(
    url: "https://github.com/qusaieilouti99/nitro-ui-webrtc-xcframework.git",
    exact: "150.7871.3" // or latest 159.8154.x release tag
  ),
]
```

### Android

Download `libwebrtc.aar` (and verify `libwebrtc.aar.sha256`) from [GitHub Releases](https://github.com/qusaieilouti99/nitro-ui-webrtc-xcframework/releases), or consume `io.github.qusaieilouti99:nitro-webrtc-android:<version>` when Maven Central publishing is enabled.

## Automation

- [`.github/workflows/build-and-release.yml`](.github/workflows/build-and-release.yml): Builds iOS (`macos-15`) and Android (`ubuntu-latest`) in parallel from the same Chromium `branch-heads/*`, verifies SHA-256 checksums, updates `Package.swift` on a `release/<version>` branch, tags `<milestone>.<branch>.<patch>` there, publishes GitHub Release assets (only when every platform asked for was built), and optionally publishes to Maven Central when `MAVEN_CENTRAL_TOKEN` is configured.
- [`.github/workflows/sync-chromium-stable.yml`](.github/workflows/sync-chromium-stable.yml): Runs biweekly against ChromiumDash to detect new Chromium Stable milestones and dispatch `build-and-release.yml` automatically.

## Local Builds

```bash
# iOS (macOS host with Xcode)
./scripts/build-ios.sh branch-heads/8154 ./out/ios

# Android (Linux x86_64 host)
./scripts/build-android.sh branch-heads/8154 ./out/android
```
