import Foundation
import CoreImage
import Metal
#if canImport(MetalFX)
import MetalFX
#endif

/// Native spatial reconstruction, not a generative model. Unsupported GPUs use Lanczos.
final class FrameUpscaler {
    private let device=MTLCreateSystemDefaultDevice()
    private lazy var context:CIContext = device.map{CIContext(mtlDevice:$0)} ?? CIContext()
    private lazy var commandQueue=device?.makeCommandQueue()
    #if canImport(MetalFX)
    private var scaler:(any MTLFXSpatialScaler)?
    private var inputTexture:MTLTexture?
    private var outputTexture:MTLTexture?
    private var key=""
    #endif
    private let lock=NSLock()
    private(set) var method="Lanczos"
    private(set) var milliseconds=0.0
    static func dimensions(width:Int,height:Int,scale:Int,frozen:Bool)->(Int,Int) {
        #if os(iOS)
        let largeMemory=ProcessInfo.processInfo.physicalMemory>=8_000_000_000
        let maximum=frozen && largeMemory ? 7680.0:3840.0
        #else
        let maximum=frozen ? 7680.0:3840.0
        #endif
        let factor=min(Double(scale),maximum/Double(max(width,height)),sqrt((frozen ? 33_200_000.0:8_300_000.0)/Double(width*height)))
        guard factor>1.001 else{return(width,height)}
        return(max(width,Int(Double(width)*factor)),max(height,Int(Double(height)*factor)))
    }
    func upscale(_ image:CGImage,scale:Int,frozen:Bool)->CGImage {
        guard scale>1 else{return image};let (width,height)=Self.dimensions(width:image.width,height:image.height,scale:scale,frozen:frozen);guard width>image.width else{return image}
        lock.lock();defer{lock.unlock()};let start=ProcessInfo.processInfo.systemUptime;defer{milliseconds=(ProcessInfo.processInfo.systemUptime-start)*1000}
        let source=CIImage(cgImage:image),space=CGColorSpace(name:CGColorSpace.sRGB)!
        #if canImport(MetalFX)
        if let device,MTLFXSpatialScalerDescriptor.supportsDevice(device),let queue=commandQueue {
            let dimensions="\(image.width)x\(image.height)>\(width)x\(height)"
            if dimensions != key {
                let descriptor=MTLFXSpatialScalerDescriptor();descriptor.inputWidth=image.width;descriptor.inputHeight=image.height;descriptor.outputWidth=width;descriptor.outputHeight=height;descriptor.colorTextureFormat = .bgra8Unorm;descriptor.outputTextureFormat = .bgra8Unorm;descriptor.colorProcessingMode = .perceptual
                scaler=descriptor.makeSpatialScaler(device:device)
                if let scaler {
                    let input=MTLTextureDescriptor.texture2DDescriptor(pixelFormat:.bgra8Unorm,width:image.width,height:image.height,mipmapped:false);input.usage=scaler.colorTextureUsage.union([.shaderRead,.shaderWrite,.renderTarget]);input.storageMode = .private
                    let output=MTLTextureDescriptor.texture2DDescriptor(pixelFormat:.bgra8Unorm,width:width,height:height,mipmapped:false);output.usage=scaler.outputTextureUsage.union([.shaderRead,.shaderWrite,.renderTarget]);output.storageMode = .private
                    inputTexture=device.makeTexture(descriptor:input);outputTexture=device.makeTexture(descriptor:output);key=dimensions
                }
            }
            if let scaler,let inputTexture,let outputTexture,let command=queue.makeCommandBuffer(){
                context.render(source,to:inputTexture,commandBuffer:command,bounds:source.extent,colorSpace:space)
                scaler.colorTexture=inputTexture;scaler.outputTexture=outputTexture;scaler.inputContentWidth=image.width;scaler.inputContentHeight=image.height;scaler.encode(commandBuffer:command);command.commit();command.waitUntilCompleted()
                if command.status == .completed,let result=CIImage(mtlTexture:outputTexture,options:[.colorSpace:space]),let cg=context.createCGImage(result,from:CGRect(x:0,y:0,width:width,height:height),format:.BGRA8,colorSpace:space,deferred:false){method="MetalFX空间重建";return cg}
            }
        }
        #endif
        let filter=CIFilter(name:"CILanczosScaleTransform")!;filter.setValue(source,forKey:kCIInputImageKey);filter.setValue(Double(width)/Double(image.width),forKey:kCIInputScaleKey);filter.setValue((Double(width)/Double(image.width))/(Double(height)/Double(image.height)),forKey:kCIInputAspectRatioKey)
        method="Lanczos高质量插值";return filter.outputImage.flatMap{context.createCGImage($0,from:CGRect(x:0,y:0,width:width,height:height),format:.BGRA8,colorSpace:space,deferred:false)} ?? image
    }
}
