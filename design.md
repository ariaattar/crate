# Crate for macOS

Crate is a keyboard-first music library. Keep the current track, its playlist memberships and the next action visible together. Use the system appearance, SwiftUI controls, SF Symbols and the macOS system font. Support light and dark appearances.

## Type and space

| Element | Size and weight | Use |
| --- | --- | --- |
| Page title | 26 pt bold | One per window pane |
| Playing track | 21 pt semibold | Up to two lines, full title on hover |
| Section or artist | 15 pt semibold or regular | Reserve semibold for headings |
| Playlist and track rows | 13 pt medium | Keep playlist names readable |
| Metadata and shortcuts | 12 pt regular or medium | Secondary color, monospaced digits for time, BPM and counts |

Use the shared styles in `backend/swift/Sources/Crate/Design.swift`. Use a 32 pt content inset, 20–24 pt between sections, 8–12 pt between related controls and 4 pt between a title and its detail. Let the track name lead. Separate rows with fine dividers and align numeric columns. Use native materials in the sidebar and a plain content surface.

## Sidebar and search

Use the vinyl and coral crate icon in the Dock and the 32 pt mark beside the app name. Keep **Search library** directly below the name on every page. Show the ⌘F shortcut when the field is empty and unfocused.

Show one result per recording. Put the artist and playlist locations below the title. Label pending edits in words, keep **Open in** and the Finder button visible, and show when results come from the cache. Arrow keys move through results, Return opens the selection and Escape returns to the previous page. Search must leave the sorting queue untouched until a result is opened.

## Sorting

- Keep the source, **Unsorted** and **All Tracks** available after a queue is complete. Selecting a row or using ↑ and ↓ previews without filing, skipping or reordering. Show the current row and scroll it into view.
- Display shortcut keys in small, consistent keycaps. Use quiet neutral buttons for unselected playlists, a checkmark and accent tint for membership. Keep Skip or Next visually separate. Fit four common bindings without horizontal clipping at 950 × 675. Wrap extra keys into a vertically scrollable grid.
- A mapped key adds a track and advances. Shift plus a key changes one membership while staying on the track. **Edit Playlists** exposes all choices together. Show existing memberships, pending additions and explicit removals in words as well as symbols.
- Reserve coral for the primary action, selection and focus. Use semantic system colors for text, separators and warnings. Avoid a different background color for each genre. Keep every action reachable without relying on color or hovering.
- Review changes before writing to Rekordbox. Make the song and destination of each addition or removal clear. Back out without losing the queue. Show an actionable explanation when a playlist is empty or unavailable.

## Verification

Exercise the minimum window, a normal window, long names, one and many shortcuts, empty and completed queues, live progress and both appearances. Check keyboard focus in search fields and sheets. Run the Swift tests with the app's layout and playlist fixtures before shipping.
