import Foundation
import XCTest
@testable import Crate

final class ImportTests: XCTestCase {
    // Opt-in test with a supplied local track. Never request an audio download.
    func testLocalImportThroughSwiftWorker() async throws {
        guard let url = ProcessInfo.processInfo.environment["CRATE_LOCAL_SMOKE_URL"] else {
            throw XCTSkip("Set CRATE_LOCAL_SMOKE_URL to a previously downloaded SoundCloud track.")
        }
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let info: Sources = try await Worker().run("sources", request: Request()) { _ in }
        guard let saved = info.catalog.first(where: { $0.sourceUrl == url }) else {
            XCTFail("Supply the exact permalink of an existing local track.")
            return
        }
        let plan: Plan = try await Worker().run("resolve", request: Request(url: url, folder: root.path)) { _ in }
        guard plan.entries.count == 1, let entry = plan.entries.first,
              entry.existing == true, entry.id == saved.sourceId else {
            XCTFail("The engine did not resolve the requested local track.")
            return
        }
        for enabled in [false, true, false] {
            let status = expectation(description: "Import stage visible to the native app")
            status.assertForOverFulfill = false
            let prepared: Prepared = try await Worker().run("prepare", request: Request(plan: plan, hotCues: enabled)) { event in
                if (event.total ?? 0) > 0 { status.fulfill() }
            }
            await fulfillment(of: [status], timeout: 2)
            XCTAssertTrue(prepared.failures.isEmpty)
            let f = try XCTUnwrap(prepared.features.first)
            XCTAssertEqual(f.sourceId, entry.id)
            XCTAssertFalse(f.camelotKey.isEmpty)
            XCTAssertGreaterThan(f.bpm, 0)
            XCTAssertEqual(f.cueHints.isEmpty, !enabled)
            XCTAssertTrue(f.cueHints.allSatisfy { $0.hotcueSlot != nil })
            let path = URL(fileURLWithPath: prepared.exportDir).appendingPathComponent("rekordbox-import.xml")
            let xml = try String(contentsOf: path, encoding: .utf8)
            XCTAssertTrue(xml.contains("<TEMPO"))
            XCTAssertEqual(xml.contains("<POSITION_MARK"), enabled)
        }
    }
}
