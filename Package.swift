// swift-tools-version: 5.9
import Foundation
import PackageDescription

let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
let sibling = root.appendingPathComponent("../MedCore/Package.swift")
let medCore = FileManager.default.fileExists(atPath: sibling.path) ? "../MedCore" : ".deps/MedCore"

let package = Package(name: "ClassroomLens", platforms: [.macOS(.v14)], dependencies: [.package(path: medCore), .package(url:"https://github.com/livekit/client-sdk-swift.git", exact:"2.19.0")], targets: [.target(name:"ScreenLensPortable",path:"Shared",exclude:["NearbyLink.swift"],sources:["OfficeDocumentCodec.swift"]), .executableTarget(name: "ClassroomLens", dependencies: [.product(name:"MedCoreCore",package:"MedCore"), .product(name:"LiveKit",package:"client-sdk-swift")]), .testTarget(name:"ClassroomLensTests",dependencies:["ScreenLensPortable","ClassroomLens",.product(name:"MedCoreCore",package:"MedCore")])])
