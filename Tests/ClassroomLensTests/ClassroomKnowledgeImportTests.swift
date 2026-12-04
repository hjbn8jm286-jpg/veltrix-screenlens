import XCTest
import MedCoreCore
@testable import ClassroomLens

final class ClassroomKnowledgeImportTests: XCTestCase {
    func testDirectImportAndReplay() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = try Store(directory: folder)
        let bridge = ClassroomMedCore(directory: folder)
        let notes = "关节囊\n课堂笔记一\n---\n肩关节\n课堂笔记二"
        let first = try await bridge.importNotes(notes)
        let second = try await bridge.importNotes(notes)
        let rows = try await store.privateKnowledge()
        XCTAssertEqual(first.added, 2)
        XCTAssertEqual(second.added, 0)
        XCTAssertEqual(Set(rows.map(\.title)), ["关节囊", "肩关节"])
        XCTAssertTrue(rows.allSatisfy { !$0.isPublic && $0.origin == "imported" })
    }
}

extension ClassroomKnowledgeImportTests {
    func testManualSearchKeepsThePhraseAndSingleCharacter() {
        XCTAssertEqual(ClassroomMedCore.keywords("  临床解剖学  ", manual: true).first, "临床解剖学")
        XCTAssertEqual(ClassroomMedCore.keywords("肺", manual: true), ["肺"])
        XCTAssertTrue(ClassroomMedCore.keywords("！", manual: true).isEmpty)
    }

    func testPracticeFollowsVisibleKnowledgeAndWritesOneMistake() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let store = try Store(directory: folder)
        let bridge = ClassroomMedCore(directory: folder)
        let prompts = ["指定配套练习", "胸膜关键词匹配", "未展示知识点的配套题"]
        let examples = prompts.map {
            ExchangeQuestion(textbook: "练习", prompt: $0, options: ["选项一", "选项二"], answer: 0, explanation: "解析")
        }
        _ = try await store.importQuestions(examples)
        let questions = try await bridge.questions(query: "")
        let linked = try XCTUnwrap(questions.first { $0.prompt == prompts[0] })
        let unrelated = try XCTUnwrap(questions.first { $0.prompt == prompts[2] })
        for index in 0..<9 {
            let point = KnowledgePoint(id: "point-\(index)", title: "胸膜知识点\(index)", body: "同一检索词",
                                       questionReferences: index == 0 ? [linked.id] : index == 8 ? [unrelated.id] : [])
            try await store.saveKnowledge(point)
        }
        try await store.saveKnowledge(KnowledgePoint(id: "copy", title: "胸膜知识点0", body: "同一检索词"))
        let matches = try await bridge.find(["胸膜"])
        XCTAssertEqual(matches.knowledge.count, 8)
        XCTAssertEqual(Set(matches.knowledge.map(\.title)).count, 8)
        XCTAssertEqual(matches.questions.map(\.prompt), [prompts[0], prompts[1]])
        let correct = try await bridge.answer(linked, selected: [1], text: "", selfReviewed: nil, elapsed: 1)
        XCTAssertFalse(correct)
        let summary = try await store.personalSummary()
        XCTAssertEqual(summary.attempts, 1)
        XCTAssertEqual(summary.mistakes, 1)
    }
}
