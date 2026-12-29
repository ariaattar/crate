import SwiftUI
import XCTest
@testable import Crate

// Small isolated collection. An older copy has the same SoundCloud ID, while
// a different song shares the artist and has no playlist membership at all.
private let playlists = [
    Playlist(id: "1", name: "Likes", path: "Likes", songCount: 1),
    Playlist(id: "2", name: "Archive", path: "Archive", songCount: 1),
    Playlist(id: "3", name: "Indie House", path: "Sets / Indie House", songCount: 0)
]

private func song(_ id: String, _ title: String, recording: String) -> Track {
    Track(id: id, title: title, artist: "Sol", path: "/missing/\(id)/\(title).mp3",
          bpm: 127.997, camelotKey: "6A", durationSec: 206, artworkPath: "", recordingId: recording)
}

private let original = song("11", "Eclipse", recording: "sc:1234567890")
private let alias = song("12", "Éclipse (Dub)", recording: original.recording)
private let unfiled = song("15", "Night & Day", recording: "sc:99999")
private let snapshot = LibrarySnapshot(playlists: playlists, collection: [original, alias, unfiled],
                                       order: ["1": ["11"], "2": ["12"], "3": []])
private let house = KeyMap(key: "A", playlistId: "3", name: "Indie House")

final class SearchTests: XCTestCase {
    func testGlobalAliasesUnfiledAndPartialOutOfOrderTerms() throws {
        let index = LibraryIndex(snapshot)
        for text in ["eclipse", "Eclipsé Sol", "SOL ecl", "1234567890", "dub 6A 128", "archive sol"] {
            let hits = index.search(text, source: "3", pending: [])
            XCTAssertEqual(hits.map(\.id), [original.recording], text)
            XCTAssertEqual(Set(try XCTUnwrap(hits.first).playlists.map(\.id)), ["1", "2"])
        }
        let loose = try XCTUnwrap(index.search("day night", source: "1", pending: []).first)
        XCTAssertEqual(loose.track.id, "15")
        XCTAssertEqual(loose.location, "Rekordbox collection")
        XCTAssertTrue(index.search("missing title", source: "2", pending: []).isEmpty)
        XCTAssertTrue(index.search("  ", source: "2", pending: []).isEmpty)
    }

    func testDownloadsSearchableWithoutRekordbox() throws {
        let local = Feature(path: "/missing/preview.mp3", title: "Night Drive", artist: "Sunset",
                            durationSec: 251, sampleRate: 44100, bpm: 120, musicalKey: "Dm", camelotKey: "7A",
                            keyConfidence: 1, loudnessDbfs: -12, peakDbfs: -1, energy: 7,
                            firstDownbeatSec: 0, cueHints: [], sourceUrl: "https://soundcloud.com/dj/demo",
                            sourceId: "77555", analysisVersion: 9)
        let empty = LibrarySnapshot(playlists: [], collection: [], order: [:])
        let index = LibraryIndex(empty, downloads: [local])
        let result = try XCTUnwrap(index.search("7a sunset demo", source: "", pending: []).first)
        XCTAssertEqual(result.feature?.path, local.path)
        XCTAssertEqual(result.location, "Downloads")
    }

    func testRemovalsAndUndoChangeVisibleLocationsWithoutRewritingSnapshot() throws {
        let saved = LibrarySnapshot(playlists: playlists, collection: snapshot.collection,
                                    order: ["1": ["11"], "2": ["12"], "3": ["12"]])
        let index = LibraryIndex(saved)
        var state = SortState(source: "1", maps: [house])
        let track = try XCTUnwrap(index.tracks(in: "1", pending: []).first)
        state.edit(track, changes: [house])
        XCTAssertEqual(state.pending.first?.trackId, alias.id)
        XCTAssertEqual(index.counts(pending: state.pending)["3"], 0)
        let hit = try XCTUnwrap(index.search("eclipse", source: "1", pending: state.pending).first)
        XCTAssertEqual(hit.removals, ["Sets / Indie House"])
        XCTAssertFalse(hit.playlists.contains { $0.id == "3" })
        XCTAssertEqual(state.undo(), original.recording)
        XCTAssertEqual(index.tracks(in: "3", pending: state.pending).first?.id, alias.id)
    }

