import SwiftUI
import XCTest
@testable import Crate

@MainActor
final class SortingLayoutTests: XCTestCase {
    private func descendants(_ view: NSView) -> [NSView] {
        view.subviews.flatMap { [$0] + descendants($0) }
    }

    func testFourMappingsFitBesideSkipAtMinimumWindowSize() {
        let content = 950 - 224 - 1 - 2 * Design.inset
        let usable = content - 94 - 10
        XCTAssertEqual(Design.keyColumns(count: 4, width: usable), 4)
        XCTAssertEqual(Design.keyColumns(count: 36, width: usable), 4)
        XCTAssertEqual(Design.keyColumns(count: 1, width: usable), 1)
    }

    func testHostedPlaylistAtMinimumAndDefaultSize() async throws {
        _ = NSApplication.shared
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let app = Workspace(directory: root)
        defer { app.flush(); try? FileManager.default.removeItem(at: root) }
        app.state.source = "0"
        let names = ["Likes", "Indie House", "Tech House", "Techno", "Classics"]
        app.playlists = names.enumerated().map { index, name in
            Playlist(id: String(index), name: name, path: name, songCount: 30)
        }
        app.state.maps = zip(["A", "S", "W", "E"], app.playlists.dropFirst()).map {
            KeyMap(key: $0, playlistId: $1.id, name: $1.name)
        }
        let songs = (1...30).map { i in
            Track(id: "\(i)", title: "Night Drive (Extended Mix) \(i)", artist: "Test Artist",
                  path: root.appendingPathComponent("\(i).wav").path, bpm: 125,
                  camelotKey: "7A", durationSec: 312, artworkPath: "")
        }
        app.setTracks(songs)
        for (width, height, dark) in [(950, 675, true), (1190, 810, false)] {
            let size = NSSize(width: width, height: height)
            let window = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                                  styleMask: [.titled], backing: .buffered, defer: false)
            window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            let host = NSHostingView(rootView: MainWindow().environmentObject(app))
            window.contentView = host
            defer { window.contentView = nil }
            for mode in ["queue", "filed", "many"] {
                if mode == "filed" {
                    app.browse(true)
                    app.toggle(app.state.maps[0])
                    app.toggle(app.state.maps[1])
                } else if mode == "many" {
                    app.state.maps.append(contentsOf: KeyMap.available.dropFirst(12).map {
                        KeyMap(key: $0, name: "Genre with an exceptionally long title · " + $0)
                    })
                }
                host.layoutSubtreeIfNeeded()
                try await Task.sleep(nanoseconds: 60_000_000)
                host.layoutSubtreeIfNeeded()
                // fittingSize includes full song titles and every row outside
                // the viewport. Check the actual viewport and scroll directions.
                XCTAssertEqual(host.bounds.size, size)
                let scrolls = descendants(host).compactMap { $0 as? NSScrollView }
                let keyGrid = try XCTUnwrap(scrolls.first { abs($0.frame.height - (mode == "many" ? 100 : 46)) < 1 })
                if mode != "many" {
                    XCTAssertLessThanOrEqual(try XCTUnwrap(keyGrid.documentView).frame.height, keyGrid.contentSize.height + 1)
                }
                XCTAssertTrue(scrolls.contains { $0.frame.height > 90 && ($0.documentView?.frame.height ?? 0) > 1000 })
                for scroll in scrolls {
                    XCTAssertLessThanOrEqual(scroll.documentView?.frame.width ?? 0, scroll.contentSize.width + 1)
                }
                if let path = ProcessInfo.processInfo.environment["CRATE_LAYOUT_DIR"] {
                    let rep = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
                    host.cacheDisplay(in: host.bounds, to: rep)
                    let png = try XCTUnwrap(rep.representation(using: .png, properties: [:]))
                    try png.write(to: URL(fileURLWithPath: path).appendingPathComponent("\(mode)-\(width).png"))
                }
            }
            app.state.maps = Array(app.state.maps.prefix(4))
            app.undo()
            app.undo()
            app.browse(false)
        }
    }
}
