import SwiftUI
import UniformTypeIdentifiers

// A closing SwiftUI form can read its bindings after the workspace has moved on.
// Keep the reviewed values alive until the last view of this draft is released.
@MainActor final class ImportDraft: ObservableObject {
    @Published var plan: Plan
    @Published var hotCues = false
    let sourceURL: String

    init(plan: Plan, sourceURL: String) {
        self.plan = plan
        self.sourceURL = sourceURL
    }
}

@MainActor final class Workspace: ObservableObject {
    @Published var page: Page = .sort
    @Published var panel: Panel?
    @Published var playlists: [Playlist] = []
    @Published var state = SortState()
    @Published var tracks: [Track] = []
    @Published var queue: [Track] = []
    @Published var cursor = 0
    @Published var showAll = false
    @Published var query = "" { didSet { if query != oldValue { updateSearch() } } }
    @Published var hits: [SearchHit] = []
    @Published var searchCursor = 0
    @Published var focusSearch = false
    @Published var dismissSearch = 0
    @Published var finding = false
    @Published var usingCache = false
    @Published var counts: [String: Int] = [:]
    @Published var pendingDestinations = Set<String>()
    private var index: LibraryIndex?
    private var searchTask: Task<Void, Never>?
    @Published var unsortedCount = 0
    @Published var status = ""
    @Published var fraction: Double?
    @Published var error: String?
    @Published var note = ""
    @Published var running = false
    @Published var problem: String?
    @Published var library = Library()
    @Published var catalog: [Feature] = []
    var downloads: [Feature] {
        var seen = Set<String>()
        return (library.items + catalog).filter { seen.insert($0.identity).inserted }
    }
    @Published var sourceURL = ""
    @Published var folder = ""
    @Published var draft: ImportDraft?
    @Published var token = ""
    @Published var selectedFeature: Feature?
    @Published var jobIndex = 0
    @Published var operation = ""
    @Published var auditionStart = UserDefaults.standard.double(forKey: "auditionStart") {
        didSet { UserDefaults.standard.set(auditionStart, forKey: "auditionStart") }
    }
    @Published var backupDir = ""
    let player = Player()
    private let store = DispatchQueue(label: "Crate.session", qos: .userInitiated)
    private let directory: URL
    private var worker: Worker?
    private var keyMonitor: Any?
    var likesURL = ""
    var busy: Bool { !operation.isEmpty }
    var cancellable: Bool { operation == "resolve" || operation == "prepare" }
    var source: Playlist? { playlists.first { $0.id == state.source } }
    var current: Track? { queue.indices.contains(cursor) ? queue[cursor] : nil }
    var job: ImportJob? { library.jobs.indices.contains(jobIndex) ? library.jobs[jobIndex] : nil }

