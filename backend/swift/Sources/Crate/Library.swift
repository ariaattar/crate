import SwiftUI

struct ImportView: View {
    @EnvironmentObject var app: Workspace
    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            PageHeading("New Import") {
                if app.draft != nil { Button("Back") { app.draft = nil } }
            }
            if let draft = app.draft {
                ReviewImport(draft: draft).id(ObjectIdentifier(draft))
            } else if app.cancellable {
                JobProgress()
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 22) {
                        Label("SoundCloud", systemImage: "cloud.fill").font(Design.title)
                        HStack {
                            TextField("Paste a track, playlist, or Likes URL", text: $app.sourceURL)
                                .textFieldStyle(.roundedBorder).onSubmit { if ready { Task { await app.resolve() } } }
                            Button("My Likes") { app.sourceURL = app.likesURL }.disabled(app.likesURL.isEmpty)
                        }
                        Divider()
                        HStack {
                            Label("Save to", systemImage: "folder")
                            Spacer()
                            Text(app.folder.isEmpty ? "Previous location or default folder" : app.folder)
                                .foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                            Button("Choose…") { app.chooseFolder() }
                        }
                        DisclosureGroup("SoundCloud access token (optional)") {
                            VStack(alignment: .leading) {
                                SecureField("OAuth access token", text: $app.token)
                                Text("Used for this import only. Downloads must be enabled by the creator.")
                                    .font(.callout).foregroundStyle(.secondary)
                            }.padding(.top, 8)
                        }
                        HStack {
                            Spacer()
                            Button("Review Import") { Task { await app.resolve() } }
                                .buttonStyle(.borderedProminent).disabled(!ready)
                        }
                    }.padding(26).background(Color.ink, in: RoundedRectangle(cornerRadius: 17))
                }
            }
            Spacer(minLength: 0)
        }.controlSize(.large).padding(Design.inset)
    }
    var ready: Bool { !app.sourceURL.trimmed.isEmpty && !app.busy }
}

