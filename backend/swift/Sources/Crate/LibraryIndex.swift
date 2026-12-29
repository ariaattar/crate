import Foundation

// Persist the last successful read only. Pending edits always come from
// sorting.json so an undo or a review change takes effect without rescanning.
struct LibrarySnapshot: Codable {
    let playlists: [Playlist]
    let collection: [Track]
    let order: [String: [String]]
}

struct SearchHit: Identifiable {
    let track: Track
    let playlists: [Playlist]
    let pending: [String]
    let removals: [String]
    let feature: Feature?
    var id: String { track.recording }
    var location: String {
        let parts = pending.map { $0 + " (pending)" } +
            playlists.map(\.path).filter { !pending.contains($0) } +
            removals.map { $0 + " (removal pending)" }
        if !parts.isEmpty { return parts.joined(separator: "  ·  ") }
        return feature == nil ? "Rekordbox collection" : "Downloads"
    }
}

private struct SearchDocument {
    var track: Track
    var fields: String
    var title: String
    var feature: Feature?

    static func fold(_ value: String) -> String {
        value.folding(options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive],
                      locale: Locale(identifier: "en_US_POSIX"))
            .components(separatedBy: CharacterSet.alphanumerics.inverted)
            .filter { !$0.isEmpty }.joined(separator: " ")
    }

    init(_ row: Track, feature: Feature? = nil) {
        track = row
        self.feature = feature
        title = Self.fold(row.title)
        let file = (row.path as NSString).lastPathComponent
        let tempo = row.bpm > 0 ? String(Int(row.bpm.rounded())) + " bpm" : ""
        let extra = [feature?.musicalKey, feature?.sourceUrl].compactMap { $0 }.joined(separator: " ")
        let sourceID = row.recording.hasPrefix("sc:") ? String(row.recording.dropFirst(3)) : ""
        fields = Self.fold([row.title, row.artist, row.camelotKey, tempo, file, row.id, sourceID, extra]
            .joined(separator: " "))
    }
}

struct LibraryIndex {
    private let byID: [String: Track]
    private let rows: [String: [Track]]
    private let lists: [String: Playlist]
    private let playlistTerms: [String: String]
    private var documents: [String: SearchDocument] = [:]
    let collection: [Track]

    init(_ snapshot: LibrarySnapshot, downloads: [Feature] = []) {
        lists = Dictionary(snapshot.playlists.map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
        playlistTerms = lists.mapValues { SearchDocument.fold($0.path) }
        var indexed = Dictionary(snapshot.collection.map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
        var links: [String: [Membership]] = [:]
        for (id, members) in snapshot.order {
            var seen = Set<String>()
            for member in members where seen.insert(member).inserted {
                guard let track = indexed[member] else { continue }
                links[track.recording, default: []].append(Membership(playlistId: id, trackId: member))
            }
        }
        for track in snapshot.collection {
            indexed[track.id]?.memberships = links[track.recording] ?? []
        }
        byID = indexed
        collection = snapshot.collection.compactMap { indexed[$0.id] }
        rows = snapshot.order.mapValues { ids in
            var seen = Set<String>()
            return ids.compactMap { indexed[$0] }.filter { seen.insert($0.recording).inserted }
        }
        for track in collection {
            let item = SearchDocument(track)
            if var previous = documents[track.recording] {
                previous.fields += " " + item.fields
                // Keep searchable aliases while displaying the more complete record.
                if previous.track.artist.isEmpty && !track.artist.isEmpty {
                    previous.track = track
                    previous.title = item.title
                }
                documents[track.recording] = previous
            } else { documents[track.recording] = item }
        }
        addDownloads(downloads)
    }

    mutating func addDownloads(_ downloads: [Feature]) {
        for feature in downloads {
            var row = feature.track
            row.recordingId = feature.identity
            let item = SearchDocument(row, feature: feature)
            if var doc = documents[row.recording] {
                if !doc.fields.contains(item.fields) { doc.fields += " " + item.fields }
                doc.feature = doc.feature ?? feature
                documents[row.recording] = doc
            } else { documents[row.recording] = item }
        }
    }

    func tracks(in playlist: String, pending: [Decision]) -> [Track] {
        let changes = pending.filter { $0.target?.playlistId == playlist }
        guard !changes.isEmpty else { return rows[playlist] ?? [] }
        let removed = Set(changes.filter { $0.remove == true }.map(\.recording))
        var result = (rows[playlist] ?? []).filter { !removed.contains($0.recording) }
        var seen = Set(result.map(\.recording))
        for edit in changes where edit.remove != true {
            if let track = byID[edit.trackId], seen.insert(track.recording).inserted { result.append(track) }
        }
        return result
    }

    func counts(pending: [Decision]) -> [String: Int] {
        var counts = rows.mapValues(\.count)
        for id in Set(pending.compactMap({ $0.target?.playlistId })) {
            counts[id] = tracks(in: id, pending: pending).count
        }
        return counts
    }

    func search(_ query: String, source: String, pending: [Decision]) -> [SearchHit] {
        let phrase = SearchDocument.fold(query)
        guard !phrase.isEmpty else { return [] }
        let terms = phrase.split(separator: " ").map(String.init)
        let edits = Dictionary(grouping: pending, by: \.recording)
        var results: [(Int, SearchHit)] = []
        for (key, doc) in documents {
            if Task.isCancelled { return [] }
            let changes = edits[key] ?? []
            var ids = Set((doc.track.memberships ?? []).map(\.playlistId))
            var added: [String] = [], removed: [String] = []
            for edit in changes {
                guard let target = edit.target else { continue }
                let name = lists[target.destination]?.path ?? target.name
                if edit.remove == true {
                    ids.remove(target.destination)
                    removed.append(name)
                } else {
                    ids.insert(target.destination)
                    added.append(name)
                }
            }
            guard terms.allSatisfy({ term in
                doc.fields.contains(term) || ids.contains { playlistTerms[$0]?.contains(term) == true } ||
                    added.contains { SearchDocument.fold($0).contains(term) }
            }) else { continue }
            let places = ids.compactMap { lists[$0] }.sorted {
                if $0.id == $1.id { return false }
                if $0.id == source { return true }
                if $1.id == source { return false }
                if added.contains($0.path) != added.contains($1.path) { return added.contains($0.path) }
                return $0.path.localizedStandardCompare($1.path) == .orderedAscending
            }
            let track = places.first.flatMap { place in
                if let id = changes.first(where: { $0.target?.playlistId == place.id })?.trackId {
                    return byID[id]
                }
                return doc.track.memberships?.first { $0.playlistId == place.id }.flatMap { byID[$0.trackId] }
            } ?? doc.track
            let score = (doc.title == phrase ? 8 : doc.title.hasPrefix(phrase) ? 4 : 0) +
                (ids.contains(source) ? 2 : 0) + (added.isEmpty ? 0 : 1)
            results.append((score, SearchHit(track: track, playlists: places, pending: added,
                                             removals: removed, feature: doc.feature)))
        }
        return results.sorted {
            if $0.0 != $1.0 { return $0.0 > $1.0 }
            return $0.1.track.title.localizedStandardCompare($1.1.track.title) == .orderedAscending
        }.map(\.1)
    }
}
