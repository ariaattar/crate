import SwiftUI

@main struct CrateApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @StateObject private var app = Workspace()
    var body: some Scene {
        Window("Crate", id: "main") {
            MainWindow()
                .environmentObject(app)
                .frame(minWidth: 950, minHeight: 675)
                .tint(.coral)
                .onAppear {
                    delegate.workspace = app
                    NSApp.activate(ignoringOtherApps: true)
                }
                .task { await app.bootstrap() }
        }
        .windowStyle(.hiddenTitleBar)
        .defaultSize(width: 1190, height: 810)
        .commands {
            CommandGroup(replacing: .newItem) {
                Button("New Import") { app.navigate(.add) }.keyboardShortcut("n")
                Button("New Playlist…") { app.panel = .playlist }
                    .keyboardShortcut("n", modifiers: [.command, .shift]).disabled(app.busy)
            }
            CommandMenu("Library") {
                Button("Search Library") { app.focusSearch = true }.keyboardShortcut("f")
                    .disabled(app.panel != nil)
                Button("Quick Sort") { app.navigate(.sort) }.keyboardShortcut("1")
                Button("Downloads") { app.navigate(.downloads) }.keyboardShortcut("2")
                Button("Edit Key Bindings…") { app.panel = .bindings }.keyboardShortcut("k")
                Button("Refresh Playlists") { Task { await app.refresh() } }
                    .keyboardShortcut("r").disabled(app.busy)
            }
        }
    }
}

@MainActor final class AppDelegate: NSObject, NSApplicationDelegate {
    weak var workspace: Workspace?
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        if let window = NSApp.windows.first {
            window.isMovableByWindowBackground = false
            window.titleVisibility = .hidden
            window.makeKeyAndOrderFront(nil)
        }
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if let workspace, ["sync","apply","create"].contains(workspace.operation) {
            workspace.error = "Wait for the Rekordbox write to finish before quitting."
            return .terminateCancel
        }
        workspace?.cancel()
        workspace?.flush()
        return .terminateNow
    }
}

