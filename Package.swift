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
      url: "https://github.com/qusaieilouti99/nitro-ui-webrtc-xcframework/releases/download/159.8154.2/WebRTC.xcframework.zip",
      checksum: "6afa0e947fc961a0348636f3acc49abfc29ca0af58b7e1fb55a92bdd378dfe57"
    ),
  ]
)
