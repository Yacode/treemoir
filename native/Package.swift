// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "Treemoir",
    defaultLocalization: "zh-CN",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "Treemoir", targets: ["Treemoir"])
    ],
    targets: [
        .executableTarget(
            name: "Treemoir",
            path: "Sources/Treemoir"
        )
    ]
)
