import SwiftUI
import Vision
import UIKit
import PencilKit

struct MobileScene:Codable,Identifiable,Sendable {
    var id=UUID()
    var name:String
    var crop:CGRect?
    var corners:[CGPoint]
    var turns:Int
    var mirrored:Bool
    var enlargement:Int?=nil
    var sharpness:Double
    var moire:Double
    var ratio:String
    var width:Double
    var height:Double
    var thumbnail:Data
}
actor MobileSceneMatcher {
    private var cache:[UUID:VNFeaturePrintObservation]=[:]
    private func feature(_ image:CGImage)throws->VNFeaturePrintObservation?{let request=VNGenerateImageFeaturePrintRequest();request.imageCropAndScaleOption = .scaleFit;try VNImageRequestHandler(cgImage:image).perform([request]);return request.results?.first as? VNFeaturePrintObservation}
    func match(_ image:CGImage,scenes:[MobileScene])throws->UUID? {
        guard let current=try feature(image) else{return nil};var scores=[(UUID,Float)]()
        for scene in scenes {try Task.checkCancellation();let reference:VNFeaturePrintObservation
            if let value=cache[scene.id]{reference=value}else{guard let image=UIImage(data:scene.thumbnail)?.cgImage,let value=try feature(image) else{continue};cache[scene.id]=value;reference=value}
            var distance:Float=0;try current.computeDistance(&distance,to:reference);scores.append((scene.id,distance))
        }
        scores.sort{$0.1<$1.1};guard let first=scores.first,first.1<0.15,scores.count<2 || scores[1].1-first.1>0.03 else{return nil};return first.0
    }
}
@MainActor final class MobileScenes:ObservableObject {
    @Published var scenes:[MobileScene]=[]
    @Published var automatic=false
    @Published var status="场景保存在本机"
    private let file:URL
    private let matcher=MobileSceneMatcher()
    private var busy=false
    private var candidate:UUID?
    private var matches=0
    private var applied:UUID?
    init(channel:String){file=FileManager.default.urls(for:.documentDirectory,in:.userDomainMask)[0].appendingPathComponent("场景-"+channel+".json");if let data=try? Data(contentsOf:file),let values=try? JSONDecoder().decode([MobileScene].self,from:data){scenes=values}}
    private func persist(){do{try JSONEncoder().encode(scenes).write(to:file,options:.atomic)}catch{status=error.localizedDescription}}
    func save(_ stage:MobileStage,name:String){guard scenes.count<100,let cg=stage.original?.cgImage else{status="暂无画面或已达100个预设上限";return};let scale=320/CGFloat(max(cg.width,cg.height));let size=CGSize(width:CGFloat(cg.width)*scale,height:CGFloat(cg.height)*scale);let format=UIGraphicsImageRendererFormat();format.scale=1;let image=UIGraphicsImageRenderer(size:size,format:format).image{_ in UIImage(cgImage:cg).draw(in:CGRect(origin:.zero,size:size))};guard let thumbnail=image.jpegData(compressionQuality:0.8) else{return};let settings=stage.settings;scenes.append(MobileScene(name:name.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty ? "场景\(scenes.count+1)":name,crop:settings.crop,corners:settings.corners,turns:settings.turns,mirrored:settings.mirrored,enlargement:settings.enlargement,sharpness:settings.sharpness,moire:settings.moire,ratio:settings.ratio,width:settings.customWidth,height:settings.customHeight,thumbnail:thumbnail));persist();status="场景已保存"}
    func restore(_ scene:MobileScene,stage:MobileStage){stage.settings=MobileFrameSettings(crop:scene.crop,corners:scene.corners,turns:scene.turns,mirrored:scene.mirrored,enlargement:scene.enlargement ?? 2,sharpness:scene.sharpness,moire:scene.moire,ratio:scene.ratio,customWidth:scene.width,customHeight:scene.height);stage.canvas.drawing=PKDrawing();applied=scene.id;status="已恢复："+scene.name}
    func remove(_ id:UUID){scenes.removeAll{$0.id==id};persist()}
    func check(_ stage:MobileStage)async{guard automatic,!busy,!scenes.isEmpty,let cg=stage.original?.cgImage else{return};busy=true;defer{busy=false};do{let id=try await matcher.match(cg,scenes:scenes);guard automatic else{return};guard let id else{candidate=nil;matches=0;applied=nil;return};if candidate==id{matches += 1}else{candidate=id;matches=1};if matches>=3,applied != id,let scene=scenes.first(where:{$0.id==id}){restore(scene,stage:stage)}}catch{status=error.localizedDescription}}
}
