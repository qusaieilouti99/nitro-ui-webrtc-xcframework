// swift-tools-version: 5.9
import PackageDescription

let package = Package(
  name: "WebRTC",
  platforms: [.iOS(.v16), .macOS(.v13)],
  products: [
    .library(name: "WebRTC", targets: ["WebRTC"]),
  ],
  targets: [
    .binaryTarget(
      name: "WebRTC",
      url: "https://github.com/qusaieilouti99/nitro-ui-webrtc-xcframework/releases/download/159.8154.0/WebRTC.xcframework.zip",
      checksum: "9a2bf944e7ed9464851264d104c29caf7bb69cc0de5fa0a334245f42e5fc145d"
    ),
  ]
)
