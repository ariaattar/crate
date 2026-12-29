import SwiftUI

struct Sorting: View {
    @EnvironmentObject var app: Workspace
    @FocusState private var searching: Bool
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            PageHeading("Quick Sort") {
                if app.showAll {
                    TextField("Search title or artist", text: $app.query)
                        .textFieldStyle(.roundedBorder).frame(width: 180).focused($searching)
                        .onChange(of: app.query) { app.rebuild(keeping: app.current?.recording) }
                        .onSubmit { searching = false }
                        .onExitCommand { app.query = ""; searching = false }
                }
                Button { app.undo() } label: { Label("Undo", systemImage: "arrow.uturn.backward") }
                    .disabled(!app.state.canUndo || app.operation == "apply").help("Undo last choice  ⌘Z")
                Button { app.panel = .review } label: {
                    Label(app.state.pending.isEmpty ? "Review" : "Review \(app.state.pending.count)", systemImage: "tray.full")
                }.buttonStyle(.borderedProminent).disabled(app.state.pending.isEmpty || app.busy)
            }.padding(.bottom, 18)
            if app.tracks.isEmpty {
                Spacer()
                if app.busy {
                    ProgressView(app.status).frame(maxWidth: .infinity)
                } else {
                    ContentUnavailableView {
                        Label(app.problem != nil ? "Library unavailable" : app.source == nil ? "Choose a playlist" : "Empty playlist",
                              systemImage: "music.note.list")
                    } description: {
                        Text(app.problem ?? "Import your SoundCloud Likes into Rekordbox or select a playlist from the sidebar.")
                            .lineLimit(4)
                    } actions: {
                        Button("Refresh") { Task { await app.refresh() } }
                        Button("New Import") { app.navigate(.add) }.buttonStyle(.borderedProminent)
                    }
                }
                Spacer()
            } else {
                HStack(spacing: 10) {
                    Menu {
                        ForEach(app.playlists) { list in
                            Button(list.path) { Task { await app.load(list.id) } }
                        }
                    } label: {
                        HStack(spacing: 7) {
                            Image(systemName: "music.note.list")
                            Text(app.source?.name ?? "Playlist").fontWeight(.semibold).lineLimit(1)
                            Image(systemName: "chevron.down").font(.caption)
                        }
                    }.menuStyle(.borderlessButton).menuIndicator(.hidden).frame(maxWidth: 250, alignment: .leading).disabled(app.busy)
                    Spacer()
                    Picker("Show", selection: Binding(get: { app.showAll }, set: app.browse)) {
                        Text("Unsorted  \(app.unsortedCount)").tag(false)
                        Text("All Tracks  \(app.tracks.count)").tag(true)
                    }.pickerStyle(.segmented).labelsHidden().fixedSize()
                    Text("\(app.tracks.count - app.unsortedCount) of \(app.tracks.count)")
                        .font(.callout.monospacedDigit()).foregroundStyle(.secondary)
                    ProgressView(value: Double(app.tracks.count - app.unsortedCount), total: Double(app.tracks.count))
                        .frame(width: 66)
                }.padding(.bottom, 22)
                if let track = app.current {
                    NowPlaying(track: track)
                    KeyOptions(track: track)
                }
                if app.current != nil || app.showAll {
                    PlaylistRows(searching: $searching)
                } else {
                    ContentUnavailableView {
                        Label("Playlist sorted", systemImage: "checkmark.circle.fill")
                    } description: {
                        Text(app.state.pending.isEmpty ? "Your queue is clear." : "Review your choices to save them in Rekordbox.")
                    } actions: {
                        Button("View All Tracks") { app.browse(true) }
                        if !app.state.pending.isEmpty {
                            Button("Review Choices") { app.panel = .review }.buttonStyle(.borderedProminent).disabled(app.busy)
                        }
                    }
                }
            }
        }.padding(.top, Design.inset).padding(.horizontal, Design.inset).padding(.bottom, 14)
    }
}

