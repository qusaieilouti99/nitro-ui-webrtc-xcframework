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
      url: "https://github.com/qusaieilouti99/nitro-ui-webrtc-xcframework/releases/download/160.8195.1/WebRTC.xcframework.zip",
      checksum: "9c645616f9236febbcff9f527ad97ebd7cf692a10c697b0277250d41ba767d65"
    ),
  ]
)
