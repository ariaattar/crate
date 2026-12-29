import Foundation

// Keep the original decision format readable. Older sessions identify a track
// by its Rekordbox row and identify newly created playlists by name.
struct Decision: Codable, Identifiable {
    var id = UUID()
    let source, occurrence, trackId, title: String
    var target: KeyMap?
    var applied = false
    var recordingId: String?
    var remove: Bool?
    var originId: String?
    var pending: Bool { target != nil && !applied }
    var recording: String { recordingId ?? "rb:" + trackId }
}

struct Assignment: Codable {
    let trackId: String
    let playlistId, playlistName: String?
    var remove: Bool?
    var sourceId: String?
}

struct Revision: Codable {
    let source, recording: String
    let added: [UUID]
    let replaced: [Decision]
}

struct SortState: Codable {
    var source = ""
    var maps = KeyMap.defaults
    var history: [Decision] = []
    var revisions: [Revision]?
    var pending: [Decision] { history.filter(\.pending) }
    var assignments: [Assignment] {
        pending.compactMap { choice in
            guard let map = choice.target else { return nil }
            return Assignment(trackId: choice.trackId, playlistId: map.playlistId,
                              playlistName: map.playlistId == nil ? map.name : nil,
                              remove: choice.remove, sourceId: choice.originId ?? choice.source)
        }
    }

    mutating func reconcile(_ playlists: [Playlist], tracks: [Track]) {
        maps = maps.map { $0.resolved(in: playlists) }
        var recordings: [String: String] = [:]
        for track in tracks {
            recordings[track.id] = track.recording
            for link in track.memberships ?? [] { recordings[link.trackId] = track.recording }
        }
        for i in history.indices {
            let decision = history[i]
            if decision.recordingId == nil { history[i].recordingId = recordings[decision.trackId] }
            history[i].target = decision.target?.resolved(in: playlists)
        }
    }

    // Apply pending changes on top of the current Rekordbox snapshot. Applied
    // history is never replayed over edits made directly in Rekordbox.
    func destinations(for track: Track) -> Set<String> {
        var result = Set((track.memberships ?? []).map(\.playlistId))
        for edit in history where edit.pending && edit.recording == track.recording {
            guard let key = edit.target?.destination else { continue }
            if edit.remove == true { result.remove(key) } else { result.insert(key) }
        }
        return result
    }

    func remaining(_ tracks: [Track]) -> [Track] {
        var mapped = Set(maps.map(\.destination))
        var skipped = Set<String>()
        var adds = Set<String>()
        var removed: [String: Set<String>] = [:]
        for edit in history {
            if let key = edit.target?.destination {
                mapped.insert(key)
                if edit.pending {
                    if edit.remove == true { removed[edit.recording, default: []].insert(key) }
                    else { adds.insert(edit.recording) }
                }
            } else if edit.source == source { skipped.insert(edit.recording) }
        }
        return tracks.filter { track in
            if skipped.contains(track.recording) || adds.contains(track.recording) { return false }
            return !(track.memberships ?? []).contains { link in
                mapped.contains(link.playlistId) && removed[track.recording]?.contains(link.playlistId) != true
            }
        }
    }

    // A filed genre can itself be open in the sidebar. Keep its original
    // source as the anchor for a move and never remove the last source.
    func origin(for track: Track, removing destination: String) -> String? {
        let links = Set((track.memberships ?? []).map(\.playlistId))
        // Pending destination rows still belong to their original source in
        // Rekordbox. Anchor further removals there until the batch is saved.
        if destination != source {
            if links.contains(source) { return source }
            return history.last {
                $0.pending && $0.recording == track.recording && $0.remove != true &&
                $0.target?.destination == source && links.contains($0.originId ?? $0.source)
            }.map { $0.originId ?? $0.source }
        }
        return history.last {
            $0.applied && $0.recording == track.recording && $0.remove != true &&
            $0.target?.destination == destination && $0.source != destination && links.contains($0.source)
        }?.source
    }

    func skipped(_ track: Track) -> [Decision] {
        history.filter { $0.source == source && $0.recording == track.recording && $0.target == nil }
    }

    mutating func unskip(_ track: Track) {
        record(track, added: [], replaced: skipped(track))
    }

    mutating func edit(_ track: Track, changes: [KeyMap], skip: Bool = false) {
        var added: [Decision] = []
        var replaced: [Decision] = []
        var seen = Set<String>()
        for map in changes where seen.insert(map.destination).inserted {
            if let old = history.first(where: {
                $0.pending && $0.recording == track.recording && $0.target?.destination == map.destination
            }) {
                replaced.append(old)
                continue
            }
            let existing = track.memberships?.first { $0.playlistId == map.playlistId }
            let origin = origin(for: track, removing: map.destination)
            if existing != nil && (origin == nil || origin == map.destination) { continue }
            added.append(Decision(source: source, occurrence: track.id + "-1", trackId: existing?.trackId ?? track.id,
                                  title: track.title, target: map, recordingId: track.recording,
                                  remove: existing == nil ? nil : true, originId: origin))
        }
        if skip {
            added.append(Decision(source: source, occurrence: track.id + "-1", trackId: track.id,
                                  title: track.title, target: nil, recordingId: track.recording))
        }
        if added.contains(where: { $0.target != nil && $0.remove != true }) {
            replaced.append(contentsOf: skipped(track))
        }
        record(track, added: added, replaced: replaced)
    }

    private mutating func record(_ track: Track, added: [Decision], replaced: [Decision]) {
        guard !added.isEmpty || !replaced.isEmpty else { return }
        let ids = Set(replaced.map(\.id))
        history.removeAll { ids.contains($0.id) }
        history.append(contentsOf: added)
        let revision = Revision(source: source, recording: track.recording, added: added.map(\.id), replaced: replaced)
        if revisions == nil { revisions = [] }
        revisions?.append(revision)
    }

    var canUndo: Bool { revisions?.last?.source == source }
    mutating func undo() -> String? {
        guard canUndo, let edit = revisions?.popLast() else { return nil }
        let ids = Set(edit.added)
        history.removeAll { ids.contains($0.id) }
        history.append(contentsOf: edit.replaced)
        return edit.recording
    }

    mutating func markApplied() {
        for i in history.indices where history[i].pending { history[i].applied = true }
        revisions = nil
    }
}
