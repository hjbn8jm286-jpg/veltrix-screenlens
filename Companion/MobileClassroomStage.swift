import SwiftUI
import UIKit
import PencilKit
import Vision
import CoreImage.CIFilterBuiltins

struct MobileFrameSettings {
    var crop:CGRect?
    var corners:[CGPoint]=[]
    var turns=0
    var mirrored=false
    var enlargement=2
    var sharpness=0.0
    var moire=0.0
    var ratio="原比例"
    var customWidth=16.0
    var customHeight=9.0
    var repair:CGRect?
    var reference:CGImage?
    var needsRendering: Bool { turns != 0 || crop != nil || !corners.isEmpty || mirrored || sharpness != 0 || moire != 0 || ratioValue != nil || repair != nil }
    var ratioValue:Double?{switch ratio{case "16:9":return 16/9;case "4:3":return 4/3;case "3:2":return 3/2;case "1:1":return 1;case "9:16":return 9/16;case "自定义":return max(0.1,customWidth)/max(0.1,customHeight);default:return nil}}
}
@MainActor final class MobileVideoPixels: ObservableObject { @Published var image: UIImage? }

private struct MobileVideoSurface<Content: View>: View {
    @ObservedObject var pixels: MobileVideoPixels
    @ViewBuilder var content: (UIImage?) -> Content
    var body: some View { content(pixels.image) }
}

