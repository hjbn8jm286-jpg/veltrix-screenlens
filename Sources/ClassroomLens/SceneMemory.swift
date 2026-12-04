import SwiftUI
import Vision
import ImageIO
import AppKit

struct ScenePreset: Codable, Identifiable {
    var id: UUID
    var name: String
    var crop: CGRect?
    var corners: [CGPoint]
    var layout: String
    var width: Double
    var height: Double
    var sharpening: Bool
    var sharpness: Double
    var thumbnail: Data
}
final class SceneMemory: ObservableObject {
    @Published var scenes: [ScenePreset] = []
    @Published var automatic = false
    @Published var status = "场景预设保存在本机"
    private let queue = DispatchQueue(label: "classroom.scene.match")
    private var busy = false
    private var candidate: UUID?
    private var hits = 0
    private var applied: UUID?
    private let file: URL
    init(slot:Int=1) {
        let folder = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("ClassroomLens", isDirectory: true)
        file = folder.appendingPathComponent(slot==1 ? "Scenes.json" : "Scenes-\(slot).json")
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            if FileManager.default.fileExists(atPath: file.path) { scenes = try JSONDecoder().decode([ScenePreset].self, from: Data(contentsOf: file)) }
        } catch { status = "场景读取失败：\(error.localizedDescription)" }
    }
    private func persist() { do { try JSONEncoder().encode(scenes).write(to: file, options: .atomic) } catch { status = error.localizedDescription } }
    func save(_ camera: Camera, name: String) {
        guard let cg = camera.frame?.cgImage(forProposedRect: nil, context: nil, hints: nil) else { status = "暂无画面"; return }
        let size = NSSize(width: 480, height: 480 * Double(cg.height)/Double(cg.width))
        let image = NSImage(size: size); image.lockFocus(); NSImage(cgImage: cg, size: .zero).draw(in: NSRect(origin: .zero, size: size)); image.unlockFocus()
        guard let tiff = image.tiffRepresentation, let bitmap = NSBitmapImageRep(data: tiff), let data = bitmap.representation(using: .jpeg, properties: [.compressionFactor:0.8]) else { return }
        scenes.append(ScenePreset(id: UUID(), name: name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "场景 \(scenes.count+1)" : name, crop: camera.crop, corners: camera.corners, layout: camera.layout, width: camera.customWidth, height: camera.customHeight, sharpening: camera.sharpening, sharpness: camera.sharpness, thumbnail: data))
        persist(); status = "场景已保存"
    }
    func restore(_ scene: ScenePreset, camera: Camera) {
        camera.cancelDetection(); camera.clearRepair(); camera.strokes = []
        camera.crop = scene.crop; camera.corners = scene.corners; camera.layout = scene.layout
        camera.customWidth = scene.width; camera.customHeight = scene.height
        camera.sharpening = scene.sharpening; camera.sharpness = scene.sharpness
        status = "已恢复：\(scene.name)"; applied = scene.id
    }
    func remove(_ id: UUID) { scenes.removeAll { $0.id == id }; persist() }
    private static func fingerprint(_ image: CGImage) throws -> VNFeaturePrintObservation? {
        let request = VNGenerateImageFeaturePrintRequest()
        request.imageCropAndScaleOption = .scaleFit
        try VNImageRequestHandler(cgImage: image).perform([request])
        return request.results?.first as? VNFeaturePrintObservation
    }
    func check(_ camera: Camera) {
        guard automatic, !busy, !camera.frozen, !scenes.isEmpty, let cg = camera.frame?.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return }
        busy = true; let scenes = scenes
        queue.async {
            var scores: [(ScenePreset, Float)] = []
            do {
                if let current = try Self.fingerprint(cg) {
                    for scene in scenes {
                        guard let source = CGImageSourceCreateWithData(scene.thumbnail as CFData, nil), let reference = CGImageSourceCreateImageAtIndex(source, 0, nil), let feature = try Self.fingerprint(reference) else { continue }
                        var distance: Float = 0; try current.computeDistance(&distance, to: feature); scores.append((scene,distance))
                    }
                }
                scores.sort { $0.1 < $1.1 }
                DispatchQueue.main.async {
                    defer { self.busy = false }
                    guard self.automatic else { return }
                    guard let best = scores.first, best.1 < 0.18, scores.count < 2 || scores[1].1-best.1 > 0.05 else { self.candidate = nil; self.hits = 0; self.applied = nil; return }
                    if self.candidate == best.0.id { self.hits += 1 } else { self.candidate = best.0.id; self.hits = 1 }
                    if self.hits >= 3, self.applied != best.0.id, self.scenes.contains(where: { $0.id == best.0.id }) { self.restore(best.0, camera: camera) }
                }
            } catch { DispatchQueue.main.async { self.busy = false; self.status = "场景匹配失败：\(error.localizedDescription)" } }
        }
    }
}
struct SceneControls: View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var memory: SceneMemory
    let camera: Camera
    @State private var name = ""
    var body: some View {
        let _ = interfaceLocale
        
        VStack(alignment: .leading) {
            HStack {
                TextField("场景名称", text: $name).frame(width: 130)
                Button("保存场景") { memory.save(camera, name: name) }
                Menu("恢复场景") { ForEach(memory.scenes) { scene in Button(scene.name) { memory.restore(scene, camera: camera) } } }
                Menu("删除场景") { ForEach(memory.scenes) { scene in Button(scene.name) { memory.remove(scene.id) } } }
                Toggle("自动恢复相同场景", isOn: $memory.automatic)
            }
            Text(L(memory.status) + L(" · 自动恢复需连续三次严格匹配；首次使用请核验结果")).font(.caption).foregroundStyle(.secondary)
        }
    }
}
