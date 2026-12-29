# Crate

Crate runs on macOS 14 or later. The SwiftUI interface uses AVFoundation for local previews. The Python worker includes the compiled Crate audio analyzer and transfer extension. Use the Python CLI for scripted tasks.

## Search Library

Press **Command-F** on any main page to search the Rekordbox collection, regular playlists and Crate downloads. Combine partial names, artists, filenames, playlist names, SoundCloud IDs, Camelot keys and BPM in any order. For example, `viot 6a` finds tracks by Viot in 6A.

Each recording appears once with its playlist locations. Pending changes are labeled immediately. Use Up and Down to select a result, Return to open it or **Open in** to choose a playlist. The folder button reveals the file in Finder. Escape takes you back without changing your place.

Crate loads the last successful collection snapshot from `~/Library/Application Support/Crate Swift/playlist-cache-v1.json` while it refreshes. **Cached library** means Rekordbox data may be out of date. Press **Command-R** to pick up changes made in Rekordbox. Sorting choices are saved separately and still appear over cached results.

## Quick Sort

Select a Rekordbox playlist in the sidebar. Crate starts with the playlist from your saved SoundCloud Likes import when available. Choose **Edit Keys** to map letters or numbers to existing playlists or name a new one. **New Playlist** in the sidebar also lets you create an empty playlist.

| Shortcut | Action |
| --- | --- |
| A | File in Indie House by default and play the next track |
| S | File in Tech House by default and play the next track |
| Space | Pause or resume the current preview |
| Left or right arrow | Move 10 seconds |
| Up or down arrow | Preview the previous or next track without saving a skip |
| Shift + playlist key | Toggle one destination and stay on this track |
| Return | Skip an unsorted track or advance after making a selection |
| Delete or Command-Z | Undo the last unsaved choice in this source |
| Command-K | Edit playlist keys |
| Shift-Command-N | Create an empty playlist |

**Start at** controls where each preview begins. Click a row to preview it in place. A skipped track can be restored with **Edit Playlists → Undo Skip**.

**Unsorted** shows recordings still to file. A recording already in a mapped destination or pending for another source is omitted. Skips are local to the selected source. **All Tracks** includes filed and skipped recordings, even after the whole list is sorted. Select **Edit Playlists** to check multiple destinations or uncheck a previous assignment. When revisiting a genre, Crate allows removing a filed entry if the original source is still present. Other source memberships stay locked.

Crate autosaves accepted choices and skips in `~/Library/Application Support/Crate Swift/sorting.json`. Keep one Swift session open at a time. **Review** shows changes from all sources. Discard individual changes there or undo the last edit before review. Close Rekordbox, then choose **Save to Rekordbox**. Crate backs up the library, creates missing destinations and applies additions and removals in a batch. Edit a saved assignment by selecting the track again.

Crate matches managed SoundCloud IDs, exact file paths and Rekordbox track IDs. It keeps separate recordings that only share titles. A verified file already in the collection can be used in place when importing another playlist. This leaves existing files, duplicate copies and collection records intact.

## Imports and artwork

1. Use **New Import** with a track, playlist or Likes URL. **My Likes** uses the SoundCloud username from the existing Crate configuration. The optional OAuth token applies to the current import and is excluded from saved jobs.
2. Review the local matches, target folder and Rekordbox destination. **Add hot cues** starts off each time. Enabling it requests A–E suggestions and fills empty slots during direct sync. No memory cues are sent.
3. Start the import. Crate reuses validated local audio by exact ID or known track URL. It checks for creator-enabled original downloads and can retry eligible tracks with SoundCloud OAuth. When no original is available, use **Choose Local File** in Activity with an audio file you have permission to use.
4. Activity lists prepared tracks and failures separately. **Show Export Files** reveals the M3U8 and Rekordbox XML. **Save to Rekordbox** is a separate, backed-up action requiring Rekordbox to be closed. Once saved, choose **Quick Sort** in Activity or select the playlist in the sidebar. Export to a USB drive from Rekordbox.

Every prepared track goes through Camelot key and tempo analysis. Cache hits reuse earlier results. The local beat grid estimates a steady 4/4 tempo and downbeat. The XML includes that tempo anchor. Direct sync leaves Rekordbox ANLZ files untouched. Let Rekordbox analyze tracks before USB export. Check variable-tempo material manually.

New MP3s receive embedded JPEG artwork when available. Existing audio is preserved. Crate caches artwork beside the analysis and prepares Rekordbox artwork and thumbnails when saving tracks that lack a library image. Missing artwork never blocks import. A colorful record sleeve in the UI is a placeholder.

## Development

Run from `backend/` with Xcode, Rust/Cargo and uv installed.

```sh
uv sync
swift run --package-path swift Crate
./scripts/test.sh
./scripts/build-swift.sh
```

To include the real local import smoke test, set `CRATE_LOCAL_SMOKE_URL` to a track permalink already present in the local catalog and run `swift test --package-path swift`. It prepares temporary copies with cues off, on and off again. It never pushes to Rekordbox.

Set `CRATE_LAYOUT_DIR` to an existing directory to capture the light and dark Swift layout fixtures.

Run `./scripts/install.sh` to install `~/Applications/Crate.app`. A standalone build goes to `backend/dist/Build.noindex/Crate.app` to keep it out of Spotlight. Use `--ui-only` for Swift-only changes after a full build. Set `CRATE_SWIFT_OUTPUT` to a different output directory when another build is open. This bundle is locally ad hoc signed for the build machine, with no Developer ID notarization.

## GitHub releases

On Apple silicon, update the version and build number in `swift/Info.plist`, run `./scripts/test.sh`, then run `./scripts/package-release.sh` from `backend/`. The package script builds from source in a temporary directory. It produces an ad hoc signed `Crate-macos-arm64.zip`, an `install.sh` pinned to that version and digest, and `SHA256SUMS` in `dist/release/`.

Publish all three files together as a GitHub Release tagged `v<version>` against the tested commit. Keep the asset names stable so the README command follows the latest release. Test that command with a temporary home directory and check the signature, version and bundled worker before announcing the release.