@MainActor final class MobileStage:ObservableObject {
    let pixels = MobileVideoPixels()
    var image: UIImage? { pixels.image }
    @Published private(set) var previewSize: CGSize?
    @Published var settings=MobileFrameSettings(){didSet{revision += 1;refresh()}}
    @Published var status="等待实时画面"
    @Published var detecting=false
    let canvas=NormalizedClassroomCanvas()
    private var inkCache: (UInt64, CGRect, UIImage)?
    func wallInk() -> UIImage? {
        let drawing = canvas.drawing, bounds = canvas.bounds
        guard !drawing.bounds.isEmpty, bounds.width > 0, bounds.height > 0 else { inkCache = nil; return nil }
        if let cached = inkCache, cached.0 == canvas.inkRevision, cached.1 == bounds { return cached.2 }
        let image = drawing.image(from: bounds, scale: 1)
        inkCache = (canvas.inkRevision, bounds, image)
        return image
    }
    init(){canvas.delegate=canvas;canvas.tool=PKInkingTool(.pen,color:.systemYellow,width:4)}
    var original:UIImage?
    private var revision=0
    private var zoomed=false
    private var frozen=false
    private let upscaler=FrameUpscaler()
    func setPreviewZoomed(_ value:Bool,frozen:Bool){zoomed=value;self.frozen=frozen;revision += 1;refresh()}
    private static let context=CIContext(options:[.cacheIntermediates:false])
    private var sequence: UInt64 = 0
    private var displayed: UInt64 = 0
    private lazy var delivery = LatestFrameWorker<(CGImage, Int, UInt64)>(queue: .main) { [weak self] item in
        guard let self, revision == item.1, item.2 >= displayed else { return }
        present(item.0, number: item.2)
    }
    private lazy var worker = LatestFrameWorker<(CGImage, MobileFrameSettings, Int, UInt64)>(queue: DispatchQueue(label: "classroom.mobile.effects", qos: .userInteractive)) { [delivery] item in
        if let image = Self.render(item.0, settings: item.1) { delivery.submit((image, item.2, item.3)) }
    }
    private lazy var enhancement = LatestFrameWorker<(CGImage, Int, Bool, Int, UInt64)>(queue: DispatchQueue(label: "classroom.mobile.upscale", qos: .userInitiated)) { [weak self, upscaler] item in
        let image = upscaler.upscale(item.0, scale: item.1, frozen: item.2)
        DispatchQueue.main.async { [weak self] in
            guard let self, revision == item.3, displayed == item.4 else { return }
            pixels.image = UIImage(cgImage: image)
        }
    }
    private func present(_ image: CGImage, number: UInt64) {
        displayed = number
        pixels.image = UIImage(cgImage: image)
        if previewSize != pixels.image?.size { previewSize = pixels.image?.size }
        if zoomed && settings.enlargement > 1 {
            enhancement.submit((image, settings.enlargement, frozen, revision, number))
        }
    }
    func receive(_ image: UIImage?) {
        guard let image else { if original != nil { objectWillChange.send() }; revision += 1; original = nil; pixels.image = nil; previewSize = nil; return }
        let changed = original?.size != image.size
        original = image
        if changed {
            var next = settings; next.crop = nil; next.corners = []; next.repair = nil; next.reference = nil
            settings = next; canvas.drawing = PKDrawing()
        } else { refresh() }
    }
    func refresh() {
        guard let cg = original?.cgImage else { return }
        sequence &+= 1
        if settings.needsRendering { worker.submit((cg, settings, revision, sequence)) }
        else { present(cg, number: sequence) }
    }
    nonisolated static func render(_ image:CGImage,settings:MobileFrameSettings)->CGImage?{
        if !settings.needsRendering { return image }
        var result=CIImage(cgImage:image).oriented([CGImagePropertyOrientation.up,.right,.down,.left][settings.turns%4])
        result=result.transformed(by:CGAffineTransform(translationX:-result.extent.minX,y:-result.extent.minY))
        if settings.corners.count==4{let bounds=result.extent;let points=settings.corners.map{CGPoint(x:$0.x*bounds.width,y:(1-$0.y)*bounds.height)};let filter=CIFilter.perspectiveCorrection();filter.inputImage=result;filter.topLeft=points[0];filter.topRight=points[1];filter.bottomRight=points[2];filter.bottomLeft=points[3];result=filter.outputImage ?? result}
        if let crop=settings.crop{let bounds=result.extent;result=result.cropped(to:CGRect(x:bounds.minX+crop.minX*bounds.width,y:bounds.minY+(1-crop.maxY)*bounds.height,width:crop.width*bounds.width,height:crop.height*bounds.height).intersection(bounds))}
        if settings.moire>0{let bounds=result.extent;let smooth=CIFilter.noiseReduction();smooth.inputImage=result;smooth.noiseLevel=Float(settings.moire*0.04);smooth.sharpness=0;result=(smooth.outputImage ?? result).cropped(to:bounds)}
        if settings.sharpness>0{let sharpen=CIFilter.sharpenLuminance();sharpen.inputImage=result;sharpen.sharpness=Float(settings.sharpness);result=sharpen.outputImage ?? result}
        if settings.mirrored{let bounds=result.extent;result=result.transformed(by:CGAffineTransform(a:-1,b:0,c:0,d:1,tx:bounds.minX+bounds.maxX,ty:0))}
        if let area=settings.repair,let reference=settings.reference{let bounds=result.extent;let history=CIImage(cgImage:reference).transformed(by:CGAffineTransform(scaleX:bounds.width/CGFloat(reference.width),y:bounds.height/CGFloat(reference.height))).transformed(by:CGAffineTransform(translationX:bounds.minX,y:bounds.minY));let patch=CGRect(x:bounds.minX+area.minX*bounds.width,y:bounds.minY+(1-area.maxY)*bounds.height,width:area.width*bounds.width,height:area.height*bounds.height);result=history.cropped(to:patch).composited(over:result)}
        if let ratio=settings.ratioValue{let bounds=result.extent;let width=max(bounds.width,bounds.height*ratio),height=max(bounds.height,bounds.width/ratio);let scale=min(1,8192/max(width,height));result=result.transformed(by:CGAffineTransform(translationX:-bounds.minX,y:-bounds.minY)).transformed(by:CGAffineTransform(scaleX:scale,y:scale)).transformed(by:CGAffineTransform(translationX:(width-bounds.width)*scale/2,y:(height-bounds.height)*scale/2));let canvas=CGRect(x:0,y:0,width:width*scale,height:height*scale);result=result.composited(over:CIImage(color:.black).cropped(to:canvas))}
        return context.createCGImage(result,from:result.extent)
    }
    func autoFrame(){guard !detecting,let cg=original?.cgImage else{return};detecting=true;Task{defer{detecting=false};do{let points=try await Task.detached(priority:.utility){let request=VNDetectRectanglesRequest();request.minimumConfidence=0.7;request.maximumObservations=4;try VNImageRequestHandler(cgImage:cg).perform([request]);guard let rectangle=request.results?.max(by:{$0.boundingBox.width*$0.boundingBox.height<$1.boundingBox.width*$1.boundingBox.height}) else{return [CGPoint]()};return [rectangle.topLeft,rectangle.topRight,rectangle.bottomRight,rectangle.bottomLeft].map{CGPoint(x:$0.x,y:1-$0.y)}}.value;guard points.count==4 else{status="未找到可靠边界，请手动取景";return};var next=settings;next.turns=0;next.crop=nil;next.corners=points;settings=next;canvas.drawing=PKDrawing();status="已自动取景，请核对边界"}catch{status=error.localizedDescription}}}
    func crop(_ area:CGRect){var next=settings;let previous=next.crop ?? CGRect(x:0,y:0,width:1,height:1);let area=next.mirrored ? CGRect(x:1-area.maxX,y:area.minY,width:area.width,height:area.height):area;next.repair=nil;next.reference=nil;next.crop=CGRect(x:previous.minX+previous.width*area.minX,y:previous.minY+previous.height*area.minY,width:previous.width*area.width,height:previous.height*area.height);settings=next;canvas.drawing=PKDrawing()}
    func exported(includeInk:Bool=true,frozen:Bool)async->UIImage?{
        guard let source=original?.cgImage else{return nil}
        let settings=self.settings,drawing=canvas.drawing,bounds=canvas.bounds,upscaler=self.upscaler
        return await Task.detached(priority:.userInitiated){
            guard let rendered=Self.render(source,settings:settings) else{return nil}
            let result=settings.enlargement>1 ? upscaler.upscale(rendered,scale:settings.enlargement,frozen:frozen):rendered
            let base=UIImage(cgImage:result)
            guard settings.repair != nil || (includeInk && !drawing.bounds.isEmpty && bounds.width>0) else{return base}
            let format=UIGraphicsImageRendererFormat();format.scale=1
            return UIGraphicsImageRenderer(size:base.size,format:format).image{_ in base.draw(in:CGRect(origin:.zero,size:base.size));if includeInk,bounds.width>0{drawing.image(from:bounds,scale:base.size.width/bounds.width).draw(in:CGRect(origin:.zero,size:base.size))};if settings.repair != nil{("历史画面补全 · 非实时内容" as NSString).draw(at:CGPoint(x:12,y:12),withAttributes:[.font:UIFont.systemFont(ofSize:max(18,base.size.width*0.015)),.foregroundColor:UIColor.white,.backgroundColor:UIColor.black.withAlphaComponent(0.75)])}}
        }.value
    }
    func annotated(includeInk:Bool=true)->UIImage?{guard let image else{return nil};guard includeInk,!canvas.drawing.bounds.isEmpty,canvas.bounds.width>0 else{return image};let format=UIGraphicsImageRendererFormat();format.scale=1;return UIGraphicsImageRenderer(size:image.size,format:format).image{_ in image.draw(in:CGRect(origin:.zero,size:image.size));canvas.drawing.image(from:canvas.bounds,scale:1).draw(in:CGRect(origin:.zero,size:image.size))}}
    func reset(){settings=MobileFrameSettings();canvas.drawing=PKDrawing()}
}

