import SwiftUI

struct BindingsEditor: View {
    @EnvironmentObject var app: Workspace
    @State var draft: [KeyMap]
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Playlist Keys").font(Design.title)
            Text("Press a key to file the playing track and advance. New playlists are created when you save your choices to Rekordbox.")
                .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            ScrollView {
                VStack(spacing: 10) {
                    ForEach($draft) { $map in
                        HStack {
                            Picker("Key", selection: $map.key) {
                                ForEach(KeyMap.available, id: \.self) { key in Text(key).tag(key) }
                            }.labelsHidden().frame(width: 62)
                            Menu {
                                Button("New Playlist…") { map.playlistId = nil; map.name = "" }
                                Divider()
                                ForEach(app.playlists.filter { $0.id != app.state.source }) { list in
                                    Button(list.path) { map.playlistId = list.id; map.name = list.name }
                                }
                            } label: { Text(map.playlistId == nil ? "New Playlist" : map.name) }
                                .frame(width: 175)
                            if map.playlistId == nil {
                                TextField("Playlist name", text: $map.name)
                            } else {
                                Text(app.playlists.first { $0.id == map.playlistId }?.path ?? "Choose a playlist")
                                    .foregroundStyle(.secondary).lineLimit(1).frame(maxWidth: .infinity, alignment: .leading)
                            }
                            Button { draft.removeAll { $0.id == map.id } } label: { Image(systemName: "minus.circle") }
                                .buttonStyle(.borderless)
                        }
                    }
                }.padding(2)
            }.frame(height: min(300, max(100, CGFloat(draft.count)*48)))
            Button {
                if let key = KeyMap.available.first(where: { k in !draft.contains { $0.key == k } }) {
                    draft.append(KeyMap(key: key, name: ""))
                }
            } label: { Label("Add Key", systemImage: "plus") }.disabled(draft.count >= KeyMap.available.count)
            if !KeyMap.valid(draft) { Text("Choose a unique key and enter a playlist name for each row.").foregroundStyle(.secondary) }
            Divider()
            HStack {
                Spacer()
                Button("Cancel") { app.panel = nil }.keyboardShortcut(.cancelAction)
                Button("Save Keys") {
                    app.state.maps = draft.map { var m = $0; m.name = m.name.trimmed; return m }
                    app.state.reconcile(app.playlists, tracks: app.tracks)
                    app.saveSort()
                    app.rebuild(keeping: app.current?.recording)
                    app.panel = nil
                }.keyboardShortcut(.defaultAction).disabled(!KeyMap.valid(draft))
            }
        }.padding(26).frame(width: 590).controlSize(.large)
    }
}

struct NewPlaylist: View {
    @EnvironmentObject var app: Workspace
    @State private var name = ""
    var body: some View {
        VStack(alignment: .leading, spacing: 15) {
            Text("New Playlist").font(Design.title)
            TextField("Playlist name", text: $name)
            Text("Close Rekordbox first. Crate backs up your library before creating an empty playlist.")
                .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            HStack {
                Spacer()
                Button("Cancel") { app.panel = nil }.keyboardShortcut(.cancelAction)
                Button("Create Playlist") { Task { await app.create(name) } }.keyboardShortcut(.defaultAction)
                    .disabled(app.busy || name.trimmed.isEmpty || name.count > 255)
            }
        }.padding(26).frame(width: 420).controlSize(.large)
    }
}
struct BatchReview: View {
    @EnvironmentObject var app: Workspace
    var body: some View {
        VStack(alignment: .leading, spacing: 13) {
            Text("Review \(app.state.pending.count) choices").font(Design.title)
            Text("Close Rekordbox before saving. Crate backs up the library first. Removing a playlist entry keeps the track, its cues and its other playlists intact.")
                .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            List(app.state.pending) { decision in
                HStack {
                    Text(decision.title).lineLimit(1)
                    Spacer()
                    Text(decision.remove == true ? "Remove from" : "Add to")
                        .foregroundStyle(decision.remove == true ? Color.orange : .secondary)
                    Text(decision.target?.name ?? "").fontWeight(.medium).frame(width: 148, alignment: .leading)
                    Button { app.removeDecision(decision.id) } label: { Image(systemName: "xmark.circle") }
                        .buttonStyle(.plain).help("Discard this change")
                }.padding(.vertical, 4)
            }.frame(height: 290)
            HStack {
                Spacer()
                Button("Back") { app.panel = nil }.keyboardShortcut(.cancelAction)
                Button("Save to Rekordbox") { Task { await app.apply() } }.keyboardShortcut(.defaultAction)
                    .disabled(app.state.pending.isEmpty || app.busy)
            }
        }.padding(26).frame(width: 610).controlSize(.large)
    }
}

struct MembershipEditor: View {
    @EnvironmentObject var app: Workspace
    let track: Track
    let choices: [KeyMap]
    let original: Set<String>
    @State private var changes = Set<String>()

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Edit Playlists").font(Design.title)
            TrackLine(track: track)
            Text("Select as many playlists as you like. Uncheck a destination to remove the track from it. Review changes before saving to Rekordbox.")
                .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            List(choices, id: \.destination) { map in
                let enabled = app.canChange(map, on: track)
                let checked = original.contains(map.destination) != changes.contains(map.destination)
                HStack {
                    Toggle(isOn: Binding(get: { checked }, set: { _ in
                        if !changes.insert(map.destination).inserted { changes.remove(map.destination) }
                    })) {
                        Text(app.playlists.first { $0.id == map.playlistId }?.path ?? map.name)
                            .lineLimit(1).font(Design.row)
                    }.toggleStyle(.checkbox).disabled(!enabled)
                    Spacer()
                    if !enabled { Label("Source", systemImage: "lock").foregroundStyle(.secondary) }
                    else if changes.contains(map.destination) {
                        Text(checked ? "Add" : "Remove").foregroundStyle(checked ? Color.accentColor : .orange)
                    } else if let shortcut = app.state.maps.first(where: { $0.destination == map.destination }) {
                        Keycap(value: shortcut.key)
                    }
                }.frame(height: 29)
            }.frame(height: min(300, max(110, CGFloat(choices.count) * 40)))
            HStack {
                if !app.state.skipped(track).isEmpty {
                    Button("Undo Skip") {
                        app.returnToQueue(track)
                        app.panel = nil
                    }.disabled(!changes.isEmpty)
                }
                Spacer()
                Button("Cancel") { app.panel = nil }.keyboardShortcut(.cancelAction)
                Button("Done") {
                    app.saveChanges(choices.filter { changes.contains($0.destination) }, for: track)
                    app.panel = nil
                }.keyboardShortcut(.defaultAction).disabled(app.busy)
            }.controlSize(.large)
        }.padding(24).frame(width: 550)
    }
}
