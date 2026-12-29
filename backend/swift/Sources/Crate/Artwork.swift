import AVFoundation
import SwiftUI

struct Artwork: View {
    let track: Track
    let size: CGFloat
    @State private var image: NSImage?
    private static let cache = NSCache<NSString, NSImage>()
    private static let colors: [[Color]] = [
        [.indigo, .blue, .cyan], [.red, .orange, .yellow], [.indigo, .purple, .pink],
        [.black, .teal, .mint], [.purple, .red, .orange], [.blue, .indigo, .purple]
    ]
    var body: some View {
        let seed = track.id.utf8.reduce(0) { ($0 &* 31 &+ Int($1)) & 0xffff }
        let colors = Self.colors[seed % Self.colors.count]
        let shape = RoundedRectangle(cornerRadius: size * 0.083, style: .continuous)
        ZStack {
            if let image {
                Image(nsImage: image).resizable().scaledToFill()
            } else {
                LinearGradient(colors: colors, startPoint: .bottomLeading, endPoint: .topTrailing)
                ZStack {
                    Circle().fill(AngularGradient(colors: [.black, .white.opacity(0.15), .black, .black, .white.opacity(0.16), .black],
                                                  center: .center, angle: .degrees(38)))
                        .background(.black.opacity(0.86), in: Circle())
                    ForEach(0..<10, id: \.self) { index in
                        Circle().inset(by: size * (0.025 + CGFloat(index)*0.026))
                            .stroke(.white.opacity(0.12), lineWidth: max(0.35, size/370))
                    }
                    Circle().fill(LinearGradient(colors: colors, startPoint: .top, endPoint: .bottomTrailing))
                        .frame(width: size * 0.40)
                    Circle().fill(Color.black).frame(width: size * 0.061)
                }.frame(width: size * 0.93, height: size * 0.93)
                    .rotationEffect(.degrees(Double(seed % 180)))
                    .offset(x: size * 0.14, y: size * 0.13)
                if size > 90 {
                    Text("CRATE   /   LOCAL").font(.system(size: size * 0.047, weight: .bold, design: .monospaced))
                        .tracking(1).foregroundStyle(.white)
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading).padding(size * 0.085)
                }
            }
        }.frame(width: size, height: size)
            .clipShape(shape).overlay(shape.stroke(.black.opacity(0.06), lineWidth: 1))
            .shadow(color: .black.opacity(size > 90 ? 0.16 : 0.045), radius: size * 0.045, y: size * 0.027)
            .task(id: track.symbol) {
                let key = track.symbol as NSString
                image = Self.cache.object(forKey: key)
                guard image == nil else { return }
                let url = URL(fileURLWithPath: track.path)
                let coverPath = track.artworkPath
                let data = await Task.detached(priority: .utility) { () -> Data? in
                    if !coverPath.isEmpty, let data = try? Data(contentsOf: URL(fileURLWithPath: coverPath)) {
                        return data
                    }
                    if let id = url.deletingPathExtension().lastPathComponent.split(separator: "[").last?
                        .split(separator: "]").first, id.allSatisfy({ $0.isNumber }) {
                        let cached = url.deletingLastPathComponent()
                            .appendingPathComponent(".track-analysis/covers")
                            .appendingPathComponent(String(id) + ".jpg")
                        if let data = try? Data(contentsOf: cached) { return data }
                    }
                    let asset = AVURLAsset(url: url)
                    let items = (try? await asset.load(.commonMetadata)) ?? []
                    guard let item = AVMetadataItem.metadataItems(from: items, filteredByIdentifier: .commonIdentifierArtwork).first
                    else { return nil }
                    return try? await item.load(.dataValue)
                }.value
                if !Task.isCancelled, let data, let loaded = NSImage(data: data) {
                    Self.cache.countLimit = 80
                    Self.cache.setObject(loaded, forKey: key)
                    image = loaded
                }
            }
    }
}
