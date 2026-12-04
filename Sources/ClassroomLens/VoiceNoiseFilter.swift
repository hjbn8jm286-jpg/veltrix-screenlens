import AVFoundation

/// Conservative speech high-pass plus smoothed noise gate; never labels a voice as a teacher.
final class VoiceNoiseFilter {
    private var previousInput=0.0,previousOutput=0.0,gain=1.0
    func process(_ sample:CMSampleBuffer)->CMSampleBuffer {
        guard let description=CMSampleBufferGetFormatDescription(sample),let format=CMAudioFormatDescriptionGetStreamBasicDescription(description)?.pointee,format.mFormatID==kAudioFormatLinearPCM,format.mBitsPerChannel==16,format.mChannelsPerFrame==1,(format.mFormatFlags & kAudioFormatFlagIsFloat)==0,let block=CMSampleBufferGetDataBuffer(sample) else{return sample}
        let length=CMBlockBufferGetDataLength(block);guard length>0,length<=2_000_000 else{return sample}
        var bytes=Data(count:length);let copied=bytes.withUnsafeMutableBytes{CMBlockBufferCopyDataBytes(block,atOffset:0,dataLength:length,destination:$0.baseAddress!)};guard copied==noErr else{return sample}
        let coefficient=exp(-2*Double.pi*80/format.mSampleRate)
        bytes.withUnsafeMutableBytes{raw in let pcm=raw.bindMemory(to:Int16.self);let rms=sqrt(pcm.reduce(0.0){$0+pow(Double($1)/32768,2)}/Double(pcm.count));let target=rms<0.004 ? 0.15:1.0
            for index in pcm.indices {let input=Double(pcm[index])/32768;let highpass=coefficient*(previousOutput+input-previousInput);previousInput=input;previousOutput=highpass;gain += (target-gain)*(target>gain ? 0.01:0.002);pcm[index]=Int16(max(-32768,min(32767,highpass*gain*32768)))}
        }
        var outputBlock:CMBlockBuffer?;guard CMBlockBufferCreateWithMemoryBlock(allocator:kCFAllocatorDefault,memoryBlock:nil,blockLength:length,blockAllocator:kCFAllocatorDefault,customBlockSource:nil,offsetToData:0,dataLength:length,flags:0,blockBufferOut:&outputBlock)==noErr,let outputBlock else{return sample}
        guard bytes.withUnsafeBytes({CMBlockBufferReplaceDataBytes(with:$0.baseAddress!,blockBuffer:outputBlock,offsetIntoDestination:0,dataLength:length)})==noErr else{return sample}
        var timing=CMSampleTimingInfo();guard CMSampleBufferGetSampleTimingInfo(sample,at:0,timingInfoOut:&timing)==noErr else{return sample}
        var sampleSize=2;var output:CMSampleBuffer?;let status=CMSampleBufferCreateReady(allocator:kCFAllocatorDefault,dataBuffer:outputBlock,formatDescription:description,sampleCount:CMSampleBufferGetNumSamples(sample),sampleTimingEntryCount:1,sampleTimingArray:&timing,sampleSizeEntryCount:1,sampleSizeArray:&sampleSize,sampleBufferOut:&output)
        return status==noErr ? (output ?? sample):sample
    }
}
