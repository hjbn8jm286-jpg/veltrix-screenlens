import XCTest
@testable import ClassroomLens

final class LatestFrameWorkerTests:XCTestCase {
    func testVideoWindowBoundsAndBacksOffAfterASlowAck() {
        var window=VideoSendWindow()
        XCTAssertTrue(window.hasCapacity(at:0,overlap:true))
        window.record(at:0)
        XCTAssertFalse(window.hasCapacity(at:0.01,overlap:true))
        window.acknowledge(at:0.02)
        window.record(at:0.03)
        XCTAssertFalse(window.hasCapacity(at:0.04,overlap:false))
        XCTAssertFalse(window.hasCapacity(at:0.07,overlap:true))
        XCTAssertTrue(window.hasCapacity(at:0.05,overlap:true))
        window.record(at:0.05)
        XCTAssertFalse(window.hasCapacity(at:0.06,overlap:true))
        window.acknowledge(at:0.09)
        XCTAssertFalse(window.hasCapacity(at:0.09,overlap:true))
        window.acknowledge(at:0.11)
        XCTAssertTrue(window.empty)
    }

    func testAcknowledgementSendsOnlyNewestWaitingCaptureBetweenFrames() {
        let queue = DispatchQueue(label:"test.backpressure")
        let lock = NSLock()
        var available=false, displayed=[Int]()
        let worker=ReadyFrameWorker<Int,Bool>(queue:queue,permit:{ lock.withLock {available ? true : nil} }) { frame,_ in
            lock.withLock { available=false; displayed.append(frame) }
        }
        for frame in 1...30 { worker.submit(frame) }
        queue.sync {}
        XCTAssertTrue(displayed.isEmpty)
        lock.withLock {available=true}
        worker.transportReady()
        queue.sync {}
        XCTAssertEqual(displayed,[30])
        worker.transportReady()
        queue.sync {}
        XCTAssertEqual(displayed,[30])
    }

    func testDropsBacklogAndKeepsNewestFrame() {
        let started=DispatchSemaphore(value:0),release=DispatchSemaphore(value:0)
        let finished=expectation(description:"newest frame")
        let lock=NSLock();var processed=[Int]()
        let worker=LatestFrameWorker<Int>(queue:DispatchQueue(label:"test.frames")){value in
            if value==0{started.signal();_ = release.wait(timeout:.now()+3)}
            lock.lock();processed.append(value);lock.unlock()
            if value==1000{finished.fulfill()}
        }
        worker.submit(0);XCTAssertEqual(started.wait(timeout:.now()+2),.success)
        for value in 1...1000{worker.submit(value)}
        release.signal();wait(for:[finished],timeout:3)
        lock.lock();let actual=processed;lock.unlock()
        XCTAssertEqual(actual,[0,1000])
    }
    func testFragmentedPacketsKeepAllBytesAndRejectOverflow(){
        let buffer=FramePacketBuffer(expected:1_000_000)
        for _ in 0..<1000 {XCTAssertTrue(buffer.append(Data(repeating:0x5a,count:1000)))}
        XCTAssertEqual(buffer.data.count,1_000_000)
        XCTAssertTrue(buffer.data.allSatisfy{$0==0x5a})
        XCTAssertFalse(buffer.append(Data([1])))
    }
    func testBusyFirstCameraDoesNotBlockSecondCamera() {
        let started=DispatchSemaphore(value:0),release=DispatchSemaphore(value:0)
        let secondFinished=expectation(description:"second independent camera")
        let first=LatestFrameWorker<Int>(queue:DispatchQueue(label:"test.first")){_ in started.signal();_ = release.wait(timeout:.now()+3)}
        let second=LatestFrameWorker<Int>(queue:DispatchQueue(label:"test.second")){_ in secondFinished.fulfill()}
        first.submit(1);XCTAssertEqual(started.wait(timeout:.now()+2),.success)
        second.submit(1);wait(for:[secondFinished],timeout:1)
        release.signal()
    }
}
