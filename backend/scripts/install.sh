#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
app="$HOME/Applications/Crate.app"
if pgrep -x -f "$app/Contents/MacOS/Crate" >/dev/null; then
    echo "Quit Crate before installing the update." >&2
    exit 1
fi
if [[ -e "$app" ]] && [[ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$app/Contents/Info.plist")" != dev.ariaattar.crate.swift ]]; then
    echo "A different app is installed at $app. Move it aside before installing Crate." >&2
    exit 1
fi
# An install should leave just one launchable copy. Keep standalone builds separate.
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
CRATE_SWIFT_OUTPUT="$stage" ./scripts/build-swift.sh "$@"
mkdir -p "$HOME/Applications" "$HOME/.local/bin"
ditto "$stage/Crate.app" "$app"
codesign --verify --strict "$app"
alias_path="$HOME/Applications/Crate Swift.app"
if [[ -L "$alias_path" && "$(readlink "$alias_path")" == "Crate.app" ]]; then
    unlink "$alias_path"
fi
ln -sfn "$PWD/scripts/crate" "$HOME/.local/bin/crate"
ln -sfn "$PWD/.venv/bin/soundcloud-dl" "$HOME/.local/bin/soundcloud-dl"
printf 'Installed %s. Open it in Finder or run crate.\n' "$app"
