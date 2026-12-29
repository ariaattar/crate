import Foundation

enum Page: String, CaseIterable {
    case sort = "Quick Sort", downloads = "Downloads", add = "New Import", activity = "Activity"
    var icon: String {
        switch self {
        case .sort: "square.stack.3d.up"
        case .downloads: "music.note.list"
        case .add: "arrow.down.circle"
        case .activity: "waveform.path.ecg"
        }
    }
}
enum Panel: String, Identifiable {
    case bindings, review, playlist, track, memberships
    var id: String { rawValue }
}

struct Playlist: Codable, Identifiable {
    let id, name, path: String
    let songCount: Int
}

struct Membership: Codable, Equatable {
    let playlistId, trackId: String
}

struct Track: Codable, Identifiable, Equatable {
    let id, title, artist, path: String
    let bpm: Double
    let camelotKey: String
    let durationSec: Double
    let artworkPath: String
    var recordingId: String?
    var memberships: [Membership]?
    var recording: String { recordingId ?? "rb:" + id }
    var tempo: String { bpm > 0 ? bpm.formatted(.number.precision(.fractionLength(0...1))) : "—" }
    var key: String { camelotKey.isEmpty ? "—" : camelotKey }
    var byline: String { artist.isEmpty ? "Unknown artist" : artist }
    var symbol: String { id + ":" + path }
}

struct KeyMap: Codable, Equatable, Identifiable {
    var id = UUID()
    var key: String
    var playlistId: String?
    var name: String
    var destination: String { playlistId ?? "new:" + name.trimmed.lowercased() }

    func resolved(in playlists: [Playlist]) -> KeyMap {
        let matches = playlists.filter { p in
            playlistId.map { $0 == p.id } ?? (p.path.caseInsensitiveCompare(name.trimmed) == .orderedSame)
        }
        guard matches.count == 1, let list = matches.first else { return self }
        return KeyMap(id: id, key: key, playlistId: list.id, name: list.name)
    }
    static let available = "ASDFGHJKLQWERTYUIOPZXCVBNM1234567890".map(String.init)
    static let defaults = [KeyMap(key: "A", name: "Indie House"), KeyMap(key: "S", name: "Tech House")]
    static func valid(_ maps: [KeyMap]) -> Bool {
        !maps.isEmpty && Set(maps.map(\.key)).count == maps.count &&
        maps.allSatisfy { available.contains($0.key) && !$0.name.trimmed.isEmpty && $0.name.count <= 255 }
    }
}

struct Entry: Codable {
    let url: String
    let id, title, artist, artworkUrl: String?
    let existing, downloadable: Bool?
    var label: String { (title?.isEmpty == false ? title : nil) ?? url }
}
struct Plan: Codable {
    var title, folder, playlistName, playlistId: String
    var entries: [Entry]
}
struct Failure: Codable {
    let entry: Entry
    let message: String
}
struct Cue: Codable {
    var name: String
    var seconds: Double
    var kind: String
    var hotcueSlot: Int?
    var endSeconds: Double?
    var loopBeats: Int?
}
struct Feature: Codable {
    let path, title, artist: String
    let durationSec: Double
    let sampleRate: Int
    let bpm: Double
    let musicalKey, camelotKey: String
    let keyConfidence, loudnessDbfs, peakDbfs: Double
    let energy: Int
    let firstDownbeatSec: Double
    var cueHints: [Cue]
    let sourceUrl, sourceId: String
    let analysisVersion: Int
    var localReplacement: Bool?
    var identity: String { sourceId.isEmpty || localReplacement == true ? path : "sc:" + sourceId }
    var track: Track {
        Track(id: sourceId.isEmpty ? path : sourceId, title: title, artist: artist, path: path,
              bpm: bpm, camelotKey: camelotKey, durationSec: durationSec, artworkPath: "")
    }
}
struct ImportJob: Codable, Identifiable {
    var id = UUID()
    var date = Date()
    var url: String
    var plan: Plan
    var hotCues: Bool
    var features: [Feature]
    var failures: [Failure]
    var exportDir: String
    var synced = false
}
struct Library: Codable {
    var jobs: [ImportJob] = []
    var items: [Feature] {
        var seen = Set<String>()
        return jobs.flatMap(\.features).filter { seen.insert($0.identity).inserted }
    }
}

extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
}
func timeLabel(_ seconds: Double) -> String {
    let s = max(0, Int(seconds.isFinite ? seconds : 0))
    return String(format: "%d:%02d", s/60, s%60)
}
enum Codec {
    static func encode<T: Encodable>(_ value: T) throws -> Data {
        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        return try encoder.encode(value)
    }
    static func decode<T: Decodable>(_ data: Data) throws -> T {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(T.self, from: data)
    }
}
