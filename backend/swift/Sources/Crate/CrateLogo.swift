import SwiftUI

/// Both the sidebar and the Dock use the same vector master.
struct CrateLogo: View {
    let size: CGFloat

    private static let artwork: NSImage = {
        if let icon = Bundle.main.url(forResource: "Crate", withExtension: "icns"),
           let image = NSImage(contentsOf: icon) { return image }

        #if CRATE_BUNDLE
        return NSApp.applicationIconImage
        #else
        // SwiftPM runs directly from the checkout without an app bundle.
        let source = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("native/assets/crate-icon.svg")
        return NSImage(contentsOf: source) ?? NSApp.applicationIconImage
        #endif
    }()

    var body: some View {
        Image(nsImage: Self.artwork)
            .resizable()
            .interpolation(.high)
            .frame(width: size, height: size)
            .scaleEffect(1024 / 824) // Exclude the Dock icon's transparent margins.
            .accessibilityHidden(true)
    }
}
