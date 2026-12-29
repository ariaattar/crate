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
    @Published var query = ""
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

    func refresh() async {
        guard !busy else { return }
        do {
            let info: Sources = try await run("sources", Request(), "Reading Rekordbox…")
            playlists = info.playlists
            catalog = info.catalog
            likesURL = info.likesUrl
            running = info.running
            problem = info.warning
            if !playlists.contains(where: { $0.id == state.source }) {
                let preferred = playlists.first { $0.id == info.preferredId }
                let likes = playlists.first { $0.name.localizedCaseInsensitiveContains("likes") }
                state.source = (preferred ?? likes ?? playlists.first)?.id ?? ""
            }
            if !state.source.isEmpty { await load(state.source) }
            else { tracks = []; queue = [] }
        } catch { problem = error.localizedDescription }
    }

    func load(_ id: String) async {
        guard !busy else { return }
        let same = id == state.source && !tracks.isEmpty
        let keep = same ? current?.recording : nil
        player.clear()
        tracks = []
        queue = []
        state.source = id
        if !same { query = "" }
        saveSort()
        do {
            let response: Tracks = try await run("tracks", Request(id: id), "Loading tracks…")
            setTracks(response.tracks, keeping: keep)
            problem = nil
        } catch { problem = error.localizedDescription }
    }

    func setTracks(_ rows: [Track], keeping recording: String? = nil) {
        var seen = Set<String>()
        tracks = rows.filter { seen.insert($0.recording).inserted }
        state.reconcile(playlists, tracks: tracks)
        let isDestination = state.maps.contains { $0.playlistId == state.source }
        if recording == nil { showAll = isDestination || state.remaining(tracks).isEmpty }
        rebuild(keeping: recording)
        saveSort()
    }

    func navigate(_ newPage: Page) {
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
        let remaining = state.remaining(tracks)
        unsortedCount = remaining.count
        let search = query.trimmed
        if showAll {
            queue = search.isEmpty ? tracks : tracks.filter {
                $0.title.localizedCaseInsensitiveContains(search) || $0.artist.localizedCaseInsensitiveContains(search)
            }
        } else if let hold {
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
        guard panel == nil, error == nil, page == .sort, NSApp.keyWindow?.isMainWindow == true,
              NSApp.keyWindow?.attachedSheet == nil, !(NSApp.keyWindow?.firstResponder is NSTextView),
              !event.modifierFlags.contains(.control), !event.modifierFlags.contains(.option) else { return false }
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