    @MainActor
    func testPendingEclipseRestoresIntoEmptyDestinationBeforeSync() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let first = Workspace(directory: root)
        first.state = SortState(source: "1", maps: [house])
        first.useIndex(LibraryIndex(snapshot), playlists: playlists)
        first.advance(house)
        first.flush()
        XCTAssertEqual(first.counts["3"], 1)
        try Codec.encode(snapshot).write(to: root.appendingPathComponent("playlist-cache-v1.json"))

        let app = Workspace(directory: root)
        defer { app.flush() }
        app.state = try Codec.decode(Data(contentsOf: root.appendingPathComponent("sorting.json")))
        await app.restoreIndex()
        XCTAssertTrue(app.usingCache)
        app.load("3")
        XCTAssertEqual(app.tracks.map(\.id), [original.id])
        app.query = "night"
        app.query = "eclipse indie"
        try await waitForResults(app)
        XCTAssertEqual(app.hits.map(\.id), [original.recording])
        XCTAssertEqual(app.hits.first?.pending, ["Sets / Indie House"])
        XCTAssertEqual(app.hits.first?.playlists.first?.id, "3")
        XCTAssertTrue(app.searchKey(36))
        XCTAssertEqual(app.current?.title, "Eclipse")
        XCTAssertTrue(app.query.isEmpty)
        let choice = try XCTUnwrap(app.state.pending.first)
        app.removeDecision(choice.id)
        XCTAssertEqual(app.counts["3"], 0)
        XCTAssertTrue(app.tracks.isEmpty)
        XCTAssertEqual(app.counts["1"], 1)
        app.query = "eclipse"
        try await waitForResults(app)
        XCTAssertTrue(try XCTUnwrap(app.hits.first).pending.isEmpty)
        XCTAssertTrue(app.searchKey(53))
        XCTAssertEqual(app.state.source, "3")
        XCTAssertTrue(app.state.pending.isEmpty)
    }

    @MainActor
    func testGlobalSearchCanOpenSpecificPlaylistAndRespectsRefresh() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let app = Workspace(directory: root)
        defer { app.flush(); try? FileManager.default.removeItem(at: root) }
        app.useIndex(LibraryIndex(snapshot), playlists: playlists)
        app.navigate(.activity)
        app.state.edit(original, changes: [house])
        app.rebuild()
        app.query = "eclipse"
        try await waitForResults(app)
        if let path = ProcessInfo.processInfo.environment["CRATE_LAYOUT_DIR"] {
            let view = NSHostingView(rootView: MainWindow().environmentObject(app))
            let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 950, height: 675),
                                  styleMask: [.titled], backing: .buffered, defer: false)
            window.contentView = view
            defer { window.contentView = nil }
            try await Task.sleep(for: .milliseconds(100))
            view.layoutSubtreeIfNeeded()
            let rep = try XCTUnwrap(view.bitmapImageRepForCachingDisplay(in: view.bounds))
            view.cacheDisplay(in: view.bounds, to: rep)
            let png = try XCTUnwrap(rep.representation(using: .png, properties: [:]))
            try png.write(to: URL(fileURLWithPath: path).appendingPathComponent("search.png"))
        }
        app.openHit(try XCTUnwrap(app.hits.first), playlist: playlists[1])
        XCTAssertEqual(app.page, .sort)
        XCTAssertEqual(app.current?.id, alias.id)
        XCTAssertEqual(app.state.source, "2")
        app.query = "eclipse"
        let empty = LibrarySnapshot(playlists: [], collection: [], order: [:])
        app.useIndex(LibraryIndex(empty), playlists: [])
        try await waitForResults(app)
        XCTAssertTrue(app.hits.isEmpty)
        XCTAssertTrue(app.tracks.isEmpty)
    }
}

@MainActor
func waitForResults(_ app: Workspace) async throws {
    for _ in 0..<200 where app.finding { try await Task.sleep(for: .milliseconds(10)) }
    XCTAssertFalse(app.finding)
}
