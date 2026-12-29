import SwiftUI
import XCTest
@testable import Crate

@MainActor
final class ImportReviewTests: XCTestCase {
    private func host(_ app: Workspace) -> NSWindow {
        _ = NSApplication.shared
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1040, height: 700),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = NSHostingView(rootView: MainWindow().environmentObject(app))
        window.contentView?.layoutSubtreeIfNeeded()
        return window
    }

    private func render(_ window: NSWindow) async throws {
        window.contentView?.layoutSubtreeIfNeeded()
        try await Task.sleep(nanoseconds: 25_000_000)
        window.contentView?.layoutSubtreeIfNeeded()
    }

    func testReviewDismissalKeepsOldEditsIsolated() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let app = Workspace(directory: root)
        app.navigate(.add)
        let entries = (1...170).map { index in
            Entry(url: "https://soundcloud.com/test/\(index)", id: String(index),
                  title: "Track \(index)", artist: nil, artworkUrl: nil, existing: true, downloadable: false)
        }
        let plan = Plan(title: "Likes", folder: root.path, playlistName: "Likes", playlistId: "", entries: entries)
        let window = host(app)
        defer { window.contentView = nil }
        for _ in 0..<3 {
            let previous = ImportDraft(plan: plan, sourceURL: "https://soundcloud.com/test/likes")
            app.draft = previous
            try await render(window)
            previous.hotCues = true
            previous.plan.playlistName = "Edited"
            app.draft = nil // Back can fire while SwiftUI is still updating the form.
            try await render(window)
            let next = ImportDraft(plan: plan, sourceURL: previous.sourceURL)
            app.draft = next
            previous.plan.playlistName = "Late edit"
            await app.startImport(previous)
            XCTAssertTrue(app.draft === next)
            XCTAssertEqual(next.plan.playlistName, "Likes")
            XCTAssertFalse(next.hotCues)
            XCTAssertTrue(app.library.jobs.isEmpty)
            try await render(window)
            app.resetImport()
            try await render(window)
        }
    }

    func testChangeFolderThenStartFromHostedReview() async throws {
        guard let url = ProcessInfo.processInfo.environment["CRATE_LOCAL_SMOKE_URL"] else {
            throw XCTSkip("Requires an already downloaded local track.")
        }
        let sources: Sources = try await Worker().run("sources", request: Request()) { _ in }
        let known = try XCTUnwrap(sources.catalog.first { $0.sourceUrl == url })
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let destination = root.appendingPathComponent("Reviewed")
        let app = Workspace(directory: root)
        app.sourceURL = url
        app.folder = root.path
        app.navigate(.add)
        let window = host(app)
        defer { window.contentView = nil }
        await app.resolve()
        let first = try XCTUnwrap(app.draft)
        try await render(window)
        first.hotCues = true
        await app.changeFolder(to: destination)
        let draft = try XCTUnwrap(app.draft)
        XCTAssertFalse(first === draft)
        XCTAssertFalse(draft.hotCues)
        XCTAssertEqual(draft.plan.folder, destination.path)
        guard draft.plan.entries.count == 1, draft.plan.entries[0].id == known.sourceId,
              draft.plan.entries[0].existing == true else {
            XCTFail("Refusing to start a non-local import.")
            return
        }
        draft.plan.playlistName = "Test destination"
        try await render(window)
        let task = Task { await app.startImport(draft) }
        try await render(window)
        XCTAssertNil(app.draft)
        XCTAssertEqual(app.page, .activity)
        await task.value
        try await render(window)
        app.flush()
        XCTAssertNil(app.error)
        let job = try XCTUnwrap(app.job)
        XCTAssertEqual(job.plan.playlistName, "Test destination")
        XCTAssertFalse(job.hotCues)
        XCTAssertFalse(job.synced)
        XCTAssertEqual(job.features.count, 1)
        XCTAssertTrue(job.features[0].cueHints.isEmpty)
        XCTAssertTrue(FileManager.default.fileExists(atPath: root.appendingPathComponent("library.json").path))
    }
}
