// swift-tools-version: 5.10
import PackageDescription
let package = Package(
    name: "Crate",
    platforms: [.macOS(.v14)],
    targets: [.executableTarget(name: "Crate"), .testTarget(name: "CrateTests", dependencies: ["Crate"])]
)
