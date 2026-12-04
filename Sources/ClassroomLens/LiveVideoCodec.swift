import CoreMedia
import Foundation
import VideoToolbox

/// One access unit per reliable message. SPS/PPS travel with the frame so orientation
/// or camera changes can replace the decoder without a second control channel.
final class LiveVideoEncoder {
    private var session: VTCompressionSession?
    private var dimensions = (0, 0)
    private var configuredFPS = 0

    deinit { if let session { VTCompressionSessionInvalidate(session) } }

    func reset() {
        if let session { VTCompressionSessionInvalidate(session) }
        session = nil
    }

    // Called serially by one transport, only when its previous frame has been acknowledged.
    func encode(_ pixels: CVPixelBuffer, time: CMTime, framesPerSecond: Int = 30) -> Data? {
        let size = (CVPixelBufferGetWidth(pixels), CVPixelBufferGetHeight(pixels))
        if session == nil || dimensions != size || configuredFPS != framesPerSecond {
            reset()
            var created: VTCompressionSession?
            let rate = min(64_000_000, max(4_000_000, size.0 * size.1 * (framesPerSecond > 30 ? 8 : 6)))
            // Some devices only expose the regular real-time encoder at their highest resolution.
            for lowLatency in [true,false] {
                let specification: [CFString:Any]? = lowLatency ? [kVTVideoEncoderSpecification_EnableLowLatencyRateControl:true] : nil
                guard VTCompressionSessionCreate(allocator:nil,width:Int32(size.0),height:Int32(size.1),
                    codecType:kCMVideoCodecType_H264,encoderSpecification:specification as CFDictionary?,imageBufferAttributes:nil,
                    compressedDataAllocator:nil,outputCallback:nil,refcon:nil,compressionSessionOut:&created) == noErr,
                    let candidate=created else {continue}
                let properties:[CFString:Any]=[
                    kVTCompressionPropertyKey_RealTime:true,
                    kVTCompressionPropertyKey_AllowFrameReordering:false,
                    kVTCompressionPropertyKey_ProfileLevel:kVTProfileLevel_H264_High_AutoLevel,
                    kVTCompressionPropertyKey_ExpectedFrameRate:framesPerSecond,
                    kVTCompressionPropertyKey_AverageBitRate:rate
                ]
                _ = VTSessionSetProperty(candidate,key:kVTCompressionPropertyKey_MaxFrameDelayCount,value:0 as CFNumber)
                _ = VTSessionSetProperty(candidate,key:kVTCompressionPropertyKey_MaxKeyFrameInterval,value:max(1,framesPerSecond / 2) as CFNumber)
                if VTSessionSetProperties(candidate,propertyDictionary:properties as CFDictionary)==noErr,
                   VTCompressionSessionPrepareToEncodeFrames(candidate)==noErr {
                    session=candidate; dimensions=size; configuredFPS=framesPerSecond; break
                }
                VTCompressionSessionInvalidate(candidate)
            }
        }
        guard let session else { return nil }
        var packet: Data?
        let status = VTCompressionSessionEncodeFrame(session, imageBuffer: pixels, presentationTimeStamp: time,
            duration: .invalid, frameProperties: nil, infoFlagsOut: nil) { status, _, sample in
            guard status == noErr, let sample, let format = sample.formatDescription,
                  let block = sample.dataBuffer, block.dataLength > 0, block.dataLength < 11_900_000 else { return }
            var data = Data()
            data.reserveCapacity(block.dataLength + 128)
            data.append(contentsOf:"SLV1".utf8)
            for index in 0..<2 {
                var bytes: UnsafePointer<UInt8>?
                var length = 0
                var header: Int32 = 0
                guard CMVideoFormatDescriptionGetH264ParameterSetAtIndex(format, parameterSetIndex: index,
                    parameterSetPointerOut: &bytes, parameterSetSizeOut: &length,
                    parameterSetCountOut: nil, nalUnitHeaderLengthOut: &header) == noErr,
                    header == 4, let bytes, (1...65535).contains(length) else { return }
                data.append(UInt8(length >> 8)); data.append(UInt8(length & 255))
                data.append(bytes, count: length)
            }
            let offset = data.count
            data.count += block.dataLength
            let copied = data.withUnsafeMutableBytes { (bytes: UnsafeMutableRawBufferPointer) in
                CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: block.dataLength,
                    destination: bytes.baseAddress!.advanced(by: offset))
            }
            if copied == noErr { packet = data }
        }
        guard status == noErr, VTCompressionSessionCompleteFrames(session, untilPresentationTimeStamp: time) == noErr else { return nil }
        return packet
    }
}

