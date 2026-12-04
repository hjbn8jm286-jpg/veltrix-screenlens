import Foundation

enum DisplayGeometry {
    static func orientedSource(_ source: CGSize?, turns: Int) -> CGSize {
        guard let source, source.width > 0, source.height > 0 else { return CGSize(width: 16, height: 9) }
        return turns.isMultiple(of: 2) ? source : CGSize(width: source.height, height: source.width)
    }
    static func canvasRatio(source: CGSize, choice: String) -> CGFloat {
        if choice == "竖屏 9:16" { return 9.0/16 }
        if choice == "横屏 16:9" || source.width >= source.height { return 16.0/9 }
        return source.width / max(1, source.height)
    }
    static func canvasSize(ratio: CGFloat, width: CGFloat, availableHeight: CGFloat) -> CGSize {
        if ratio >= 1 { return CGSize(width: width, height: width / ratio) }
        let height = min(width / ratio, max(1, availableHeight))
        return CGSize(width: height * ratio, height: height)
    }
    static func size(image: CGSize, viewport: CGSize, mode: String) -> CGSize {
        guard image.width > 0, image.height > 0, viewport.width > 0, viewport.height > 0 else { return viewport }
        if mode == "拉伸铺满" { return viewport }
        let factor = mode == "填满裁切" ? max(viewport.width/image.width,viewport.height/image.height) : min(viewport.width/image.width,viewport.height/image.height)
        return CGSize(width:image.width*factor,height:image.height*factor)
    }
}
