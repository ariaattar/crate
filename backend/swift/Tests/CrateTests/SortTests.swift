import AppKit
import XCTest
@testable import Crate

final class SortTests: XCTestCase {
    let house = KeyMap(key: "A", playlistId: "house", name: "Indie House")
    let techno = KeyMap(key: "S", playlistId: "tech", name: "Techno")

    func song(_ id: String, recording: String? = nil, in lists: [String] = ["likes"]) -> Track {
        Track(id: id, title: "Track \(id)", artist: "Test", path: "/missing/\(id)", bpm: 124,
              camelotKey: "1A", durationSec: 200, artworkPath: "", recordingId: recording,
              memberships: lists.map { Membership(playlistId: $0, trackId: id) })
    }

    func testExistingSessionsResolvePlaylistNamesWithoutReplayingOldAssignments() throws {
        let json = #"""
        {"source":"likes","maps":[{"key":"A","name":"Indie House","id":"35735662-95AA-4B41-BF9C-14E37DABE247"}],
        "history":[{"source":"likes","occurrence":"7-1","title":"Song","track_id":"7",
        "id":"1DFE4E64-29C8-4693-A9EA-29943130F8E4","applied":true,
        "target":{"key":"A","name":"Indie House","id":"35735662-95AA-4B41-BF9C-14E37DABE247"}}]}
        """#
        var state: SortState = try Codec.decode(Data(json.utf8))
        let filed = song("7", recording: "sc:12345", in: ["likes", "house"])
        state.reconcile([Playlist(id: "house", name: "Indie House", path: "Indie House", songCount: 1)], tracks: [filed])
        XCTAssertEqual(state.history.first?.target?.playlistId, "house")
        XCTAssertEqual(state.history.first?.recording, "sc:12345")
        XCTAssertTrue(state.assignments.isEmpty)
        XCTAssertTrue(state.remaining([filed]).isEmpty)
        // If the user removed it in Rekordbox since the previous session, allow filing again.
        XCTAssertEqual(state.remaining([song("7", recording: "sc:12345")]).count, 1)
    }

    func testMultiSelectionRestoresOnRelaunchAndUndoRestoresEntireEdit() throws {
        var state = SortState(source: "likes", maps: [house, techno])
        let first = song("1")
        state.edit(first, changes: [house, techno, house])
        state.edit(song("2"), changes: [], skip: true)
        var restored: SortState = try Codec.decode(Codec.encode(state))
        XCTAssertEqual(restored.remaining([song("3"), song("2"), first]).map(\.id), ["3"])
        XCTAssertEqual(restored.assignments.compactMap(\.playlistId), ["house", "tech"])
        XCTAssertEqual(restored.undo(), "rb:2")
        XCTAssertEqual(restored.undo(), first.recording)
        XCTAssertTrue(restored.history.isEmpty)
        XCTAssertFalse(restored.canUndo)
    }

    func testPendingToggleCancelsAndUndoRestoresPreviousTarget() {
        var state = SortState(source: "likes")
        state.edit(song("1"), changes: [state.maps[0]])
        state.edit(song("1"), changes: [state.maps[0], state.maps[1]])
        XCTAssertEqual(state.assignments.compactMap(\.playlistName), ["Tech House"])
        XCTAssertEqual(state.undo(), "rb:1")
        state.maps[0].name = "Other"
        XCTAssertEqual(state.assignments.first?.playlistName, "Indie House")
        state.markApplied()
        XCTAssertFalse(state.canUndo)
        XCTAssertTrue(state.pending.isEmpty)
    }

    func testOverlapIgnoresDifferentRekordboxIDsButKeepsUnrelatedMembershipsAndLocalSkips() {
        var state = SortState(source: "likes", maps: [house, techno])
        let first = song("1", recording: "sc:11223", in: ["likes", "other"])
        let other = song("9", recording: "sc:11223", in: ["likes", "other"])
        XCTAssertEqual(state.remaining([first]).count, 1)
        state.edit(first, changes: [], skip: true)
        state.source = "other"
        XCTAssertEqual(state.remaining([other]).count, 1)
        state.edit(other, changes: [techno])
        state.source = "third"
        XCTAssertTrue(state.remaining([first]).isEmpty)
        XCTAssertTrue(state.destinations(for: first).contains("tech"))
        state.edit(first, changes: [techno])
        XCTAssertTrue(state.assignments.isEmpty)
        XCTAssertEqual(state.remaining([first]).count, 1)
    }

    func testMovingAnAppliedTrackTargetsTheExactExistingRow() throws {
        var state = SortState(source: "likes", maps: [house, techno])
        let original = song("1", recording: "sc:55555")
        state.edit(original, changes: [house])
        state.markApplied()
        var other = song("9", recording: original.recording, in: ["likes", "other"])
        other.memberships?.append(.init(playlistId: "house", trackId: "1"))
        state.source = "house"
        state.edit(other, changes: [house, techno])
        let removal = try XCTUnwrap(state.assignments.first { $0.remove == true })
        XCTAssertEqual(removal.trackId, "1")
        XCTAssertEqual(removal.sourceId, "likes")
        XCTAssertEqual(removal.playlistId, "house")
        XCTAssertEqual(state.destinations(for: other), ["likes", "other", "tech"])
        XCTAssertEqual(state.undo(), other.recording)
        XCTAssertEqual(state.destinations(for: other), ["likes", "other", "house"])
    }

    func testInvalidKeysAndEmptyNames() {
        XCTAssertTrue(KeyMap.valid(KeyMap.defaults))
        XCTAssertFalse(KeyMap.valid([KeyMap(key: "1", name: " "), KeyMap(key: "A", name: "a")]))
        XCTAssertFalse(KeyMap.valid([KeyMap(key: "1", name: "a"), KeyMap(key: "1", name: "b")]))
        XCTAssertFalse(KeyMap.valid([KeyMap(key: "Space", name: "a")]))
    }

    func testDefaultCuesAndPayloadFormat() throws {
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: Codec.encode(Request())) as? [String: Any])
        XCTAssertNil(json["hot_cues"])
        let encoded = try Codec.encode(Request(hotCues: true, assignments: [
            Assignment(trackId: "321", playlistId: "1", playlistName: nil, remove: true, sourceId: "2")
        ]))
        let text = String(decoding: encoded, as: UTF8.self)
        for key in ["hot_cues", "playlist_id", "track_id", "remove", "source_id"] { XCTAssertTrue(text.contains(key)) }
    }

    @MainActor
    func testCreatedPlaylistArrowsAndSearchNeverChangeSortProgress() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let app = Workspace(directory: root)
        app.state = SortState(source: "house", maps: [house, techno])
        let rows = ["a", "b", "c"].map { song($0, in: ["likes", "house"]) }
        app.state.edit(rows[0], changes: [], skip: true) // legacy Down used to skip
        let list = Playlist(id: "house", name: house.name, path: house.name, songCount: 4)
        let data = LibrarySnapshot(playlists: [list], collection: rows, order: ["house": ["a","a","b","c"]])
        app.useIndex(LibraryIndex(data), playlists: [list])
        XCTAssertTrue(app.showAll)
        XCTAssertEqual(app.queue.map(\.id), ["a","b","c"])
        let before = app.state.history.map(\.id)
        for (key, expected) in [(126,"a"),(125,"b"),(125,"c"),(125,"c"),(126,"b")] {
            XCTAssertTrue(app.shortcut(code: UInt16(key), value: ""))
            XCTAssertEqual(app.current?.id, expected)
            XCTAssertEqual(app.player.track?.id, expected)
        }
        app.query = "track C"
        try await waitForResults(app)
        XCTAssertEqual(app.current?.id, "b") // Typing never interrupts the current selection.
        XCTAssertTrue(app.searchKey(36))
        XCTAssertEqual(app.current?.id, "c")
        XCTAssertEqual(app.state.history.map(\.id), before)
        app.flush()
    }

    @MainActor
    func testShiftKeyPersistsBeforeAdvancingAndRegularKeyStillAdvances() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let app = Workspace(directory: root)
        app.state = SortState(source: "likes", maps: [house, techno])
        app.setTracks([song("1"), song("2"), song("3")])
        XCTAssertTrue(app.shortcut(code: 0, value: "A", flags: .shift))
        XCTAssertTrue(app.shortcut(code: 0, value: "A", flags: .shift, repeating: true))
        XCTAssertEqual(app.current?.id, "1")
        app.flush()
        let restored: SortState = try Codec.decode(Data(contentsOf: root.appendingPathComponent("sorting.json")))
        XCTAssertEqual(restored.pending.count, 1)
        XCTAssertTrue(app.shortcut(code: 1, value: "S", flags: .shift))
        XCTAssertTrue(app.shortcut(code: 36, value: ""))
        XCTAssertEqual(app.current?.id, "2")
        XCTAssertEqual(app.state.history.count, 2)
        XCTAssertTrue(app.shortcut(code: 0, value: "A"))
        XCTAssertEqual(app.current?.id, "3")
        app.undo()
        XCTAssertEqual(app.current?.id, "2")
        app.flush()
    }
}
