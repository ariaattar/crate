import AVFoundation
import Accelerate
import SwiftUI

private func envelope(_ path: String) throws -> [Float] {
    let file = try AVAudioFile(forReading: URL(fileURLWithPath: path))
    guard file.length > 0,
          let buf = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: 32_768)
    else { return [] }
    let block = max(1, min(16_384, Int(file.length) / 1_024))
    var peaks: [Float] = []
    while file.framePosition < file.length {
        try Task.checkCancellation()
        try file.read(into: buf)
        guard let channel = buf.floatChannelData?[0], buf.frameLength > 0 else { break }
        for start in stride(from: 0, to: Int(buf.frameLength), by: block) {
            var level: Float = 0
            vDSP_rmsqv(channel.advanced(by: start), 1, &level, vDSP_Length(min(block, Int(buf.frameLength) - start)))
            peaks.append(level)
        }
    }
    let maxPeak = max(peaks.max() ?? 0, 0.001)
    return peaks.map { $0 / maxPeak }
}

@MainActor final class Player: ObservableObject {
    @Published var playing = false
    @Published var position: Double = 0
    @Published var duration: Double = 0
    @Published var peaks: [Float] = []
    @Published var issue: String?
    @Published var track: Track?
    private var audio: AVAudioPlayer?
    private var next: (String, AVAudioPlayer)?
    private var preload: Task<Void, Never>?
    private var loadTask: Task<Void, Never>?
    private var drawing: Task<[Float], Error>?
    private var timer: Timer?
    private var playWhenReady = false

    static private nonisolated func open(_ path: String) async throws -> AVAudioPlayer {
        let file = try AVAudioPlayer(contentsOf: URL(fileURLWithPath: path))
        file.prepareToPlay()
        return file
    }

    func prefetch(_ track: Track) {
        if next?.0 == track.path { return }
        preload?.cancel()
        preload = Task {
            let prepared = try? await Self.open(track.path)
            if !Task.isCancelled, let prepared { next = (track.path, prepared) }
        }
    }
    func clear() {
        pause()
        drawing?.cancel()
        loadTask?.cancel()
        preload?.cancel()
        audio = nil
        track = nil
        issue = nil
        peaks = []
        position = 0
        duration = 0
    }
    func load(_ item: Track, start: Double = 0, autoplay: Bool) {
        clear()
        track = item
        duration = item.durationSec
        playWhenReady = autoplay
        let ready = next?.0 == item.path ? next?.1 : nil
        next = nil
        loadTask = Task {
            do {
                let file: AVAudioPlayer
                if let ready { file = ready } else { file = try await Self.open(item.path) }
                guard !Task.isCancelled else { return }
                audio = file
                duration = file.duration
                seek(start < duration ? start : 0)
                if playWhenReady { play() }
                let drawing = Task.detached(priority: .utility) { try envelope(item.path) }
                self.drawing = drawing
                let values = (try? await drawing.value) ?? []
                if !Task.isCancelled { peaks = values }
            } catch {
                if !Task.isCancelled { issue = "Preview unavailable. Check the local file." }
            }
        }
    }
    func toggle() {
        guard audio != nil else { playWhenReady.toggle(); return }
        playing ? pause() : play()
    }
    func play() {
        guard let audio else { return }
        if position >= duration - 0.05 { seek(0) }
        playing = audio.play()
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, let file = self.audio else { return }
                self.position = file.currentTime
                if !file.isPlaying { self.pause() }
            }
        }
    }
    func pause() {
        playWhenReady = false
        audio?.pause()
        timer?.invalidate()
        playing = false
    }
    func seek(_ value: Double) {
        guard let audio else { return }
        position = min(max(0, value), duration)
        audio.currentTime = position
    }
}

struct Waveform: View {
    @ObservedObject var player: Player
    var feature: Feature?
    var body: some View {
        GeometryReader { geo in
            Canvas { context, size in
                let n = max(1, Int(size.width / 3))
                let fraction = player.position / max(player.duration, 0.001)
                let values = player.peaks
                let stride = size.width / CGFloat(n)
                var before = Path(), after = Path()
                for i in 0..<n {
                    let start = i * values.count / n, end = (i + 1) * values.count / n
                    let level = CGFloat(values[start..<end].max() ?? 0)
                    let h = max(2.5, level * size.height)
                    let bar = CGRect(x: stride * CGFloat(i), y: (size.height-h)/2, width: 2, height: h)
                    if bar.minX < size.width * fraction { before.addRoundedRect(in: bar, cornerSize: .init(width: 1, height: 1)) }
                    else { after.addRoundedRect(in: bar, cornerSize: .init(width: 1, height: 1)) }
                }
                context.fill(after, with: .color(.secondary.opacity(0.46)))
                context.fill(before, with: .color(.coral))
                if let f = feature, f.bpm > 0, f.durationSec > 0 {
                    let bar = 240 / f.bpm
                    for t in Swift.stride(from: f.firstDownbeatSec, to: f.durationSec, by: bar) {
                        let x = t / f.durationSec * size.width
                        context.fill(Path(CGRect(x: x, y: 1, width: 1, height: 5)), with: .color(.secondary))
                    }
                    for cue in f.cueHints {
                        let x = cue.seconds / f.durationSec * size.width
                        context.fill(Path(CGRect(x: x, y: 0, width: 2, height: size.height)), with: .color(.orange))
                    }
                }
                context.fill(Path(CGRect(x: size.width * fraction, y: 0, width: 2, height: size.height)),
                             with: .color(.coral))
            }
            .contentShape(Rectangle())
            .gesture(DragGesture(minimumDistance: 0).onChanged { d in
                player.seek(d.location.x / geo.size.width * player.duration)
            })
        }.accessibilityLabel("Local Preview waveform").accessibilityValue(timeLabel(player.position))
         .accessibilityAdjustableAction { player.seek(player.position + ($0 == .increment ? 10 : -10)) }
    }
}

struct Transport: View {
    @ObservedObject var player: Player
    var feature: Feature?
    var body: some View {
        VStack(spacing: 6) {
            Waveform(player: player, feature: feature).frame(height: feature == nil ? 54 : 100)
            HStack(spacing: 14) {
                Button { player.seek(player.position - 10) } label: { Image(systemName: "gobackward.10") }
                    .help("Back 10 seconds  ←")
                Button { player.toggle() } label: {
                    Image(systemName: player.playing ? "pause.fill" : "play.fill").frame(width: 18)
                }.help("Play or pause  Space")
                Button { player.seek(player.position + 10) } label: { Image(systemName: "goforward.10") }
                    .help("Forward 10 seconds  →")
                Text(timeLabel(player.position) + "  /  " + timeLabel(player.duration))
                    .font(.system(size: 12, weight: .medium).monospacedDigit()).foregroundStyle(.secondary)
                Spacer()
                Text(player.issue ?? "Local Preview").font(.caption).foregroundStyle(.secondary)
            }.font(.system(size: 16, weight: .medium)).buttonStyle(.plain).disabled(player.issue != nil)
        }
    }
}