struct NowPlaying: View {
    @EnvironmentObject var app: Workspace
    let track: Track
    var body: some View {
        HStack(spacing: 25) {
            Artwork(track: track, size: 182)
            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 8) {
                    Text(track.key).fontWeight(.bold).foregroundStyle(Color.coral)
                        .padding(.horizontal, 7).padding(.vertical, 3)
                        .background(Color.coral.opacity(0.11), in: RoundedRectangle(cornerRadius: 5))
                    Text(track.tempo + " BPM").foregroundStyle(.secondary).fontWeight(.medium)
                    Spacer()
                    Menu {
                        ForEach([0,15,30,60,90], id: \.self) { s in
                            Button("Start at \(timeLabel(Double(s)))") { app.auditionStart = Double(s) }
                        }
                    } label: { Label("Start at \(timeLabel(app.auditionStart))", systemImage: "timer") }
                        .menuStyle(.borderlessButton).fixedSize().foregroundStyle(.secondary)
                }.font(.system(size: 12, weight: .medium))
                VStack(alignment: .leading, spacing: 3) {
                    Text(track.title).font(Design.title)
                        .lineLimit(2).help(track.title)
                    Text(track.byline).font(.system(size: 15)).foregroundStyle(.secondary).lineLimit(1)
                }
                Spacer(minLength: 2)
                Transport(player: app.player)
            }
        }.frame(height: 192)
    }
}
struct KeyOptions: View {
    @EnvironmentObject var app: Workspace
    let track: Track
    private var selected: Set<String> { app.state.destinations(for: track) }

    var body: some View {
        let next = app.showAll || app.state.remaining([track]).isEmpty
        let memberships = selected
        let names = app.options.filter { memberships.contains($0.destination) && $0.destination != app.state.source }
            .map(\.name).joined(separator: ", ")
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 12) {
                Text("Playlists").font(Design.heading)
                Text(names.isEmpty ? "Shift + key to select multiple" : names)
                    .font(Design.detail).foregroundStyle(.secondary).lineLimit(1).help(names)
                Spacer(minLength: 0)
                Button { app.panel = .memberships } label: { Label("Edit Playlists", systemImage: "checklist") }
                    .help("Choose or change several playlists")
                Button { app.panel = .bindings } label: { Label("Edit Keys", systemImage: "keyboard") }
                    .help("Edit playlist keys  ⌘K")
            }.buttonStyle(.borderless)
            HStack(alignment: .top, spacing: 10) {
                GeometryReader { geo in
                    let columns = Design.keyColumns(count: app.state.maps.count, width: geo.size.width)
                    ScrollView(.vertical) {
                        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 8), count: columns), spacing: 8) {
                            ForEach(app.state.maps) { map in
                                keyButton(map, active: memberships.contains(map.destination))
                            }
                        }
                    }.scrollBounceBehavior(.basedOnSize)
                }
                Button { app.advance(nil) } label: {
                    HStack(spacing: 8) {
                        Keycap(value: "↵")
                        Text(next ? "Next" : "Skip").font(Design.row)
                    }.frame(width: 94, height: 46)
                        .background(Color.ink, in: RoundedRectangle(cornerRadius: 9))
                }.buttonStyle(.plain).help(next ? "Next track  Return" : "Skip track  Return")
                    .disabled(app.showAll && app.cursor + 1 == app.queue.count)
            }.frame(height: app.state.maps.count > 4 ? 100 : 46).disabled(app.operation == "apply")
        }.padding(.vertical, 20)
    }

    private func keyButton(_ map: KeyMap, active: Bool) -> some View {
        Button {
            if NSEvent.modifierFlags.contains(.shift) { app.toggle(map) } else { app.advance(map) }
        } label: {
            HStack(spacing: 8) {
                Keycap(value: map.key)
                    .overlay(alignment: .bottomTrailing) {
                        if active {
                            Image(systemName: "checkmark.circle.fill").font(.system(size: 12, weight: .bold))
                                .symbolRenderingMode(.palette).foregroundStyle(.white, Color.coral)
                                .offset(x: 4, y: 3)
                        }
                    }
                Text(map.name).font(Design.row).lineLimit(1)
                Spacer(minLength: 0)
            }.padding(.horizontal, 10).frame(maxWidth: .infinity).frame(height: 46)
                .background(active ? Color.coral.opacity(0.09) : Color.ink, in: RoundedRectangle(cornerRadius: 9))
                .overlay(RoundedRectangle(cornerRadius: 9).strokeBorder(active ? Color.coral.opacity(0.48) : Color.hairline))
                .contentShape(Rectangle())
        }.buttonStyle(.plain).disabled(map.playlistId == app.state.source)
            .accessibilityValue(active ? "Selected" : "Not selected")
            .help(map.playlistId == app.state.source ? "Current playlist. Use Edit Playlists to move a filed track." :
                    "\(map.name)  ·  \(map.key) to add and advance, Shift + \(map.key) to toggle")
    }
}

struct PlaylistRows: View {
    @EnvironmentObject var app: Workspace
    var searching: FocusState<Bool>.Binding

