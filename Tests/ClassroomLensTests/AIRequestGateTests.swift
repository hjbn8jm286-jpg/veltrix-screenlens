import XCTest
import Security
@testable import ClassroomLens

private actor AICallCounter {
    private(set) var count=0
    func hit()->Int{count+=1;return count}
}
final class AIRequestGateTests:XCTestCase {
    func testRapidIdenticalRequestsShareOneCallAndThenUseCache()async throws {
        let gate=AIRequestGate(cooldown:0),counter=AICallCounter()
        let replies=try await withThrowingTaskGroup(of:AIReply.self){group in
            for _ in 0..<20 {group.addTask{try await gate.response(identity:"question-A",scope:"user-A"){_ = await counter.hit();try await Task.sleep(for:.milliseconds(70));return "讲解A"}}}
            var replies:[AIReply]=[];for try await reply in group{replies.append(reply)};return replies
        }
        XCTAssertEqual(replies.count,20);XCTAssertTrue(replies.allSatisfy{$0.text=="讲解A"})
        let again=try await gate.response(identity:"question-A",scope:"user-A"){_ = await counter.hit();return "不应请求"}
        let count=await counter.count;XCTAssertEqual(count,1);if case .cache=again.origin{}else{XCTFail("Expected a cache hit")}
    }
    func testUserAndContentIsolation()async throws {
        let gate=AIRequestGate(cooldown:0),counter=AICallCounter()
        let alice=try await gate.response(identity:"same-question",scope:"alice"){_ = await counter.hit();return "alice结果"}
        let bob=try await gate.response(identity:"same-question",scope:"bob"){_ = await counter.hit();return "bob结果"}
        let edited=try await gate.response(identity:"edited-question",scope:"alice"){_ = await counter.hit();return "修订后结果"}
        XCTAssertEqual(alice.text,"alice结果");XCTAssertEqual(bob.text,"bob结果");XCTAssertEqual(edited.text,"修订后结果");let count=await counter.count;XCTAssertEqual(count,3)
    }
    func testExpiredCacheInvokesAgain()async throws {
        let gate=AIRequestGate(ttl:0.03,cooldown:0),counter=AICallCounter()
        _ = try await gate.response(identity:"q",scope:"u"){_ = await counter.hit();return "first"}
        try await Task.sleep(for:.milliseconds(60))
        let reply=try await gate.response(identity:"q",scope:"u"){_ = await counter.hit();return "new"}
        XCTAssertEqual(reply.text,"new");let count=await counter.count;XCTAssertEqual(count,2)
    }
    func testCooldownBlocksDifferentRequestWithoutCallingAPI()async throws {
        let gate=AIRequestGate(cooldown:30),counter=AICallCounter()
        _ = try await gate.response(identity:"first",scope:"u"){_ = await counter.hit();return "done"}
        do{_ = try await gate.response(identity:"second",scope:"u"){_ = await counter.hit();return "bad"};XCTFail("Cooldown must reject")}catch{XCTAssertTrue(error.localizedDescription.contains("没有发送新请求"))}
        let count=await counter.count;XCTAssertEqual(count,1)
    }
    func testRateLimitBackoffAndFailuresAreNotCached()async throws {
        let gate=AIRequestGate(cooldown:0),counter=AICallCounter()
        do{_ = try await gate.response(identity:"q",scope:"u"){_ = await counter.hit();throw AIServiceFailure(status:429,retryAfter:60)};XCTFail("Expected429")}catch{}
        do{_ = try await gate.response(identity:"q",scope:"u"){_ = await counter.hit();return "bad"};XCTFail("Expected backoff")}catch{XCTAssertTrue(error.localizedDescription.contains("没有发送新请求"))}
        let count=await counter.count;XCTAssertEqual(count,1)
        let gate2=AIRequestGate(cooldown:0)
        do{_ = try await gate2.response(identity:"q",scope:"u"){throw AIServiceFailure(status:500)};XCTFail("Expected500")}catch{}
        let retry=try await gate2.response(identity:"q",scope:"u"){return "successful retry"};XCTAssertEqual(retry.text,"successful retry")
    }
    func testCacheBoundEvictsOldestEntry()async throws {
        let gate=AIRequestGate(cooldown:0,maxEntries:2),counter=AICallCounter()
        for key in ["a","b","c"]{_ = try await gate.response(identity:key,scope:"u"){_ = await counter.hit();return key}}
        _ = try await gate.response(identity:"a",scope:"u"){_ = await counter.hit();return "reloaded-a"}
        let count=await counter.count;XCTAssertEqual(count,4)
    }
    func testSettingsAndPromptChangesInvalidateIdentity(){
        let endpoint=URL(string:"https://api.deepseek.com/chat/completions")!
        let one=AIRequestGate.scope(endpoint:endpoint,key:"test-key-one"),two=AIRequestGate.scope(endpoint:endpoint,key:"test-key-two")
        XCTAssertNotEqual(one,two)
        let first=AIRequestGate.identity(scope:one,endpoint:endpoint,model:"m1",system:"s",prompt:"question v1")
        XCTAssertNotEqual(first,AIRequestGate.identity(scope:one,endpoint:endpoint,model:"m1",system:"s",prompt:"question v2"))
        XCTAssertNotEqual(first,AIRequestGate.identity(scope:one,endpoint:endpoint,model:"m2",system:"s",prompt:"question v1"))
    }

