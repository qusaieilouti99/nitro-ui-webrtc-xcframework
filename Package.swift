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
      url: "https://github.com/qusaieilouti99/nitro-ui-webrtc/releases/download/webrtc-M150-e2ee/WebRTC.xcframework.zip",
      checksum: "f70f1954a7bf69ed346e043abd9ab83afbe0cd162f2c68e243bdcfe4f37918ea"
    ),
  ]
)
