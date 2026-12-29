#!/bin/bash
# Run on Apple silicon with Xcode, Rust and uv. Never package the installed app.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "$(uname -sm)" == 'Darwin arm64' ]] || { echo "Use an Apple silicon Mac." >&2; exit 1; }
version=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' swift/Info.plist)
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
out="$PWD/dist/release"
mkdir -p "$out"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
app="$stage/Crate.app"

export RUSTFLAGS="--remap-path-prefix=$HOME=/build --remap-path-prefix=$PWD=/src"
uv sync --locked --reinstall-package soundcloud-rekordbox-dl
CRATE_SWIFT_OUTPUT="$stage" ./scripts/build-swift.sh
xcrun strip -S "$app/Contents/MacOS/Crate"
.venv/bin/python scripts/release-notices.py > "$app/Contents/Resources/ThirdPartyLicenses.txt"
codesign --force --sign - "$app"
codesign --verify --deep --strict "$app"
if grep -ralF "$HOME/" "$app"; then
    echo 'Found a local home directory in the bundle.' >&2
    exit 1
fi

archive=Crate-macos-arm64.zip
ditto -c -k --keepParent --norsrc "$app" "$stage/$archive"
digest=$(shasum -a 256 < "$stage/$archive" | cut -d ' ' -f 1)
sed -e "s/@VERSION@/$version/g" -e "s/@SHA256@/$digest/g" \
    scripts/install-release.sh.in > "$stage/install.sh"
bash -n "$stage/install.sh"
(cd "$stage" && shasum -a 256 "$archive" install.sh > SHA256SUMS)
mv "$stage/$archive" "$stage/install.sh" "$stage/SHA256SUMS" "$out/"
echo "Crate v$version release files are in $out"
