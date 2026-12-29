"""Run the release installer with a local test bundle and an isolated home."""
import hashlib
import os
import platform
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(
    platform.system() != "Darwin" or platform.machine() != "arm64" or os.getuid() == 0,
    reason="The installer targets Apple silicon macOS user accounts.",
)


def test_install_update_and_bad_download_preserve_existing_files(tmp_path):
    import plistlib

    app = tmp_path / "Crate.app"
    exe = app / "Contents/MacOS/Crate"
    worker = app / "Contents/Resources/crate-worker/crate-worker"
    for path in (exe, worker):
        path.parent.mkdir(parents=True)
        shutil.copy("/usr/bin/true", path)
    info = app / "Contents/Info.plist"
    shutil.copy(ROOT / "swift/Info.plist", info)
    version = plistlib.loads(info.read_bytes())["CFBundleShortVersionString"]
    subprocess.run(["codesign", "--force", "--sign", "-", app], check=True)
    archive = tmp_path / "download.zip"
    subprocess.run(["ditto", "-c", "-k", "--keepParent", app, archive], check=True)
    script = (ROOT / "scripts/install-release.sh.in").read_text()
    script = script.replace("@VERSION@", version).replace("@SHA256@", hashlib.sha256(archive.read_bytes()).hexdigest())
    # Stub only the transfer, leaving the installer's real checksum and signature checks in place.
    script = 'curl() { cp "$ARCHIVE" "${!#}"; }\n' + script
    home = tmp_path / "Test Home"
    installed = home / "Applications/Crate.app"

    def install():
        return subprocess.run(["/bin/bash"], env={"HOME": str(home), "ARCHIVE": str(archive)},
                              input=script, text=True, capture_output=True)

    install().check_returncode()
    assert (installed / exe.relative_to(app)).is_file()
    marker = installed / "old"
    marker.touch()
    install().check_returncode()
    assert not marker.exists()
    marker.touch()
    archive.write_bytes(b"truncated")
    failed = install()
    assert failed.returncode != 0 and "checksum mismatch" in failed.stderr
    assert marker.exists()
    (installed / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "other.app"}))
    assert "different app" in install().stderr
    assert list(installed.parent.iterdir()) == [installed]
