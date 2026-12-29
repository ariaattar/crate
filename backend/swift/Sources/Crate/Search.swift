import SwiftUI

struct LibrarySearchField: View {
    @EnvironmentObject var app: Workspace
    @FocusState private var focused: Bool

    var body: some View {
        HStack(spacing: 7) {
            Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
            TextField("Search library", text: $app.query)
                .textFieldStyle(.plain).focused($focused)
                .onExitCommand { app.query = ""; focused = false }
                .accessibilityLabel("Search all playlists and downloads")
            if !app.query.isEmpty {
                Button { app.endSearch() } label: {
                    Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary)
                }.buttonStyle(.plain).help("Clear search  Esc")
            } else if !focused {
                Text("⌘F").font(Design.detail).foregroundStyle(.secondary)
            }
        }.padding(.horizontal, 10).frame(height: 31)
            .background(Color.ink, in: RoundedRectangle(cornerRadius: 8))
            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(focused ? Color.accentColor : Color.hairline,
                                                                     lineWidth: focused ? 1.5 : 1))
            .contentShape(Rectangle())
            .onChange(of: app.focusSearch) {
                if app.focusSearch { focused = true; app.focusSearch = false }
            }
            .onChange(of: app.dismissSearch) { focused = false }
    }
}

struct LibraryResults: View {
    @EnvironmentObject var app: Workspace
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            PageHeading("Search Library") {
                Button { Task { await app.refresh() } } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                }.disabled(app.busy)
                Button("Done") { app.endSearch() }
            }
            HStack {
                Text("All playlists and downloads").font(Design.heading)
                if !app.finding {
                    Text(String(app.hits.count)).font(Design.detail.monospacedDigit()).foregroundStyle(.secondary)
                }
                Spacer()
                if app.usingCache { Label("Cached library", systemImage: "clock").foregroundStyle(.secondary) }
                if !app.state.pending.isEmpty {
                    Button("Review \(app.state.pending.count)") { app.panel = .review }
                        .disabled(app.busy).buttonStyle(.borderedProminent)
                }
            }
            Divider()
            if app.finding || (app.hits.isEmpty && app.operation == "sources") {
                ProgressView("Searching…").frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if app.hits.isEmpty {
                ContentUnavailableView {
                    Label("No matches for “\(app.query)”", systemImage: "magnifyingglass")
                } description: {
                    Text(app.problem ?? "Try a title, artist, playlist, SoundCloud ID, key or BPM. Refresh to include recent changes from Rekordbox.")
                }
            } else {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(spacing: 2) {
                            ForEach(Array(app.hits.enumerated()), id: \.element.id) { i, hit in
                                SearchResultRow(hit: hit, selected: i == app.searchCursor)
                                    .id(hit.id)
                            }
                        }
                    }.onChange(of: app.searchCursor) {
                        if app.hits.indices.contains(app.searchCursor) {
                            proxy.scrollTo(app.hits[app.searchCursor].id)
                        }
                    }
                }
            }
            HStack(spacing: 7) {
                Keycap(value: "↑"); Keycap(value: "↓"); Text("Browse")
                Spacer()
                Keycap(value: "↵"); Text("Open result")
                Spacer()
                Keycap(value: "Esc"); Text("Back")
            }.font(Design.detail).foregroundStyle(.secondary)
        }.padding(Design.inset)
    }
}

private struct SearchResultRow: View {
    @EnvironmentObject var app: Workspace
    let hit: SearchHit
    let selected: Bool
    var body: some View {
        HStack(spacing: 12) {
            Button { app.openHit(hit) } label: {
                HStack(spacing: 13) {
                    Artwork(track: hit.track, size: 52)
                    VStack(alignment: .leading, spacing: 4) {
                        Text(hit.track.title).font(Design.heading).lineLimit(1)
                        Text(hit.track.byline).font(Design.row).foregroundStyle(.secondary).lineLimit(1)
                        HStack(spacing: 5) {
                            if !hit.pending.isEmpty || !hit.removals.isEmpty {
                                Image(systemName: "clock").foregroundStyle(Color.coral)
                            }
                            Text(hit.location).foregroundStyle(.secondary).lineLimit(2)
                        }.font(Design.detail)
                    }
                    Spacer(minLength: 0)
                    Text(hit.track.key).font(Design.row)
                    Text(hit.track.tempo + " BPM").font(Design.detail.monospacedDigit())
                        .foregroundStyle(.secondary).frame(width: 76, alignment: .trailing)
                }.contentShape(Rectangle())
            }.buttonStyle(.plain).help(hit.location)
            if !hit.playlists.isEmpty {
                Menu("Open in") {
                    ForEach(hit.playlists) { playlist in
                        Button(playlist.path + (hit.pending.contains(playlist.path) ? " (pending)" : "")) {
                            app.openHit(hit, playlist: playlist)
                        }
                    }
                }.menuStyle(.borderlessButton).fixedSize()
            }
            Button { app.reveal(hit.track) } label: {
                Image(systemName: "folder").frame(width: 24, height: 28)
            }.buttonStyle(.borderless).help("Show in Finder\n" + hit.track.path)
        }.padding(12).background(selected ? Color.coral.opacity(0.09) : .clear, in: RoundedRectangle(cornerRadius: 10))
    }
}
