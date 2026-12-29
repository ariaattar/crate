# Crate

**Install or update on Apple silicon · macOS 14 or later**

```sh
curl -fsSL https://github.com/ariaattar/crate/releases/latest/download/install.sh | /bin/bash
```

Quit Crate first. The [installer](https://github.com/ariaattar/crate/releases/latest/download/install.sh) verifies the download against its pinned SHA-256 checksum and installs the desktop app in `~/Applications/Crate.app`. Open it from Finder or run `open "$HOME/Applications/Crate.app"`. No sudo, developer tools or checkout required.

The [release](https://github.com/ariaattar/crate/releases/latest) is ad hoc signed and has no Apple notarization. macOS may warn you or block launch. See [Apple’s guidance for downloaded apps](https://support.apple.com/en-us/102445).

## About

A native macOS app for importing SoundCloud tracks, previewing local audio and sorting a Rekordbox library with the keyboard.

## Build from source and install the CLI

Use macOS 14 or later with Xcode, Rust/Cargo and uv. Install Rekordbox for playlist access. Run these commands from the repository root.

```sh
cd backend
./scripts/install.sh
open "$HOME/Applications/Crate.app"
```

The installer builds a locally signed SwiftUI app with a bundled Python worker, Rust audio and transfer engine, and ffmpeg. It also installs `crate` and `soundcloud-dl` in `~/.local/bin`. Keep the checkout for CLI use. To build without installing, run `./scripts/build-swift.sh` from `backend/` and open `dist/Build.noindex/Crate.app`.

## Sort a playlist

1. Select a regular Rekordbox playlist in the sidebar, or save a new import to Rekordbox and choose **Quick Sort** in Activity.
2. Choose **Edit Keys** to bind letters or numbers to playlists. Press a key to file and advance. Hold Shift with a key to toggle a playlist without advancing. Press Return to continue.
3. Use **All Tracks** to revisit a recording or press Command-F to search the entire library, including pending assignments and downloads. **Edit Playlists** lets you check multiple destinations or remove an earlier assignment. Up and Down browse without changing your choices.
4. Review additions and removals. Close Rekordbox, then choose **Save to Rekordbox**. Crate backs up the database before applying the batch.

[Desktop guide](backend/swift/README.md) · [Design guide](design.md) · [Development notes](AGENTS.md)

## Imports and CLI

Paste a SoundCloud URL in **New Import**. Use a creator-enabled original or a local file you are authorized to use. Set `soundcloud_username` in `~/.config/soundcloud-dl/config.json` to enable **My Likes** and `sync-likes`. Crate reuses managed recordings across playlists. It leaves pre-existing duplicate files in place.

From `backend/`, the CLI can inspect imports, analyze audio and check the collection.

```sh
uv run soundcloud-dl --help
uv run soundcloud-dl sync-likes --dry-run
uv run soundcloud-dl analyze "$HOME/Music"
uv run soundcloud-dl doctor
./scripts/test.sh
```
