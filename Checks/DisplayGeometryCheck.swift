import Foundation
@main struct GeometryCheck {
    static func main() {
        let view = CGSize(width:1200,height:800)
        for image in [CGSize(width:1920,height:1080),CGSize(width:1080,height:1920)] {
            let fit = DisplayGeometry.size(image:image,viewport:view,mode:"自适应")
            let fill = DisplayGeometry.size(image:image,viewport:view,mode:"填满裁切")
            let stretch = DisplayGeometry.size(image:image,viewport:view,mode:"拉伸铺满")
            precondition(fit.width <= view.width+0.001 && fit.height <= view.height+0.001)
            precondition(fill.width >= view.width-0.001 && fill.height >= view.height-0.001)
            precondition(abs(fit.width/fit.height-image.width/image.height)<0.001)
            precondition(abs(fill.width/fill.height-image.width/image.height)<0.001)
            precondition(stretch.width == view.width && stretch.height == view.height)
        }
        print("PASS: landscape/portrait fit, aspect-fill coverage, and stretch geometry")
    }
}
