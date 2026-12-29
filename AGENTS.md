# AGENTS.md

Read [design.md](design.md) before editing the macOS UI. Follow its typography, layout and keyboard rules and use the shared styles in `backend/swift/Sources/Crate/Design.swift`.

## Project layout

Crate is a SwiftUI desktop app for SoundCloud imports, local previews, keyboard sorting and Rekordbox preparation. The Python worker also provides a CLI. The Rust extension supplies audio analysis and parallel transfers.

| Path under `backend/` | Responsibility |
| --- | --- |
| `swift/Sources/Crate/App.swift`, `Workspace.swift` | App lifecycle, sidebar, autosave, task progress and keyboard routing |
| `swift/Sources/Crate/LibraryIndex.swift`, `Search.swift` | Cached collection, playlist order, recording identity and global search |
| `swift/Sources/Crate/Sorting.swift`, `SortState.swift`, `Sheets.swift` | Quick Sort, playlist memberships, undo and review |
| `swift/Sources/Crate/Library.swift`, `Artwork.swift`, `Player.swift` | New Import, Activity, Downloads and AVFoundation preview |
| `swift/Sources/Crate/Worker.swift`, `app/swift_bridge.py` | Line-delimited JSON, cancellation and import coordination |
| `app/playlist_sorter.py`, `app/rekordbox_sync.py` | Membership changes, backups, collection import and export |
| `app/soundcloud_cli.py`, `app/soundcloud_downloader.py`, `app/soundcloud_original.py` | CLI, metadata, creator-enabled originals and recovery |
| `app/audio_features.py`, `app/artwork.py`, `app/local_catalog.py` | Analysis, cues, caches, cover artwork and local reuse |
| `native/src/dsp.rs`, `native/src/transfer.rs` | Rust DSP and HTTP transfers |
| `tests/`, `swift/Tests/CrateTests/` | Isolated Python and Swift regression tests |

## Data and behavior

- Check `git status -sb` before staging. Stage only intended files. Preserve unrelated changes. Keep music, credentials, local databases, backups, analysis caches, virtual environments and binaries out of Git.
- Use fixtures for writes. Never write to a live collection while Rekordbox is running. Back up the actual database and companion files before edits. Keep playlist changes transactional. Preserve source playlists, audio, collection records and manual cues.
- Match recordings by managed SoundCloud ID, exact path or Rekordbox ID. Preserve edits across restarts and older session formats. Never deduplicate by title or artist.
- Cache only successful library reads. Overlay unsaved edits from the sorting session in search, playlist rows and counts. Cover cache restore, cross-playlist navigation and undo in `swift/Tests/CrateTests/SearchTests.swift`.
- Keep New Import → resolve → review destination and matches → Activity → Downloads. Run work off the render thread. Show progress and support cancellation of imports. Keep recovery separate from primary transfers with at most four simultaneous recoveries.
- Use SwiftUI and native playback. Label decoded waveforms Local Preview. They are estimates independent of Rekordbox ANLZ data. Keep the bundled Geist fonts and license.
- Analyze beat grids and Camelot keys for every track. Hot cues default to off. Fill only empty slots on opt-in. Never send memory cues from the desktop or overwrite manual cues.
- The suggested A–E layout is Intro, Phrase 16, Phrase 32, Intro Loop and Exit Loop. Outro is an internal memory hint. Keep loops conservative, with clean 4 or 8 beat loops on downbeats. Skip unstable or transition-heavy loops. Bump `ANALYSIS_VERSION` if loop selection changes.

## Development and checks

Run from `backend/`. Run the full test script before pushing. It includes the Python suite, native extension checks, hosted window tests and Swift keyboard regressions.

```sh
uv sync --locked
./scripts/test.sh
swift run --package-path swift Crate
./scripts/build-swift.sh
```

After Rust edits run `uv sync --locked --reinstall-package soundcloud-rekordbox-dl`. Rebuild the full app for Python or engine changes. For launcher changes run `./scripts/install.sh`, `crate --help` and `soundcloud-dl --help`. The desktop launcher opens `~/Applications/Crate.app` with no arguments and forwards CLI arguments. Preserve the existing Swift bundle identifier and application support directory when updating Crate.

For workflow changes, exercise a running import, cancellation, progress and a local import smoke test as described in [the desktop guide](backend/swift/README.md). Test minimum and normal window sizes, completed queues and old sessions. Do not persist test data to the user's library.