    // Build the row labels once per update. A long queue must not rescan the
    // entire decision history for each visible row.
    private var labels: [String: String] {
        guard app.showAll else { return [:] }
        let edits = Dictionary(grouping: app.state.pending, by: \.recording)
        let skipped = Set(app.state.history.lazy.filter {
            $0.target == nil && $0.source == app.state.source
        }.map(\.recording))
        let mapped = Set((app.state.maps + app.state.history.compactMap(\.target)).map(\.destination))
        let named = Dictionary(uniqueKeysWithValues: app.options.compactMap { map -> (String, String)? in
            guard map.destination != app.state.source, mapped.contains(map.destination) else { return nil }
            return (map.destination, map.name)
        })
        var result: [String: String] = [:]
        for track in app.queue {
            var ids = Set((track.memberships ?? []).map(\.playlistId))
            for edit in edits[track.recording] ?? [] {
                guard let key = edit.target?.destination else { continue }
                if edit.remove == true { ids.remove(key) } else { ids.insert(key) }
            }
            let names = ids.compactMap { named[$0] }.sorted()
            if !names.isEmpty { result[track.recording] = names.joined(separator: ", ") }
            else if skipped.contains(track.recording) { result[track.recording] = "Skipped" }
        }
        return result
    }
    var body: some View {
        let summaries = labels
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text(app.showAll ? "All Tracks" : "Queue").font(Design.heading)
                Text(app.queue.isEmpty ? "0" : "\(app.cursor + 1) / \(app.queue.count)")
                    .font(Design.detail.monospacedDigit()).foregroundStyle(.secondary)
                Spacer()
            }.frame(height: 26).padding(.bottom, 8)
            Divider()
            if app.queue.isEmpty {
                ContentUnavailableView.search(text: app.query)
            } else {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(spacing: 0) {
                            ForEach(Array(app.queue.enumerated()), id: \.element.recording) { index, track in
                                let active = app.cursor == index
                                HStack(spacing: 10) {
                                    Group {
                                        if active { Image(systemName: "waveform").foregroundStyle(Color.coral) }
                                        else { Text(String(index + 1)).foregroundStyle(.secondary) }
                                    }.font(Design.detail.monospacedDigit()).frame(width: 28)
                                    TrackLine(track: track, summary: summaries[track.recording])
                                    Button {
                                        searching.wrappedValue = false
                                        if !active { app.select(index) }
                                        app.panel = .memberships
                                    } label: { Image(systemName: "checklist").frame(width: 24, height: 30) }
                                        .buttonStyle(.borderless).help("Edit playlists for " + track.title)
                                }.padding(.vertical, 7).padding(.horizontal, 6)
                                    .background(active ? Color.coral.opacity(0.08) : Color.clear, in: RoundedRectangle(cornerRadius: 7))
                                    .contentShape(Rectangle())
                                    .onTapGesture { searching.wrappedValue = false; app.select(index) }
                                    .accessibilityAddTraits(.isButton)
                                    .accessibilityAction { app.select(index) }
                                    .id(track.recording)
                                Divider()
                            }
                        }
                    }.onChange(of: app.current?.recording, initial: true) { _, id in
                        if let id { proxy.scrollTo(id) }
                    }
                }
            }
            HStack(spacing: 6) {
                Keycap(value: "↑"); Keycap(value: "↓"); Text("Browse")
                Spacer()
                Keycap(value: "Space"); Text("Play / pause")
                Spacer()
                Keycap(value: "←"); Keycap(value: "→"); Text("Seek 10s")
                Spacer()
                Keycap(value: "⇧"); Text("+ key to toggle playlist")
            }.font(Design.detail).foregroundStyle(.secondary).padding(.top, 10)
        }
    }
}
struct TrackLine: View {
    let track: Track
    var summary: String?
    var body: some View {
        HStack(spacing: 14) {
            Artwork(track: track, size: 38)
            VStack(alignment: .leading, spacing: 2) {
                Text(track.title).font(Design.row).lineLimit(1)
                Text(track.byline).foregroundStyle(.secondary).font(Design.detail).lineLimit(1)
            }
            Spacer()
            if let summary {
                Text(summary).font(Design.detail).lineLimit(1).truncationMode(.tail)
                    .foregroundStyle(.secondary).frame(maxWidth: 142, alignment: .trailing)
                    .help(summary)
            }
            Text(track.key).fontWeight(.semibold).frame(width: 37)
            Text(track.tempo + " BPM").frame(width: 85, alignment: .trailing)
            Text(timeLabel(track.durationSec)).frame(width: 48, alignment: .trailing)
        }.monospacedDigit().foregroundStyle(.primary, .secondary)
    }
}
