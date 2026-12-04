import Foundation
import Darwin
import CSQLite

struct MedCoreDatabaseFile: Equatable {
    let device: dev_t
    let inode: ino_t

    init(folder: URL) throws {
        let url = folder.appendingPathComponent("private-v2.sqlite")
        var info = stat()
        guard stat(url.path, &info) == 0 else {
            throw NoteError(text: L("未找到 MedCore 数据库，请选择 MedCore 数据目录。"))
        }
        device = info.st_dev
        inode = info.st_ino
    }
}

struct MedCoreLibraryRevision: Equatable {
    let folder: URL
    let file: MedCoreDatabaseFile
    let version: Int64
}

// data_version is comparable only on the same SQLite connection. Private edits and
// installs, upgrades or removals of public packages all commit to the main database.
actor MedCoreLibraryChanges {
    private var connection: OpaquePointer?
    private var previous: MedCoreLibraryRevision?

    deinit { sqlite3_close(connection) }

    func revision(in folder: URL) throws -> MedCoreLibraryRevision {
        let file = try MedCoreDatabaseFile(folder: folder)
        if connection == nil || previous?.folder != folder || previous?.file != file {
            sqlite3_close(connection)
            connection = nil
            let path = folder.appendingPathComponent("private-v2.sqlite").path
            guard sqlite3_open_v2(path, &connection, SQLITE_OPEN_READONLY, nil) == SQLITE_OK else {
                sqlite3_close(connection)
                connection = nil
                throw CocoaError(.fileReadNoPermission)
            }
            sqlite3_busy_timeout(connection, 800)
        }
        var statement: OpaquePointer?
        defer { sqlite3_finalize(statement) }
        guard sqlite3_prepare_v2(connection, "PRAGMA data_version", -1, &statement, nil) == SQLITE_OK,
              sqlite3_step(statement) == SQLITE_ROW else { throw CocoaError(.fileReadUnknown) }
        let next = MedCoreLibraryRevision(folder: folder, file: file, version: sqlite3_column_int64(statement, 0))
        previous = next
        return next
    }
}

struct MedCoreLibraryRequest: Equatable {
    let directory: String
    let query: String
    let refresh: UUID

    @MainActor
    func observe(load: (URL, Bool) async throws -> Void, onError: (Error) -> Void) async {
        let monitor = MedCoreLibraryChanges()
        var loaded: MedCoreLibraryRevision?
        do {
            try await Task.sleep(for: .milliseconds(220))
            while !Task.isCancelled {
                let folder = ClassroomMedCore.directory(selectedPath: directory)
                do {
                    let current = try await monitor.revision(in: folder)
                    try Task.checkCancellation()
                    if current != loaded {
                        try await load(folder, loaded?.folder == folder && loaded?.file == current.file)
                        loaded = current
                    }
                } catch is CancellationError { return }
                catch {
                    guard !Task.isCancelled else { return }
                    onError(error)
                    loaded = nil
                }
                try await Task.sleep(for: .seconds(1))
            }
        } catch {}
    }
}

// Keep existing row identities and order during a live update. Show additions first,
// except while a student is answering, when appending keeps the current row in place.
func liveLibraryRows<Row: Identifiable>(_ incoming: [Row], previous: [Row], answering: Bool = false) -> [Row] {
    let byID = Dictionary(incoming.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
    let existing = Set(previous.map(\.id))
    let retained = previous.compactMap { byID[$0.id] }
    let added = incoming.filter { !existing.contains($0.id) }
    return answering ? retained + added : added + retained
}
