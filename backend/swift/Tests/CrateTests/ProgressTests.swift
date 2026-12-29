import Foundation
import XCTest
@testable import Crate

final class ProgressTests: XCTestCase {
    @MainActor
    func testCloseImmediatelyAfterFilingSkippingAndUndo() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let workspace = Workspace(directory: folder)
        let tracks = ["1", "2", "3"].map { id in
            Track(id: id, title: "Track " + id, artist: "", path: folder.appendingPathComponent(id).path,
                  bpm: 120, camelotKey: "8A", durationSec: 100, artworkPath: "")
        }
        workspace.state.source = "likes"
        workspace.tracks = tracks
        workspace.queue = workspace.state.remaining(tracks)
        func readSession() throws -> SortState {
            try Codec.decode(Data(contentsOf: folder.appendingPathComponent("sorting.json")))
        }

        workspace.advance(workspace.state.maps[0])
        // The saved choice must reach disk before a quit or Rekordbox commit.
        for _ in 0..<100 {
            if (try? readSession().pending.count) == 1 { break }
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTAssertEqual(try readSession().assignments.first?.trackId, "1")
        workspace.advance(nil)
        workspace.advance(workspace.state.maps[1])
        workspace.undo()
        workspace.flush() // Same immediate drain as applicationShouldTerminate.
        let session = try readSession()
        XCTAssertEqual(session.source, "likes")
        XCTAssertEqual(session.history.count, 2)
        XCTAssertNil(session.history.last?.target)
        XCTAssertEqual(session.pending.count, 1)
        XCTAssertEqual(session.remaining(tracks).map { $0.id }, ["3"])
        XCTAssertEqual(session.maps, workspace.state.maps)
    }
}
