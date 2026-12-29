import SwiftUI

enum Design {
    static let page = Font.system(size: 26, weight: .bold)
    static let title = Font.system(size: 21, weight: .semibold)
    static let heading = Font.system(size: 15, weight: .semibold)
    static let row = Font.system(size: 13, weight: .medium)
    static let detail = Font.system(size: 12)
    static let inset: CGFloat = 32

    static func keyColumns(count: Int, width: CGFloat) -> Int {
        max(1, min(count, Int((width + 8) / 128)))
    }
}
