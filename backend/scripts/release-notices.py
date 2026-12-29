"""Collect license texts from the local build inputs for the macOS archive."""
import json
import subprocess
import sysconfig
from importlib.metadata import distributions
from pathlib import Path


def notices(name, paths):
    print(f"\n=== {name} ===\n")
    for path in sorted(paths):
        if path.is_file():
            print(path.read_text(errors="replace"))


notices("Python", [Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"])
ffmpeg = next(Path("dist/engine/crate-worker/_internal/imageio_ffmpeg/binaries").glob("ffmpeg-*"))
print(subprocess.check_output([ffmpeg, "-L"], text=True, stderr=subprocess.STDOUT))
print("https://ffmpeg.org/download.html | https://github.com/imageio/imageio-ffmpeg")
print("The GNU General Public License v2 is included under mutagen below.")
print("\nPython build environment (includes build and test dependencies)")
for package in sorted(distributions(), key=lambda item: item.name.lower()):
    files = [f.locate() for f in package.files or []
             if f.name.upper().startswith(("LICENSE", "COPYING", "NOTICE"))]
    if files:
        notices(f"{package.name} {package.version}", files)

cargo = json.loads(subprocess.check_output([
    "cargo", "metadata", "--format-version", "1", "--locked", "--offline",
    "--manifest-path", "native/Cargo.toml", "--filter-platform", "aarch64-apple-darwin",
]))
for crate in cargo["packages"]:
    if crate["source"]:
        root = Path(crate["manifest_path"]).parent
        notices(f"{crate['name']} {crate['version']}", [*root.glob("LICENSE*"), *root.glob("NOTICE*")])