    @MainActor func testPaulAndFlashKeepSeparateKeysOnOneServerAndRestoreSelection() throws {
        let suite="ClassroomLens.AITests."+UUID().uuidString
        let defaults=try XCTUnwrap(UserDefaults(suiteName:suite))
        defer {defaults.removePersistentDomain(forName:suite)}
        let url=try XCTUnwrap(URL(string:"https://"+UUID().uuidString.lowercased()+".example.invalid/chat/completions"))
        defaults.set(url.absoluteString,forKey:"classroom.ai.endpoint")
        defaults.set("deepseek-flash",forKey:"classroom.ai.model")
        let models=AIModelProfiles(defaults:defaults)
        XCTAssertEqual(models.selected,.original)
        XCTAssertEqual(models.original.endpoint,url.absoluteString)
        XCTAssertEqual(models.paul.model,"deepseek-v4-pro")
        var paul=models.paul
        paul.endpoint=url.absoluteString
        for config in [models.original,paul] {
            addTeardownBlock {
                let item:[String:Any]=[kSecClass as String:kSecClassGenericPassword,
                    kSecAttrService as String:"local.classroomlens.transcript",kSecAttrAccount as String:config.keyAccount(for:url)]
                SecItemDelete(item as CFDictionary)
            }
        }
        // A credential created by the previous app stays usable after upgrade.
        try AIKeyStore.save("fixture-flash",account:"api-key@"+url.host!)
        XCTAssertEqual(try models.active.connection().key,"fixture-flash")
        XCTAssertThrowsError(try paul.connection())
        try models.save(paul,key:"fixture-paul")
        models.select(.paul)
        let restarted=AIModelProfiles(defaults:defaults)
        XCTAssertEqual(restarted.active,paul)
        for (slot,key) in [(AIModelSlot.paul,"fixture-paul"),(.original,"fixture-flash")] {
            restarted.select(slot)
            let config=try restarted.active.connection()
            let request=try TranscriptRepairAPI.request("question",system:"explain",endpoint:config.url,model:config.profile.model,key:config.key,maxTokens:2048,disableThinking:true)
            let payload=try XCTUnwrap(JSONSerialization.jsonObject(with:XCTUnwrap(request.httpBody)) as? [String:Any])
            XCTAssertEqual(payload["model"] as? String,slot == .paul ? "deepseek-v4-pro" : "deepseek-flash")
            XCTAssertEqual(request.value(forHTTPHeaderField:"Authorization"),"Bearer "+key)
        }
        XCTAssertEqual(AIModelProfiles(defaults:defaults).selected,.original)
    }
}
