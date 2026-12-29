#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
app="$HOME/Applications/Crate Swift.app"
if pgrep -f "^$app/Contents/MacOS/Crate$" >/dev/null; then
    echo "Quit Crate Swift before installing the update." >&2
    exit 1
fi
./scripts/build-swift.sh "$@"
mkdir -p "$HOME/Applications" "$HOME/.local/bin"
ditto "dist/Crate Swift.app" "$app"
codesign --verify --strict "$app"
ln -sfn "$PWD/scripts/crate" "$HOME/.local/bin/crate"
ln -sfn "$PWD/.venv/bin/soundcloud-dl" "$HOME/.local/bin/soundcloud-dl"
printf 'Installed %s. Open it in Finder or run crate.\n' "$app"