struct MobileWallPreview: View {
    @ObservedObject var stage: MobileStage
    @State private var ink: UIImage?
    var body: some View {
        ZStack {
            Color.black
            if let size = stage.previewSize {
                WallPixels(owner: ObjectIdentifier(stage), image: { stage.image?.cgImage },
                           changes: stage.pixels.$image.map { $0?.cgImage }.eraseToAnyPublisher())
                    .overlay { if let ink { Image(uiImage: ink).resizable() } }
                    .aspectRatio(size, contentMode: .fit)
            } else { Image(systemName: "video").foregroundStyle(.secondary).accessibilityLabel("等待画面") }
        }
        .onChange(of: ObjectIdentifier(stage), initial: true) { _, _ in ink = stage.wallInk() }
        .onReceive(stage.canvas.inkChanges.throttle(for: .milliseconds(50), scheduler: RunLoop.main, latest: true)) { ink = stage.wallInk() }
    }
}

struct MobileReceiverCanvas:View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject private var shortcuts=MobileShortcuts.shared
    var active=true
    @ObservedObject var camera:PhoneCamera
    @ObservedObject var stage:MobileStage
    @ObservedObject var notes:MobileNotebook
    @ObservedObject var scenes:MobileScenes
    @State private var presetName=""
    @State private var perspective=false
    @State private var corners:[CGPoint]=[]
    @State private var ink=false
    @State private var zoom=1.0
    @State private var pinchStart:Double?
    @State private var selecting=false
    @State private var selectingRepair=false
    @State private var selection:CGRect?
    @State private var fit = "自动"
    @State private var controlsVisible = false
    @State private var tools=false
    @State private var imaging=false
    @AppStorage("classroom.ocrIncludesInk") private var includeInk=false
    var captions:LiveCaptions?
    var slot=1
    var fullscreenMode=false
    var fullscreen:()->Void
    var body:some View {
        let _ = interfaceLocale
        Group {
            if fullscreenMode {
                subtitledPreview.overlay(alignment:.bottom) {
                    if controlsVisible {
                        controls.padding(8).background(.regularMaterial,in:RoundedRectangle(cornerRadius:12)).padding(.horizontal,8).padding(.bottom,8)
                    }
                }.overlay(alignment:.bottomTrailing) {
                    if !controlsVisible { Button { controlsVisible=true } label:{ Image(systemName:"slider.horizontal.3").frame(width:44,height:44) }.background(.regularMaterial,in:Capsule()).padding(10).accessibilityLabel("显示工具") }
                }
            } else {
                VStack(spacing:8) { subtitledPreview.aspectRatio(16/9,contentMode:.fit); controls }
            }
    }.onChange(of:zoom){_,value in stage.setPreviewZoomed(value>1,frozen:camera.frozen)}
    .onChange(of:camera.frozen){_,value in stage.setPreviewZoomed(zoom>1,frozen:value)}
    .onChange(of:stage.settings.mirrored){_,_ in
        if stage.canvas.bounds.width>0{stage.canvas.drawing=stage.canvas.drawing.transformed(using:CGAffineTransform(a:-1,b:0,c:0,d:1,tx:stage.canvas.bounds.width,ty:0))}
        stage.settings.reference=nil;stage.settings.repair=nil
    }
    .task{while !Task.isCancelled{try? await Task.sleep(for:.seconds(4));guard !Task.isCancelled else{return};if !camera.frozen && !ink && !selecting && !perspective{await scenes.check(stage)}}}
    .sheet(isPresented:$tools){NavigationStack{Form{Section("取景与显示"){Button("手动取景（可多次）"){ink=false;zoom=1;fit="自适应";scenes.automatic=false;stage.settings.ratio="原比例";selecting=true;tools=false};Button("自动取景"){scenes.automatic=false;stage.autoFrame();tools=false};Button("四角标定"){beginFourCorners()};Button("旋转90°"){stage.settings.turns=(stage.settings.turns+1)%4;stage.settings.crop=nil;stage.settings.corners=[];stage.canvas.drawing=PKDrawing()};Toggle("镜像",isOn:$stage.settings.mirrored);Picker("显示",selection:$fit){Text("自动").tag("自动");Text("自适应").tag("自适应");Text("填满").tag("填满")};Picker("布局比例",selection:$stage.settings.ratio){ForEach(["原比例","16:9","4:3","3:2","1:1","9:16","自定义"],id:\.self){Text(LocalizedStringKey($0))}};if stage.settings.ratio=="自定义"{TextField("宽",value:$stage.settings.customWidth,format:.number).keyboardType(.decimalPad);TextField("高",value:$stage.settings.customHeight,format:.number).keyboardType(.decimalPad)}}
        Section("画质"){Picker("放大重建",selection:$stage.settings.enlargement){Text("关闭").tag(1);Text("2×").tag(2);Text("4×").tag(4)};Text("适应窗口使用原生像素；放大和导出按需重建。实际输出上限取决于设备内存，不生成不存在的真实细节。").font(.caption);Text("锐化");Slider(value:$stage.settings.sharpness,in:0...1.5);Text("去摩尔纹");Slider(value:$stage.settings.moire,in:0...1);Button("恢复原始"){stage.reset()}}
        Section("场景记忆"){
            TextField("场景名称",text:$presetName)
            Button("保存当前取景"){scenes.save(stage,name:presetName);presetName=""}
            Toggle("识别相同场景并自动恢复",isOn:$scenes.automatic)
            Text(L(scenes.status)).font(.caption)
            ForEach(scenes.scenes){scene in HStack{Button(scene.name){scenes.restore(scene,stage:stage)};Spacer();Button("删除",role:.destructive){scenes.remove(scene.id)}}}
        }
        Section("历史画面补全"){Button("记住当前清晰画面"){stage.settings.reference=stage.image?.cgImage;stage.status="已记住参考画面，补全区域将标示为历史内容"};Button("框选遮挡区域"){ink=false;zoom=1;selectingRepair=true;selecting=true;tools=false}.disabled(stage.settings.reference==nil);Button("清除补全"){stage.settings.repair=nil;stage.settings.reference=nil}}
    }.navigationTitle("画面工具").toolbar{Button("完成"){tools=false}}}}
    }
    private var subtitledPreview:some View {
        preview.overlay(alignment:.bottom) {
            if let captions {CaptionOverlay(captions:captions,slot:slot).padding(.bottom,fullscreenMode ? (controlsVisible ? 140 : 62) : 8)}
        }.overlay(alignment:.bottomLeading) {
            if fullscreenMode && !controlsVisible, let captions {
                CaptionControl(captions:captions,slot:slot,port:camera.captionPort)
                    .padding(10).background(.regularMaterial,in:Capsule()).padding(10)
            }
        }
    }
    private var preview: some View {
        GeometryReader{geometry in MobileVideoSurface(pixels:stage.pixels){ picture in ZStack{Color.black
        if let image=picture{let ratio=image.size.width/max(1,image.size.height);let fitWidth=min(geometry.size.width,geometry.size.height*ratio);let width=(fit=="填满" || (fit=="自动" && fullscreenMode)) ? max(geometry.size.width,geometry.size.height*ratio):fitWidth;let height=width/ratio
            ZStack{Image(uiImage:image).resizable();PencilOverlay(canvas:stage.canvas,enabled:ink).allowsHitTesting(ink)
                if perspective {cornerOverlay(width:width,height:height)}
                if selecting{Color.clear.contentShape(Rectangle()).overlay{if let selection{Rectangle().stroke(.yellow,lineWidth:2).frame(width:selection.width*width,height:selection.height*height).position(x:selection.midX*width,y:selection.midY*height)}}.gesture(DragGesture(minimumDistance:1).onChanged{value in let a=CGPoint(x:min(1,max(0,value.startLocation.x/width)),y:min(1,max(0,value.startLocation.y/height))),b=CGPoint(x:min(1,max(0,value.location.x/width)),y:min(1,max(0,value.location.y/height)));selection=CGRect(x:min(a.x,b.x),y:min(a.y,b.y),width:abs(a.x-b.x),height:abs(a.y-b.y))}.onEnded{_ in if let selection,selection.width>0.02,selection.height>0.02{if selectingRepair{stage.settings.repair=selection;selectingRepair=false}else{stage.crop(selection)}};selection=nil;selecting=false})}
            }.frame(width:width,height:height).scaleEffect(zoom).frame(width:geometry.size.width,height:geometry.size.height).clipped()
        }else{Text(L(camera.status)).foregroundStyle(.white).multilineTextAlignment(.center).padding()}
    }}.clipShape(RoundedRectangle(cornerRadius:fullscreenMode ? 0 : 12)).simultaneousGesture(MagnificationGesture().onChanged{value in guard !ink && !selecting else{return};if pinchStart==nil{pinchStart=zoom};zoom=min(5,max(1,(pinchStart ?? zoom)*Double(value)))}.onEnded{_ in pinchStart=nil})}
    }
    private var controls:some View {
        VStack(spacing:4) {
        ScrollView(.horizontal,showsIndicators:false){HStack{if let captions {CaptionControl(captions:captions,slot:slot,port:camera.captionPort)};Button(camera.frozen ? L("恢复实时"):L("冻结")){camera.frozen.toggle()}.keyboardShortcut(active ? shortcuts.shortcut("freeze"):nil);Toggle("批注",isOn:$ink).toggleStyle(.button).onChange(of:ink){_,value in if value{zoom=1;selecting=false;perspective=false;scenes.automatic=false;fit="自适应"}};Button("撤销"){stage.canvas.undoManager?.undo()};Button("清除批注"){stage.canvas.drawing=PKDrawing()};if !fullscreenMode {Button("全屏",action:fullscreen).keyboardShortcut(active ? shortcuts.shortcut("fullScreen"):nil)};Button("工具"){tools=true}.keyboardShortcut(active ? shortcuts.shortcut("tools"):nil);Menu("文字"){Toggle("包含批注",isOn:$includeInk);Button("提取并复制"){recognize()}.keyboardShortcut(active ? shortcuts.shortcut("ocr"):nil)};Menu(imaging ? L("处理中…"):L("图片")){Button("分享 / 隔空投送"){shareImage()};Button("保存到课堂笔记快照"){guard !imaging else{return};imaging=true;Task{defer{imaging=false};if let image=await stage.exported(frozen:camera.frozen){notes.addIllustration(image)}}}}.disabled(imaging)}.buttonStyle(.bordered)}
        HStack{Text("放大");Slider(value:Binding(get:{(zoom-1)*25},set:{zoom=1+$0/25}),in:0...100,step:0.1).disabled(ink);Text(String(format:"%.1f%% · %.2f×",(zoom-1)*25,zoom)).monospacedDigit();Button("重置"){zoom=1}}
        if stage.settings.repair != nil{Text("历史画面补全 · 非实时内容").font(.caption).foregroundStyle(.orange)}
        if !fullscreenMode || (stage.status != "等待实时画面" && !stage.status.isEmpty) { Text(L(stage.status)).font(.caption).foregroundStyle(.secondary) }
            if fullscreenMode { Button("隐藏工具"){controlsVisible=false} }
        }
    }
    private func beginFourCorners(){
        ink=false;zoom=1;fit="自适应";selecting=false;perspective=true;corners=[]
        stage.settings.crop=nil;stage.settings.corners=[];stage.settings.ratio="原比例"
        scenes.automatic=false;stage.status="依次点：左上、右上、右下、左下";tools=false
    }
    private func cornerOverlay(width:CGFloat,height:CGFloat)->some View {
        Color.clear.contentShape(Rectangle()).overlay{
            ForEach(Array(corners.enumerated()),id: \.offset){index,point in
                Text("\(index+1)").padding(5).background(.yellow).foregroundStyle(.black).clipShape(Circle()).position(x:point.x*width,y:point.y*height)
            }
        }.gesture(SpatialTapGesture().onEnded{value in
            corners.append(CGPoint(x:min(1,max(0,value.location.x/width)),y:min(1,max(0,value.location.y/height))))
            finishCorners()
        })
    }
    private func finishCorners(){
        guard corners.count==4 else{return}
        let crosses=(0..<4).map{index->CGFloat in
            let a=corners[index],b=corners[(index+1)%4],c=corners[(index+2)%4]
            return (b.x-a.x)*(c.y-b.y)-(b.y-a.y)*(c.x-b.x)
        }
        if crosses.allSatisfy({$0>0.002}) || crosses.allSatisfy({$0 < -0.002}) {
            stage.settings.corners=stage.settings.mirrored ? [corners[1],corners[0],corners[3],corners[2]].map{CGPoint(x:1-$0.x,y:$0.y)}:corners
            stage.settings.repair=nil;stage.settings.reference=nil;stage.canvas.drawing=PKDrawing()
            perspective=false;stage.status="四角标定已完成"
        }else{stage.status="四角形状无效，请按左上、右上、右下、左下重选"}
        corners=[]
    }
    private func shareImage(){
        guard !imaging else{return};imaging=true
        Task{defer{imaging=false};if let image=await stage.exported(frozen:camera.frozen){notes.share=MobileShare(items:[image])}}
    }
    private func recognize(){
        guard !imaging else{return};imaging=true
        Task{defer{imaging=false};guard let cg=await stage.exported(includeInk:includeInk,frozen:camera.frozen)?.cgImage else{return}
            do{let text=try await Task.detached(priority:.utility){try MobileNotebook.ocr(cg)}.value;UIPasteboard.general.string=text;notes.append(text);stage.status=text.isEmpty ? "未识别到文字":"文字已复制并加入笔记"}catch{stage.status=error.localizedDescription}
        }
    }

}