extension Color {
    static let coral = Color(red: 0.93, green: 0.225, blue: 0.275)
    static let panel = Color(nsColor: .textBackgroundColor)
    static let ink = Color.primary.opacity(0.055)
    static let hairline = Color.primary.opacity(0.10)
}
struct MainWindow: View {
    @EnvironmentObject var app: Workspace
    var body: some View {
        HStack(spacing: 0) {
            Sidebar().frame(width: 224)
            Divider()
            VStack(spacing: 0) {
                if !app.note.isEmpty {
                    HStack {
                        Text(app.note).lineLimit(2)
                        Spacer()
                        if !app.backupDir.isEmpty {
                            Button("Show Backup") { NSWorkspace.shared.open(URL(fileURLWithPath: app.backupDir)) }
                        }
                        Button { app.note = ""; app.backupDir = "" } label: { Image(systemName: "xmark") }.buttonStyle(.plain)
                    }.padding(12).background(Color.ink)
                }
                if !app.query.trimmed.isEmpty {
                    LibraryResults()
                } else {
                    switch app.page {
                    case .sort: Sorting()
                    case .add: ImportView()
                    case .activity: Activity()
                    case .downloads: Downloads()
                    }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .background(Color.panel)
        }
        .ignoresSafeArea(.container, edges: .top)
        .sheet(item: $app.panel, onDismiss: {
            if app.page == .downloads || app.page == .activity { app.player.clear() }
            else if !app.query.isEmpty, app.player.track?.symbol != app.current?.symbol {
                if let current = app.current { app.player.load(current, start: app.auditionStart, autoplay: false) }
                else { app.player.clear() }
            }
        }) { panel in
            Group {
                switch panel {
                case .bindings: BindingsEditor(draft: app.state.maps)
                case .review: BatchReview()
                case .memberships:
                    if let current = app.current {
                        MembershipEditor(track: current, choices: app.options,
                                         original: app.state.destinations(for: current))
                    }
                case .playlist: NewPlaylist()
                case .track: if let f = app.selectedFeature { Inspector(feature: f) }
                }
            }.environmentObject(app).tint(.coral)
        }
        .alert("Crate", isPresented: Binding(get: { app.error != nil }, set: { if !$0 { app.error = nil } })) {
            Button("OK") { app.error = nil }
        } message: { Text(app.error ?? "") }
    }
}
struct Sidebar: View {
    @EnvironmentObject var app: Workspace
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 9) {
                CrateLogo(size: 32)
                Text("Crate").font(Design.title)
            }.padding(.horizontal, 12).padding(.top, 42).padding(.bottom, 18)
            LibrarySearchField().padding(.bottom, 12)
            ForEach(Page.allCases, id: \.self) { page in
                Button { app.navigate(page) } label: {
                    HStack(spacing: 10) {
                        Image(systemName: page.icon).font(.system(size: 16, weight: .medium))
                            .foregroundStyle(Color.coral).frame(width: 21)
                        Text(page.rawValue).font(.system(size: 14, weight: app.page == page ? .semibold : .regular))
                        Spacer()
                        if page == .activity && app.cancellable { ProgressView().controlSize(.small) }
                    }
                    .frame(height: 36).padding(.horizontal, 11)
                    .background(app.page == page && app.query.trimmed.isEmpty ? Color.primary.opacity(0.085) : Color.clear,
                                in: RoundedRectangle(cornerRadius: 9))
                    .contentShape(Rectangle())
                }.buttonStyle(.plain).padding(.vertical, 1)
            }
            HStack {
                Text("Rekordbox").font(.system(size: 12, weight: .semibold))
                Spacer()
                Button { Task { await app.refresh() } } label: { Image(systemName: "arrow.clockwise") }
                    .disabled(app.busy).help("Refresh playlists  ⌘R")
                Button { app.panel = .playlist } label: { Image(systemName: "plus") }
                    .disabled(app.busy).help("New playlist  ⇧⌘N")
            }.foregroundStyle(.secondary).buttonStyle(.plain)
             .padding(.horizontal, 12).padding(.top, 32).padding(.bottom, 9)
            ScrollView {
                LazyVStack(spacing: 2) {
                    ForEach(app.playlists) { list in
                        let selected = app.state.source == list.id && app.page == .sort && app.query.trimmed.isEmpty
                        Button {
                            app.navigate(.sort)
                            app.load(list.id)
                        } label: {
                            HStack(spacing: 9) {
                                Image(systemName: list.name.localizedCaseInsensitiveContains("likes") ? "heart.fill" : "music.note.list")
                                    .foregroundStyle(selected ? Color.coral : .secondary).frame(width: 19)
                                Text(list.name).lineLimit(1).truncationMode(.middle)
                                    .fontWeight(selected ? .semibold : .regular)
                                Spacer(minLength: 2)
                                if app.pendingDestinations.contains(list.id) {
                                    Image(systemName: "clock").font(.caption).foregroundStyle(Color.coral)
                                        .help("Includes pending changes")
                                }
                                Text(String(app.counts[list.id] ?? list.songCount)).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                            }
                            .padding(.horizontal, 11).frame(height: 31)
                            .background(selected ? Color.ink : Color.clear, in: RoundedRectangle(cornerRadius: 7))
                            .contentShape(Rectangle())
                        }.buttonStyle(.plain).help(list.path).disabled(app.busy)
                    }
                    Button { app.panel = .playlist } label: {
                        Label("New Playlist", systemImage: "plus").frame(maxWidth: .infinity, alignment: .leading)
                    }.buttonStyle(.plain).padding(.horizontal, 13).padding(.top, 7).foregroundStyle(.secondary)
                        .disabled(app.busy)
                }
            }
            Spacer(minLength: 20)
            Divider().padding(.horizontal, 10)
            HStack(spacing: 7) {
                Circle().fill(app.problem != nil || app.running ? Color.orange : .green).frame(width: 7)
                Text(app.usingCache ? "Cached library" : app.problem != nil ? "Library unavailable" : app.running ? "Rekordbox open" : "Rekordbox library")
                    .font(.caption.weight(.medium)).foregroundStyle(.secondary).help(app.problem ?? "Refresh with ⌘R")
                Spacer()
                if app.busy { ProgressView().controlSize(.mini) }
            }.padding(.horizontal, 13).padding(.vertical, 19)
        }.padding(.horizontal, 12).background(.regularMaterial)
    }
}

struct PageHeading<Actions: View>: View {
    let title: String
    @ViewBuilder var actions: () -> Actions
    init(_ title: String, @ViewBuilder actions: @escaping () -> Actions) { self.title = title; self.actions = actions }
    var body: some View {
        HStack(alignment: .center) {
            Text(title).font(Design.page)
            Spacer()
            actions()
        }.controlSize(.large)
    }
}

struct Keycap: View {
    let value: String
    var body: some View {
        Text(value).font(.system(size: 12, weight: .semibold, design: .rounded))
            .padding(.horizontal, 6).frame(minWidth: 23, minHeight: 22)
            .background(Color.panel, in: RoundedRectangle(cornerRadius: 6))
            .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color.primary.opacity(0.15), lineWidth: 1))
            .shadow(color: .black.opacity(0.10), radius: 0.8, y: 1)
    }
}
