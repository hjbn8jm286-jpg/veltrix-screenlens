import SwiftUI
import PencilKit
import UIKit
import Combine

final class NormalizedClassroomCanvas:PKCanvasView, PKCanvasViewDelegate {
    let inkChanges = PassthroughSubject<Void, Never>()
    private(set) var inkRevision: UInt64 = 0
    func canvasViewDrawingDidChange(_ canvasView: PKCanvasView) {
        inkRevision &+= 1
        inkChanges.send()
    }
    private var previousSize=CGSize.zero
    override func layoutSubviews(){
        super.layoutSubviews()
        let size=bounds.size
        guard size.width>0,size.height>0 else{return}
        defer{previousSize=size}
        guard previousSize.width>0,previousSize.height>0,size != previousSize,!drawing.bounds.isEmpty else{return}
        drawing=drawing.transformed(using:CGAffineTransform(scaleX:size.width/previousSize.width,y:size.height/previousSize.height))
    }
}
struct PencilOverlay: UIViewRepresentable {
    let canvas: PKCanvasView
    var enabled: Bool
    func makeCoordinator()->Coordinator{Coordinator()}
    final class Coordinator {let picker=PKToolPicker();var enabled=false}
    func makeUIView(context: Context) -> PKCanvasView {
        canvas.backgroundColor = .clear; canvas.isOpaque = false
        canvas.drawingPolicy = .anyInput
        context.coordinator.picker.addObserver(canvas)
        return canvas
    }
    func updateUIView(_ uiView: PKCanvasView, context: Context) {uiView.isUserInteractionEnabled=enabled;guard enabled != context.coordinator.enabled else{return};context.coordinator.enabled=enabled;if enabled{uiView.becomeFirstResponder()};context.coordinator.picker.setVisible(enabled,forFirstResponder:uiView)}
}
struct NativeShare: UIViewControllerRepresentable {
    let image: UIImage
    func makeUIViewController(context: Context) -> UIActivityViewController { UIActivityViewController(activityItems: [image], applicationActivities: nil) }
    func updateUIViewController(_ uiViewController: UIActivityViewController, context: Context) {}
}
