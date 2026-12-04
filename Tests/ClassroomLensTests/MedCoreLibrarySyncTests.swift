import XCTest
import MedCoreCore
@testable import ClassroomLens

final class MedCoreLibrarySyncTests: XCTestCase {
    private func question(_ text: String) -> ExchangeQuestion {
        ExchangeQuestion(textbook: "同步测试", prompt: text, options: ["甲", "乙"], answer: 0, explanation: "测试")
    }

    @MainActor
    func testRunningSidebarTracksBothLibrariesAcrossCommits() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let writer = try Store(directory: folder)
        let bridge = ClassroomMedCore(directory: folder)
        let reader = MedCoreReader()
        let initial = expectation(description: "Initial snapshot")
        let personal = expectation(description: "Private question and point committed")
        let published = expectation(description: "Public package installed")
        let replaced = expectation(description: "Public package updated, private point deleted")
        let removed = expectation(description: "Public package removed")
        let privatePoint = KnowledgePoint(title: "同步私人条目", body: "测试")
        let publicPoint = KnowledgePoint(id: "stable", title: "同步公共条目", body: "初版")
        let firstQuestion = question("同步公共初版")
        let secondQuestion = question("同步公共修订")
        let packageID = UUID()
        let request = MedCoreLibraryRequest(directory: folder.path, query: "同步", refresh: UUID())
        var step = 0
        var publicRowID: String?
        let loop = Task {
            await request.observe { path, live in
                let questions = try await bridge.questions(query: request.query, folder: path)
                let points = try await reader.search(folder: path, knowledge: true, query: request.query)
                let titles = Set(questions.map(\.prompt))
                let point = points.first { $0.title == publicPoint.title }
                let hasPrivate = points.contains { $0.id == "private/" + privatePoint.id }
                switch step {
                case 0 where titles.isEmpty && points.isEmpty:
                    XCTAssertFalse(live); step = 1; initial.fulfill()
                case 1 where titles.contains("同步私人试题") && hasPrivate:
                    XCTAssertTrue(live); step = 2; personal.fulfill()
                case 2 where titles.contains(firstQuestion.prompt) && point?.body == "初版":
                    XCTAssertTrue(hasPrivate); publicRowID = point?.id; step = 3; published.fulfill()
                case 3 where titles.contains(secondQuestion.prompt) && !hasPrivate && point?.body == "修订版":
                    XCTAssertFalse(titles.contains(firstQuestion.prompt))
                    XCTAssertEqual(point?.id, publicRowID); step = 4; replaced.fulfill()
                case 4 where point == nil && titles == ["同步私人试题"]:
                    step = 5; removed.fulfill()
                default: break
                }
            } onError: { XCTFail("Sidebar reload: " + $0.localizedDescription) }
        }
        defer { loop.cancel() }
        await fulfillment(of: [initial], timeout: 10)
        _ = try await writer.importQuestions([question("同步私人试题")])
        try await writer.saveKnowledge(privatePoint)
        await fulfillment(of: [personal], timeout: 10)
        _ = try await writer.installAnatomyDevelopmentChapter([firstQuestion], knowledge: [publicPoint], packageID: packageID)
        await fulfillment(of: [published], timeout: 10)
        var revised = publicPoint
        revised.body = "修订版"
        _ = try await writer.installAnatomyDevelopmentChapter([secondQuestion], knowledge: [revised], packageID: packageID)
        try await writer.deleteKnowledge(privatePoint)
        await fulfillment(of: [replaced], timeout: 10)
        try await writer.removePackage(packageID)
        await fulfillment(of: [removed], timeout: 10)
        loop.cancel()
        await loop.value
    }

    func testReplacementAtSameDirectoryUsesNewLibrary() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let folder = root.appendingPathComponent("active")
        let staged = root.appendingPathComponent("replacement")
        let monitor = MedCoreLibraryChanges()
        let bridge = ClassroomMedCore(directory: folder)
        let original = try Store(directory: folder)
        _ = try await original.importQuestions([question("原始库")])
        let oldRows = try await bridge.questions(query: "")
        let before = try await monitor.revision(in: folder)
        let unchanged = try await monitor.revision(in: folder)
        XCTAssertEqual(before, unchanged)
        XCTAssertTrue(oldRows.contains { $0.prompt == "原始库" })

        let replacement = try Store(directory: staged)
        _ = try await replacement.importQuestions([question("恢复库")])
        try FileManager.default.moveItem(at: folder, to: root.appendingPathComponent("old"))
        try FileManager.default.moveItem(at: staged, to: folder)
        let after = try await monitor.revision(in: folder)
        XCTAssertNotEqual(before.file, after.file)
        let newRows = try await bridge.questions(query: "")
        XCTAssertTrue(newRows.contains { $0.prompt == "恢复库" })
        XCTAssertFalse(newRows.contains { $0.prompt == "原始库" })
    }

    func testPagesBeyondOldLimitsAndActiveQuestionOrder() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let writer = try Store(directory: folder)
        let questions = (0..<209).map { question("分页检索测试第\($0)题") }
        _ = try await writer.importQuestions(questions)
        let points = (0..<205).map { KnowledgePoint(title: "检索条目\($0)", body: "测试") }
        _ = try await writer.importKnowledge(points)
        let publicQuestion = question("分页检索公开练习")
        _ = try await writer.installAnatomyDevelopmentChapter([publicQuestion], knowledge: [KnowledgePoint(title: "检索公共条目", body: "测试")])
        let bridge = ClassroomMedCore(directory: folder)
        let scope = try await bridge.questions(query: "")
        XCTAssertTrue(scope.contains { $0.prompt == questions.last?.prompt })
        let search = try await bridge.questions(query: "分页检索")
        let expected = Set(questions.map(\.prompt) + [publicQuestion.prompt])
        XCTAssertTrue(expected.isSubset(of: Set(search.map(\.prompt))))
        XCTAssertEqual(Set(search.map(\.id)).count, search.count)
        let knowledge = try await MedCoreReader().search(folder: folder, knowledge: true, query: "检索")
        XCTAssertEqual(knowledge.count, 206)
        XCTAssertTrue(knowledge.contains { $0.title == "检索公共条目" })
        let old = Array(search.dropFirst())
        let duringAnswer = liveLibraryRows(search, previous: old, answering: true)
        XCTAssertEqual(duringAnswer.map(\.id), old.map(\.id) + [search[0].id])
        XCTAssertEqual(liveLibraryRows(search, previous: old).first?.id, search[0].id)
    }
}
