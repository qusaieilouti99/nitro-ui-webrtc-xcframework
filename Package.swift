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
      url: "https://github.com/qusaieilouti99/nitro-ui-webrtc-xcframework/releases/download/150.7871.2/WebRTC.xcframework.zip",
      checksum: "376aa83fe7c52dbdc2fe388be2158953af42413b1c531b31b725c9d28e48a9dc"
    ),
  ]
)
