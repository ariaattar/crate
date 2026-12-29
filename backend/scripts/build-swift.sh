#!/bin/bash
# Keep development builds out of Spotlight's application results.
set -euo pipefail
cd "$(dirname "$0")/.."
root=$PWD
app="${CRATE_SWIFT_OUTPUT:-$root/dist/Build.noindex}/Crate.app"
resources="$app/Contents/Resources"
if [[ "${1:-}" != "--ui-only" ]]; then
    uv sync --locked
    uv run --no-sync --with pyinstaller python -m PyInstaller \
      --noconfirm --clean --onedir --name crate-worker \
      --distpath "$root/dist/engine" --workpath "$root/dist/py-build" --specpath "$root/dist" \
      --paths "$root" --collect-all imageio_ffmpeg --collect-all pyrekordbox \
      --hidden-import yt_dlp.extractor.soundcloud --hidden-import app._native \
      --copy-metadata yt-dlp --exclude-module IPython --exclude-module matplotlib \
      --exclude-module librosa \
      swift/worker.py
fi
if [[ "${1:-}" == "--engine-only" ]]; then exit; fi
swift build -c release --package-path swift -Xswiftc -DCRATE_BUNDLE
mkdir -p "$app/Contents/MacOS" "$resources" dist/Crate.iconset
install -m 755 swift/.build/release/Crate "$app/Contents/MacOS/Crate"
if [[ "${1:-}" != "--ui-only" || ! -x "$resources/crate-worker/crate-worker" ]]; then
    rm -rf "$resources/crate-worker"
    ditto dist/engine/crate-worker "$resources/crate-worker"
fi
cp swift/Info.plist "$app/Contents/Info.plist"
cp -R native/assets/fonts "$resources/"
cp native/THIRD_PARTY.md "$resources/"
sips -s format png native/assets/crate-icon.svg --out dist/crate-icon.png >/dev/null
for size in 16 32 128 256 512; do
    sips -z "$size" "$size" dist/crate-icon.png --out "dist/Crate.iconset/icon_${size}x${size}.png" >/dev/null
    sips -z "$((size*2))" "$((size*2))" dist/crate-icon.png --out "dist/Crate.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns dist/Crate.iconset -o "$resources/Crate.icns"
codesign --force --sign - "$app"
codesign --verify "$app"
echo "$app"