struct ReviewImport: View {
    @EnvironmentObject var app: Workspace
    @ObservedObject var draft: ImportDraft
    private var plan: Plan { draft.plan }
    var reused: Int { plan.entries.filter { $0.existing == true }.count }
    var body: some View {
        VStack(alignment: .leading, spacing: 15) {
            Text(plan.title).font(Design.title).lineLimit(1)
            Text("\(plan.entries.count) tracks   ·   \(plan.entries.count - reused) new   ·   \(reused) available locally")
                .foregroundStyle(.secondary)
            HStack {
                Image(systemName: "folder")
                Text(plan.folder).lineLimit(1).truncationMode(.middle)
                Spacer()
                Button("Change…") { app.chooseFolder() }
            }
            HStack {
                Text("Rekordbox playlist")
                Menu {
                    Button("New Playlist…") { draft.plan.playlistId = ""; draft.plan.playlistName = "" }
                    Divider()
                    ForEach(app.playlists) { list in
                        Button(list.path) { draft.plan.playlistId = list.id; draft.plan.playlistName = list.name }
                    }
                } label: { Text(plan.playlistId.isEmpty ? "New Playlist" : plan.playlistName) }.frame(width: 200)
                if plan.playlistId.isEmpty { TextField("Playlist name", text: $draft.plan.playlistName) }
                Spacer()
            }
            HStack(spacing: 10) {
                Image(systemName: "waveform").foregroundStyle(Color.coral)
                VStack(alignment: .leading, spacing: 3) {
                    Text("Camelot key and beat grid").fontWeight(.medium)
                    Text("Always analyzed. Cover art is added when available.").foregroundStyle(.secondary).font(.callout)
                }
                Spacer()
                Toggle("Add hot cues", isOn: $draft.hotCues).toggleStyle(.switch)
                    .help("Fill empty slots A–E for this import only. Existing cues stay intact.")
            }.padding(15).background(Color.ink, in: RoundedRectangle(cornerRadius: 11))
            if draft.hotCues {
                Text("This import will fill empty A–E slots only. Existing cues are preserved.").font(.callout)
            }
            ScrollView {
                LazyVStack(spacing: 0) {
                    ForEach(Array(plan.entries.enumerated()), id: \.offset) { i, entry in
                        HStack {
                            Text(String(i+1)).frame(width: 30).foregroundStyle(.secondary)
                            Text(entry.label).lineLimit(1)
                            Spacer()
                            Text(entry.existing == true ? "Reuse local file" : entry.downloadable == false ? "Unavailable" : "New")
                                .foregroundStyle(.secondary)
                        }.padding(.vertical, 9)
                        Divider()
                    }
                }
            }
            HStack {
                Text("You’ll review the results before saving to Rekordbox.").font(.callout).foregroundStyle(.secondary)
                Spacer()
                Button("Start Import") {
                    Task { await app.startImport(draft) }
                }.buttonStyle(.borderedProminent).disabled(app.busy || plan.playlistName.trimmed.isEmpty)
            }
        }
    }
}
struct JobProgress: View {
    @EnvironmentObject var app: Workspace
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text(app.status).fontWeight(.medium).lineLimit(2)
                Spacer(minLength: 12)
                if app.cancellable { Button("Cancel") { app.cancel() } }
            }
            ProgressView(value: app.fraction).progressViewStyle(.linear)
        }.padding(20).background(Color.ink, in: RoundedRectangle(cornerRadius: 14))
    }
}
struct Activity: View {
    @EnvironmentObject var app: Workspace
    @State private var confirm = false
    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            PageHeading("Activity") {
                if !app.library.jobs.isEmpty {
                    Picker("Import", selection: $app.jobIndex) {
                        ForEach(Array(app.library.jobs.enumerated()), id: \.element.id) { i, job in
                            Text(job.plan.title + " · " + job.date.formatted(date: .abbreviated, time: .shortened)).tag(i)
                        }
                    }.labelsHidden().frame(maxWidth: 350).disabled(app.busy)
                }
            }
            if app.busy { JobProgress() }
            if let job = app.job, !app.cancellable {
                Text(job.plan.title).font(Design.title).lineLimit(1)
                Text("\(job.features.count) ready   ·   \(job.failures.count) unavailable   ·   Hot cues \(job.hotCues ? "on" : "off")")
                    .foregroundStyle(.secondary)
                HStack {
                    if !job.exportDir.isEmpty {
                        Button("Show Export Files") { NSWorkspace.shared.open(URL(fileURLWithPath: job.exportDir)) }
                    }
                    Spacer()
                    if job.synced {
                        Label("Saved to Rekordbox", systemImage: "checkmark.circle.fill").foregroundStyle(.green)
                        if let list = app.playlists.first(where: {
                            job.plan.playlistId.isEmpty ? $0.path == job.plan.playlistName : $0.id == job.plan.playlistId
                        }) {
                            Button("Quick Sort") {
                                app.navigate(.sort)
                                Task { await app.load(list.id) }
                            }.buttonStyle(.borderedProminent).disabled(app.busy)
                        }
                    }
                    else if !job.features.isEmpty {
                        Button("Save to Rekordbox…") { confirm = true }
                            .buttonStyle(.borderedProminent).disabled(app.busy)
                    }
                }.controlSize(.large)
                ScrollView {
                    LazyVStack(spacing: 0) {
                        ForEach(Array(job.failures.enumerated()), id: \.offset) { _, failure in
                            HStack {
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(failure.entry.label).lineLimit(1)
                                    Text(failure.message).font(.caption).foregroundStyle(.secondary).lineLimit(3).textSelection(.enabled)
                                }
                                Spacer()
                                Button("Choose Local File…") { app.replace(failure, job: job) }
                                    .disabled(app.busy || failure.entry.id == nil)
                            }.padding(.vertical, 10)
                            Divider()
                        }
                        FeatureList(items: job.features)
                    }
                }
                .confirmationDialog("Save \(job.features.count) tracks to “\(job.plan.playlistName)”?", isPresented: $confirm,
                                    titleVisibility: .visible) {
                    Button("Save to Rekordbox") { Task { await app.sync() } }
                } message: {
                    Text("Close Rekordbox first. Crate will back up your library. " +
                         (job.hotCues ? "Only empty hot cue slots will be filled." : "No cues will be added."))
                }
            } else if !app.busy {
                ContentUnavailableView("No imports yet", systemImage: "arrow.down.circle",
                                       description: Text("Your imports and files that need attention will appear here."))
                Button("New Import") { app.navigate(.add) }.buttonStyle(.borderedProminent)
            }
            Spacer(minLength: 0)
        }.padding(Design.inset)
    }
}
struct Downloads: View {
    @EnvironmentObject var app: Workspace
    @State private var search = ""
    var body: some View {
        let filtered = app.downloads.filter { search.trimmed.isEmpty ||
            ($0.title + " " + $0.artist + " " + $0.camelotKey).localizedCaseInsensitiveContains(search.trimmed) }
        VStack(alignment: .leading, spacing: 15) {
            PageHeading("Downloads") {
                TextField("Search tracks, artists or keys", text: $search)
                    .textFieldStyle(.roundedBorder).frame(width: 245)
            }
            Text("\(filtered.count) tracks").foregroundStyle(.secondary)
            ScrollView {
                LazyVStack(spacing: 0) { FeatureList(items: filtered) }
            }
        }.padding(Design.inset)
    }
}
struct FeatureList: View {
    @EnvironmentObject var app: Workspace
    let items: [Feature]
    var body: some View {
        ForEach(items, id: \.path) { f in
            Button {
                app.selectedFeature = f
                app.panel = .track
                app.player.load(f.track, autoplay: false)
            } label: {
                TrackLine(track: f.track).padding(.vertical, 9).contentShape(Rectangle())
            }.buttonStyle(.plain)
            Divider()
        }
    }
}
struct Inspector: View {
    @EnvironmentObject var app: Workspace
    let feature: Feature
    var body: some View {
        VStack(alignment: .leading, spacing: 19) {
            HStack(spacing: 19) {
                Artwork(track: feature.track, size: 112)
                VStack(alignment: .leading, spacing: 6) {
                    Text(feature.title).font(Design.title).lineLimit(2)
                    Text(feature.track.byline).foregroundStyle(.secondary)
                    Text("\(feature.track.key)   ·   \(feature.musicalKey)   ·   \(feature.track.tempo) BPM")
                        .fontWeight(.semibold)
                    if feature.bpm > 0 {
                        Text("Estimated downbeat at \(feature.firstDownbeatSec, specifier: "%.3f")s").font(.callout)
                    }
                }
            }
            Transport(player: app.player, feature: feature)
            HStack {
                ForEach(feature.cueHints.filter { $0.hotcueSlot != nil }, id: \.hotcueSlot) { cue in
                    Button(cue.name) { app.player.seek(cue.seconds) }
                }
            }
            HStack {
                Button("Show in Finder") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: feature.path)]) }
                Spacer()
                Button("Done") { app.panel = nil }.keyboardShortcut(.defaultAction)
            }
        }.padding(28).frame(width: 650).controlSize(.large)
    }
}