    init(directory: URL? = nil) {
        self.directory = directory ?? FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Crate Swift")
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self, self.handle(event) else { return event }
            return nil
        }
    }

    func bootstrap() async {
        guard operation.isEmpty, playlists.isEmpty else { return }
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            let location = directory
            let (saved, downloads) = try await Task.detached {
                let sort = location.appendingPathComponent("sorting.json")
                let jobs = location.appendingPathComponent("library.json")
                let state: SortState = try FileManager.default.fileExists(atPath: sort.path) ?
                    Codec.decode(Data(contentsOf: sort)) : SortState()
                let library: Library = try FileManager.default.fileExists(atPath: jobs.path) ?
                    Codec.decode(Data(contentsOf: jobs)) : Library()
                return (state, library)
            }.value
            state = saved
            library = downloads
            await restoreIndex()
        } catch {
            self.error = "Could not load your saved session. \(error.localizedDescription)"
            return
        }
        await refresh()
    }

    private func save<T: Encodable>(_ value: T, file: String) {
        let url = directory.appendingPathComponent(file)
        store.async { [weak self] in
            do { try Codec.encode(value).write(to: url, options: .atomic) }
            catch { DispatchQueue.main.async { [weak self] in self?.error = error.localizedDescription } }
        }
    }
    func saveSort() { save(state, file: "sorting.json") }
    func saveLibrary() { save(library, file: "library.json") }
    func flush() { store.sync {} }

    private func run<T: Decodable & Sendable>(_ command: String, _ request: Request, _ description: String,
                                    credential: String = "") async throws -> T {
        if busy { throw WorkerError("Another task is in progress.") }
        operation = command
        status = description
        fraction = nil
        let task = Worker()
        worker = task
        defer { operation = ""; worker = nil; fraction = nil; status = "" }
        return try await task.run(command, request: request, token: credential) { [weak self, weak task] info in
            guard let self, let task, self.worker === task else { return }
            self.status = info.message ?? description
            if let total = info.total, let n = info.current, total > 0 {
                self.fraction = min(1, Double(n)/Double(total))
            }
        }
    }
    func cancel() { if cancellable { worker?.cancel() } }

    private var snapshotURL: URL { directory.appendingPathComponent("playlist-cache-v1.json") }

    func restoreIndex() async {
        let url = snapshotURL
        let local = downloads
        let (snapshot, cached) = await Task.detached {
            let saved: LibrarySnapshot? = try? Codec.decode(Data(contentsOf: url))
            let snapshot = saved ?? LibrarySnapshot(playlists: [], collection: [], order: [:])
            return (snapshot, LibraryIndex(snapshot, downloads: local))
        }.value
        useIndex(cached, playlists: snapshot.playlists, cached: true)
    }

    func refresh() async {
        guard !busy else { return }
        do {
            let info: Sources = try await run("sources", Request(), "Refreshing library…")
            catalog = info.catalog
            likesURL = info.likesUrl
            running = info.running
            if let warning = info.warning {
                problem = warning
                if index != nil {
                    usingCache = true
                    index?.addDownloads(info.catalog)
                    if !query.isEmpty { updateSearch() }
                    return
                }
            }
            let snapshot = info.snapshot
            let local = downloads
            let updated = await Task.detached { LibraryIndex(snapshot, downloads: local) }.value
            useIndex(updated, playlists: info.playlists, preferred: info.preferredId, cached: info.warning != nil)
            if info.warning == nil {
                problem = nil
                let url = snapshotURL
                store.async { try? Codec.encode(snapshot).write(to: url, options: .atomic) }
                saveSort()
            }
        } catch {
            problem = error.localizedDescription
            usingCache = index != nil
        }
    }

    func useIndex(_ updated: LibraryIndex, playlists lists: [Playlist], preferred: String = "", cached: Bool = false) {
        usingCache = cached
        index = updated
        playlists = lists
        if !lists.contains(where: { $0.id == state.source }) && (!cached || state.source.isEmpty) {
            let likes = lists.first { $0.name.localizedCaseInsensitiveContains("likes") }
            state.source = (lists.first { $0.id == preferred } ?? likes ?? lists.first)?.id ?? ""
        }
        // Never resolve name-only destinations against a stale cache.
        if !cached { state.reconcile(lists, tracks: updated.collection) }
        let keep = current?.recording
        let rows = updated.tracks(in: state.source, pending: state.pending)
        if keep == nil {
            showAll = state.maps.contains { $0.playlistId == state.source } || state.remaining(rows).isEmpty
        }
        rebuild(keeping: keep)
    }

    func load(_ id: String, recording: String? = nil) {
        guard let index, playlists.contains(where: { $0.id == id }) else { return }
        let same = state.source == id
        let keep = recording ?? (same ? current?.recording : nil)
        if !query.isEmpty { endSearch() }
        state.source = id
        if recording != nil { showAll = true }
        else if !same {
            let rows = index.tracks(in: id, pending: state.pending)
            showAll = state.maps.contains { $0.playlistId == id } || state.remaining(rows).isEmpty
        }
        rebuild(keeping: keep)
        saveSort()
    }

    private func updateSearch() {
        searchTask?.cancel()
        searchCursor = 0
        hits = []
        guard let index, !query.trimmed.isEmpty else { finding = false; return }
        finding = true
        let text = query, source = state.source, pending = state.pending
        searchTask = Task {
            do { try await Task.sleep(for: .milliseconds(55)) } catch { return }
            let results = await Task.detached(priority: .userInitiated) {
                index.search(text, source: source, pending: pending)
            }.value
            guard !Task.isCancelled else { return }
            hits = results
            finding = false
        }
    }

    func endSearch() {
        query = ""
        dismissSearch += 1
    }

    func openHit(_ hit: SearchHit, playlist: Playlist? = nil) {
        if let place = playlist ?? hit.playlists.first {
            endSearch()
            navigate(.sort)
            load(place.id, recording: hit.id)
        } else if let feature = hit.feature {
            selectedFeature = feature
            panel = .track
            player.load(feature.track, autoplay: false)
        } else { reveal(hit.track) }
    }

    func reveal(_ track: Track) {
        guard !track.path.isEmpty, FileManager.default.fileExists(atPath: track.path) else {
            error = "The audio file isn’t available at its saved location. Check the drive and refresh the library."
            return
        }
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: track.path)])
    }

    func searchKey(_ code: UInt16) -> Bool {
        switch code {
        case 125: searchCursor = min(searchCursor + 1, max(0, hits.count - 1))
        case 126: searchCursor = max(0, searchCursor - 1)
        case 36, 76:
            if hits.indices.contains(searchCursor) { openHit(hits[searchCursor]) }
        case 53: endSearch()
        default: return false
        }
        return true
    }

    func navigate(_ newPage: Page) {
        if !query.isEmpty { endSearch() }
        guard page != newPage else { return }
        player.clear()
        page = newPage
        if newPage == .sort { cueCurrent(autoplay: false) }
    }
    private func cueCurrent(autoplay: Bool) {
        guard page == .sort else { return }
        if let current {
            if player.track?.symbol != current.symbol {
                player.load(current, start: auditionStart, autoplay: autoplay)
            } else if autoplay && !player.playing { player.play() }
            if queue.indices.contains(cursor + 1) { player.prefetch(queue[cursor + 1]) }
        } else { player.clear() }
    }
    func rebuild(keeping recording: String? = nil, play: Bool = false, hold: Track? = nil) {
        if let index {
            let pending = state.pending
            tracks = index.tracks(in: state.source, pending: pending)
            counts = index.counts(pending: pending)
            pendingDestinations = Set(pending.compactMap { $0.target?.playlistId })
            if !query.trimmed.isEmpty { updateSearch() }
        }
        let remaining = state.remaining(tracks)
        unsortedCount = remaining.count
        if showAll { queue = tracks }
        else if let hold {
            let ids = Set(remaining.map(\.recording)).union([hold.recording])
            queue = tracks.filter { ids.contains($0.recording) }
        } else { queue = remaining }
        cursor = queue.firstIndex { $0.recording == recording } ?? 0
        cueCurrent(autoplay: play)
    }
    func browse(_ all: Bool) {
        let keep = current?.recording
        query = ""
        showAll = all
        rebuild(keeping: keep)
    }
    func select(_ index: Int) {
        guard queue.indices.contains(index), operation != "apply" else { return }
        cursor = index
        cueCurrent(autoplay: true)
    }
    func step(_ direction: Int) {
        if !showAll && cursor == 0 && direction < 0 {
            let position = tracks.firstIndex { $0.recording == current?.recording } ?? tracks.count
            guard position > 0 else { return }
            browse(true)
            select(position - 1)
        } else { select(cursor + direction) }
    }

    var options: [KeyMap] {
        var seen = Set<String>()
        let previouslyUsed = state.history.compactMap(\.target)
        let lists = playlists.map { KeyMap(key: "", playlistId: $0.id, name: $0.path) }
        return (state.maps + previouslyUsed + lists).filter { map in
            seen.insert(map.destination).inserted &&
            (map.playlistId == nil || playlists.contains { $0.id == map.playlistId })
        }
    }
    func canChange(_ map: KeyMap, on track: Track) -> Bool {
        if state.pending.contains(where: { $0.recording == track.recording && $0.target?.destination == map.destination }) {
            return true
        }
        if map.playlistId == state.source { return state.origin(for: track, removing: state.source) != nil }
        if track.memberships?.contains(where: { $0.playlistId == map.playlistId }) == true {
            return state.maps.contains { $0.destination == map.destination } ||
                state.history.contains { $0.applied && $0.recording == track.recording && $0.target?.destination == map.destination }
        }
        return true
    }
    func returnToQueue(_ track: Track) {
        state.unskip(track)
        saveSort()
        rebuild(keeping: track.recording)
    }
    func saveChanges(_ maps: [KeyMap], for track: Track) {
        guard track.recording == current?.recording, operation != "apply" else { return }
        state.edit(track, changes: maps.filter { canChange($0, on: track) })
        saveSort()
        rebuild(keeping: track.recording, hold: track)
    }
    func toggle(_ map: KeyMap) {
        guard let current, canChange(map, on: current) else { return }
        saveChanges([map], for: current)
    }
    func advance(_ map: KeyMap?) {
        guard page == .sort, panel == nil, operation != "apply", let track = current else { return }
        let next = queue.indices.contains(cursor + 1) ? queue[cursor + 1].recording : nil
        if let map {
            guard map.playlistId != state.source else { return }
            if !state.destinations(for: track).contains(map.destination) {
                state.edit(track, changes: [map])
            }
        } else if !showAll && !state.remaining([track]).isEmpty {
            state.edit(track, changes: [], skip: true)
        }
        saveSort()
        if showAll && next == nil {
            rebuild(keeping: track.recording)
            return
        }
        rebuild(keeping: next, play: true)
    }
    func undo() {
        guard operation != "apply", let recording = state.undo() else { return }
        saveSort()
        query = ""
        rebuild(keeping: recording, play: true, hold: tracks.first { $0.recording == recording })
    }
    func removeDecision(_ id: UUID) {
        state.history.removeAll { $0.id == id && $0.pending }
        state.revisions = nil
        saveSort()
        rebuild(keeping: current?.recording)
    }

    private func handle(_ event: NSEvent) -> Bool {
        guard panel == nil, error == nil, NSApp.keyWindow?.isMainWindow == true,
              NSApp.keyWindow?.attachedSheet == nil,
              !event.modifierFlags.contains(.control), !event.modifierFlags.contains(.option) else { return false }
        if !query.trimmed.isEmpty {
            guard !event.modifierFlags.contains(.command) else { return false }
            return searchKey(event.keyCode)
        }
        guard page == .sort, !(NSApp.keyWindow?.firstResponder is NSTextView) else { return false }
        return shortcut(code: event.keyCode, value: event.charactersIgnoringModifiers?.uppercased() ?? "",
                        flags: event.modifierFlags, repeating: event.isARepeat)
    }

    func shortcut(code: UInt16, value: String, flags: NSEvent.ModifierFlags = [], repeating: Bool = false) -> Bool {
        if flags.contains(.command) {
            guard value == "Z", !flags.contains(.shift) else { return false }
            if !repeating { undo() }
            return true
        }
        switch code {
        case 49: if !repeating { player.toggle() }
        case 123: player.seek(player.position - 10)
        case 124: player.seek(player.position + 10)
        case 125: step(1)
        case 126: step(-1)
        case 51: if !repeating { undo() }
        case 36, 76: if !repeating { advance(nil) }
        default:
            guard let map = state.maps.first(where: { $0.key == value }) else { return false }
            if !repeating {
                if flags.contains(.shift) { toggle(map) } else { advance(map) }
            }
        }
        return true
    }

    func apply() async {
        let assignments = state.assignments
        guard !assignments.isEmpty, !busy else { return }
        panel = nil
        player.pause()
        do {
            let r: Receipt = try await run("apply", Request(assignments: assignments), "Saving to Rekordbox…")
            state.markApplied()
            let url = snapshotURL
            store.async { try? FileManager.default.removeItem(at: url) }
            saveSort()
            backupDir = r.backupDir ?? ""
            note = "Added \(r.added ?? 0) · Removed \(r.removed ?? 0) · \(r.skipped ?? 0) unchanged · \(r.created ?? 0) playlists created"
            await refresh()
        } catch { self.error = error.localizedDescription }
    }
    func create(_ name: String) async {
        panel = nil
        do {
            let result: Receipt = try await run("create", Request(name: name.trimmed), "Creating playlist…")
            backupDir = result.backupDir ?? ""
            note = backupDir.isEmpty ? "Playlist already exists." : "Created \(name.trimmed) in Rekordbox."
            await refresh()
        } catch { self.error = error.localizedDescription }
    }

    func resolve() async {
        guard !busy else { return }
        draft = nil
        let url = sourceURL.trimmed
        do {
            let request = Request(url: url, folder: folder)
            let plan: Plan = try await run("resolve", request, "Reading SoundCloud…", credential: token)
            draft = ImportDraft(plan: plan, sourceURL: url)
        } catch is CancellationError { note = "Import cancelled." }
        catch { self.error = error.localizedDescription }
    }
    func chooseFolder() {
        let picker = NSOpenPanel()
        picker.canChooseFiles = false
        picker.canChooseDirectories = true
        picker.canCreateDirectories = true
        if picker.runModal() == .OK, let url = picker.url {
            Task { await changeFolder(to: url) }
        }
    }
    func changeFolder(to url: URL) async {
        guard !busy else { return }
        folder = url.path
        if draft != nil { await resolve() }
    }
    func resetImport() {
        sourceURL = ""; folder = ""; token = ""; draft = nil
    }
    func startImport(_ reviewed: ImportDraft) async {
        guard draft === reviewed, !busy, !reviewed.plan.playlistName.trimmed.isEmpty else { return }
        await prepare(reviewed.plan, url: reviewed.sourceURL, cues: reviewed.hotCues)
    }
    func prepare(_ reviewed: Plan, url: String, cues: Bool, replacement: String? = nil) async {
        guard !busy else { return }
        navigate(.activity)
        let request = Request(plan: reviewed, hotCues: cues, replacement: replacement, reuseRegistered: true)
        let access = token
        note = ""
        backupDir = ""
        resetImport()
        do {
            let result: Prepared = try await run("prepare", request, "Starting import…", credential: access)
            var destination = reviewed
            destination.entries = []
            let item = ImportJob(url: url, plan: destination, hotCues: cues, features: result.features,
                                 failures: result.failures, exportDir: result.exportDir)
            library.jobs.insert(item, at: 0)
            index?.addDownloads(item.features)
            if !query.trimmed.isEmpty { updateSearch() }
            jobIndex = 0
            saveLibrary()
            if !result.features.isEmpty && result.failures.isEmpty { note = "Ready to add to Rekordbox." }
        } catch {
            sourceURL = url
            folder = reviewed.folder
            if error is CancellationError { note = "Import cancelled. Completed files are still in the destination folder." }
            else { self.error = error.localizedDescription }
        }
    }
    func replace(_ failure: Failure, job: ImportJob) {
        let picker = NSOpenPanel()
        picker.allowedContentTypes = [.audio]
        if picker.runModal() == .OK, let file = picker.url {
            var plan = job.plan
            plan.entries = [failure.entry]
            plan.title = failure.entry.label
            Task { await prepare(plan, url: failure.entry.url, cues: job.hotCues, replacement: file.path) }
        }
    }
    func sync() async {
        guard let job, !busy else { return }
        let request = Request(hotCues: job.hotCues, features: job.features, playlistName: job.plan.playlistName,
                              playlistId: job.plan.playlistId)
        let index = jobIndex
        do {
            let result: Receipt = try await run("sync", request, "Saving tracks to Rekordbox…")
            if let id = result.playlistId { library.jobs[index].plan.playlistId = id }
            library.jobs[index].synced = true
            saveLibrary()
            backupDir = result.backupDir ?? ""
            note = "Saved to \(job.plan.playlistName) · \(result.addedToPlaylist ?? 0) new tracks"
            await refresh()
        } catch { self.error = error.localizedDescription }
    }
}
