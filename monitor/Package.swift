// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "DSMonitor", platforms: [.macOS(.v14)],
    targets: [
        .target(name: "UpgradeKit"),
        .target(name: "APIHealth", dependencies: ["UpgradeKit"]),
        .executableTarget(name: "DSMonitor", dependencies: ["UpgradeKit"]),
        .executableTarget(name: "DSUpdater", dependencies: ["UpgradeKit", "APIHealth"]),
        .testTarget(name: "DSMonitorTests", dependencies: ["DSMonitor", "UpgradeKit", "APIHealth"])
    ]
)
