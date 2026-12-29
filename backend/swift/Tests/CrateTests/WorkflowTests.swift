import SwiftUI
import XCTest
@testable import Crate

@MainActor
final class WorkflowTests: XCTestCase {
    func testRunningImportShowsProgressAndAllowsCancellationUntilWriting() async throws {
        _ = NSApplication.shared
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let app = Workspace(directory: root)
        app.navigate(.activity)
        app.operation = "prepare"
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 950, height: 675),
                              styleMask: [.titled], backing: .buffered, defer: false)
        let host = NSHostingView(rootView: MainWindow().environmentObject(app))
        window.contentView = host
        defer { window.contentView = nil }
        for count in [1, 87, 170] {
            app.fraction = Double(count) / 170
            app.status = "Analyzed \(count) of 170 · " + String(repeating: "Long title ", count: 30)
            try await Task.sleep(nanoseconds: 20_000_000)
            host.layoutSubtreeIfNeeded()
            XCTAssertTrue(app.cancellable)
            XCTAssertTrue(app.busy)
            XCTAssertEqual(host.bounds.size, NSSize(width: 950, height: 675))
            XCTAssertGreaterThan(host.fittingSize.height, 100)
            XCTAssertLessThanOrEqual(host.fittingSize.height, host.bounds.height)
        }
        for command in ["apply", "create", "sync"] {
            app.operation = command
            XCTAssertFalse(app.cancellable)
        }
        app.operation = ""
        XCTAssertFalse(app.busy)
        XCTAssertFalse(FileManager.default.fileExists(atPath: root.path))
    }

    func testOverlappingDownloadsCollapseButAnExplicitVersionCanRemainDistinct() async throws {
        func makeFeature(_ path: String, _ id: String, replacement: Bool = false) -> Feature {
            Feature(path: path, title: "Test", artist: "Artist", durationSec: 180, sampleRate: 44100,
                    bpm: 126, musicalKey: "Dm", camelotKey: "7A", keyConfidence: 1, loudnessDbfs: -12,
                    peakDbfs: -1, energy: 7, firstDownbeatSec: 0.1, cueHints: [], sourceUrl: "",
                    sourceId: id, analysisVersion: 9, localReplacement: replacement)
        }
        let app = Workspace(directory: FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString))
        app.catalog = [makeFeature("/a", "778899"), makeFeature("/b", "778899"),
                       makeFeature("/c", "778899", replacement: true),
                       makeFeature("/d", ""), makeFeature("/e", "")]
        XCTAssertEqual(app.downloads.map(\.path), ["/a", "/c", "/d", "/e"])
    }

    func testUpAfterFilingReopensPreviousTrackWithoutUndoingIt() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let app = Workspace(directory: root)
        defer { app.flush(); try? FileManager.default.removeItem(at: root) }
        app.state.source = "likes"
        let tracks = (1...3).map { i in
            Track(id: "\(i)", title: "Item \(i)", artist: "", path: root.appendingPathComponent("\(i)").path,
                  bpm: 120, camelotKey: "7A", durationSec: 180, artworkPath: "")
        }
        app.setTracks(tracks)
        app.advance(app.state.maps[0])
        XCTAssertEqual(app.current?.id, "2")
        app.step(-1)
        XCTAssertTrue(app.showAll)
        XCTAssertEqual(app.current?.id, "1")
        XCTAssertEqual(app.state.assignments.first?.playlistName, "Indie House")
        app.browse(false)
        app.advance(nil)
        app.browse(true)
        app.returnToQueue(tracks[1])
        XCTAssertEqual(app.unsortedCount, 2)
        app.undo()
        XCTAssertEqual(app.unsortedCount, 1)
    }
}

extension Workspace {
    func setTracks(_ tracks: [Track]) {
        let lists = playlists.isEmpty
            ? [Playlist(id: state.source, name: "Fixture", path: "Fixture", songCount: tracks.count)]
            : playlists
        let snapshot = LibrarySnapshot(playlists: lists, collection: tracks, order: [state.source: tracks.map(\.id)])
        useIndex(LibraryIndex(snapshot), playlists: lists)
    }
}