final class LiveVideoDecoder {
    private var session: VTDecompressionSession?
    private var format: CMVideoFormatDescription?
    private var parameterSets = Data()
    deinit { if let session { VTDecompressionSessionInvalidate(session) } }

    static func handler(label: String, deliver: @escaping (CGImage, CMTime) -> Void) -> (Data) -> Bool {
        let decoder = LiveVideoDecoder()
        let lock = NSLock()
        let presentation = LatestFrameWorker<(CVPixelBuffer, CMTime)>(queue: DispatchQueue(label: label, qos: .userInteractive)) { sample in
            var image: CGImage?
            if VTCreateCGImageFromCVPixelBuffer(sample.0, options: nil, imageOut: &image) == noErr, let image {
                deliver(image, sample.1)
            }
        }
        return { packet in
            let arrival = CMClockGetTime(CMClockGetHostTimeClock())
            guard let pixels = lock.withLock({ decoder.decode(packet) }) else { return false }
            presentation.submit((pixels, arrival))
            return true
        }
    }

    // The caller serializes frames and acknowledges only after decoding. Inter-predicted
    // frames therefore keep their references while presentation can freely drop old images.
    func decode(_ packet: Data) -> CVPixelBuffer? {
        guard packet.count > 12, packet.count <= 12_000_000, packet.starts(with: "SLV1".utf8) else { return nil }
        return packet.withUnsafeBytes { (raw: UnsafeRawBufferPointer) -> CVPixelBuffer? in
            let bytes = raw.bindMemory(to: UInt8.self)
            var offset = 4
            var pointers: [UnsafePointer<UInt8>] = []
            var lengths: [Int] = []
            for type: UInt8 in [7, 8] {
                guard offset + 2 <= bytes.count else { return nil }
                let length = Int(bytes[offset]) * 256 + Int(bytes[offset + 1])
                offset += 2
                guard length > 0, offset + length < bytes.count, bytes[offset] & 31 == type else { return nil }
                pointers.append(bytes.baseAddress!.advanced(by: offset))
                lengths.append(length)
                offset += length
            }
            let parameters = Data(bytes[4..<offset])
            if session == nil || parameters != parameterSets {
                var description: CMVideoFormatDescription?
                guard CMVideoFormatDescriptionCreateFromH264ParameterSets(allocator: nil, parameterSetCount: 2,
                    parameterSetPointers: pointers, parameterSetSizes: lengths, nalUnitHeaderLength: 4,
                    formatDescriptionOut: &description) == noErr, let description else { return nil }
                let size = CMVideoFormatDescriptionGetDimensions(description)
                guard size.width > 0, size.height > 0, max(size.width,size.height) <= 4096,
                      Int(size.width) * Int(size.height) <= 4096 * 2160 else { return nil }
                if let session { VTDecompressionSessionInvalidate(session) }
                session = nil
                let attributes: [CFString: Any] = [kCVPixelBufferPixelFormatTypeKey: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange]
                guard VTDecompressionSessionCreate(allocator: nil, formatDescription: description,
                    decoderSpecification: nil, imageBufferAttributes: attributes as CFDictionary,
                    outputCallback: nil, decompressionSessionOut: &session) == noErr else { return nil }
                if let session { _ = VTSessionSetProperty(session,key:kVTDecompressionPropertyKey_RealTime,value:kCFBooleanTrue) }
                format = description
                parameterSets = parameters
            }
            guard let session, let format else { return nil }
            let length = raw.count - offset
            var block: CMBlockBuffer?
            guard CMBlockBufferCreateWithMemoryBlock(allocator: nil, memoryBlock: nil, blockLength: length,
                blockAllocator: nil, customBlockSource: nil, offsetToData: 0, dataLength: length,
                flags: 0, blockBufferOut: &block) == noErr, let block,
                CMBlockBufferReplaceDataBytes(with: raw.baseAddress!.advanced(by: offset), blockBuffer: block,
                    offsetIntoDestination: 0, dataLength: length) == noErr else { return nil }
            var sample: CMSampleBuffer?
            var sampleSize = length
            guard CMSampleBufferCreateReady(allocator: nil, dataBuffer: block, formatDescription: format,
                sampleCount: 1, sampleTimingEntryCount: 0, sampleTimingArray: nil, sampleSizeEntryCount: 1,
                sampleSizeArray: &sampleSize, sampleBufferOut: &sample) == noErr, let sample else { return nil }
            var image: CVPixelBuffer?
            let status = VTDecompressionSessionDecodeFrame(session, sampleBuffer: sample, flags: [],
                infoFlagsOut: nil) { status, _, pixels, _, _ in if status == noErr { image = pixels } }
            return status == noErr ? image : nil
        }
    }
}
