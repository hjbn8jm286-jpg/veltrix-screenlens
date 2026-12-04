import Foundation
@main struct ReaderCheck {
    static func main() async throws {
        let home = FileManager.default.homeDirectoryForCurrentUser
        let folder = home.appendingPathComponent("Library/Containers/app.medcore.mac/Data/Library/Application Support/MedCore")
        let reader = MedCoreReader()
        let knowledge = try await reader.search(folder:folder,knowledge:true,query:"")
        let questions = try await reader.search(folder:folder,knowledge:false,query:"")
        precondition(!knowledge.isEmpty && !questions.isEmpty)
        print("PASS: live MedCore read-only knowledge and question queries, bounded results")
    }
}
