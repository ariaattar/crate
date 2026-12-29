"""Local discovery and publication are tested only on disposable audio fixtures."""

import errno
import json
import subprocess
from dataclasses import fields

import imageio_ffmpeg
import pytest

from app import local_catalog
from app.audio_features import TrackFeatures
from app.local_catalog import CatalogIndex, load_catalog
from app.soundcloud_downloader import DownloadEntry

TRACK_ID = "2423373312"
TRACK_URL = "https://soundcloud.com/brunellobeats/clown-shoes"
TRACK_NAME = f"Clown Shoes [{TRACK_ID}].mp3"
ENTRY = DownloadEntry(TRACK_URL, TRACK_ID, "Clown Shoes", downloadable=False)


@pytest.fixture(scope="module")
def silent_mp3(tmp_path_factory):
    path = tmp_path_factory.mktemp("fixture") / TRACK_NAME
    subprocess.run([
        imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error",
        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "0.2",
        "-codec:a", "libmp3lame", str(path),
    ], check=True)
    return path.read_bytes()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return path


def audio(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_old_catalog_prefers_downloads_and_matches_direct_permalinks(tmp_path, silent_mp3):
    local = audio(tmp_path / "Downloads/SoundCloud.app_Set" / TRACK_NAME, silent_mp3)
    dev = audio(tmp_path / "repo/backend/downloads/performance" / TRACK_NAME, silent_mp3)
    save(tmp_path / ".config/crate-desktop/library.json", {
        "tracks": [
            {"path": str(dev), "source_id": TRACK_ID, "camelot_key": "10A"},
            {"path": str(local), "source_id": TRACK_ID, "camelot_key": "9A", "bpm": 125,
             "cue_hints": [{"name": "Intro"}]},
        ],
        "sources": {TRACK_ID: TRACK_URL + "?secret=value"},
    })
    catalog = load_catalog(home=tmp_path)
    assert len(catalog) == 1
    row = catalog[0]
    assert set(row) == {f.name for f in fields(TrackFeatures)}
    assert row["path"] == str(local) and row["title"] == "Clown Shoes"
    assert row["camelot_key"] == "9A" and row["bpm"] == 125 and row["cue_hints"] == []
    assert row["source_url"] == TRACK_URL
    index = CatalogIndex(catalog)
    assert index.match(TRACK_ID) is row
    assert index.match(url=TRACK_URL + "/?si=xyz#t=32") is row
    assert index.match(url=TRACK_URL.replace("://", "://m.")) is row
    assert index.match(url="https://api-v2.soundcloud.com/tracks/" + TRACK_ID) is row
    assert index.match("999", TRACK_URL) is None
    assert index.match(url="https://soundcloud.com/some-other-account/clown-shoes") is None
    assert index.match(url="https://soundcloud.com/brunellobeats/likes") is None
    assert index.match(url=TRACK_URL.replace("soundcloud.com", "example.org")) is None


def test_swift_and_managed_folders_without_mutating_config(tmp_path, silent_mp3):
    base = tmp_path / ".config/soundcloud-dl"
    out = tmp_path / "Configured"
    sync = tmp_path / "Other playlist"
    reviewed = tmp_path / "Reviewed"
    save(base / "config.json", {"output_dir": "~/Configured"})
    save(base / "sync/a.json", {"target_dir": str(sync)})
    save(base / "sync/b.json", {"target_dir": str(sync)})
    audio(out / "Configured [100].mp3", silent_mp3)
    audio(sync / "Sync [101].mp3", silent_mp3)
    audio(reviewed / "Reviewed [102].mp3", silent_mp3)
    audio(out / "No SoundCloud ID.mp3", silent_mp3)
    audio(out / "nested/Unrelated [105].mp3", silent_mp3)
    audio(out / "Empty [106].mp3", b"")
    audio(out / "Not audio [107].txt", b"not audio")
    file = audio(tmp_path / "Imported/song.mp3", silent_mp3)
    save(tmp_path / "Library/Application Support/Crate Swift/library.json", {"jobs": [
        {"features": [
            {"path": str(file), "source_id": "103", "source_url": TRACK_URL, "bpm": 128},
            {"path": str(tmp_path / "lost.mp3"), "source_id": "104"},
        ]},
    ]})
    catalog = load_catalog(home=tmp_path, extra_folders=(reviewed,))
    assert {t["source_id"] for t in catalog} == {"100", "101", "102", "103"}
    assert CatalogIndex(catalog).match(url=TRACK_URL)["bpm"] == 128
    assert all(set(row) == {f.name for f in fields(TrackFeatures)} for row in catalog)
    json.dumps(catalog, allow_nan=False)


def test_interrupted_job_with_renamed_local_copy(tmp_path, silent_mp3):
    file = audio(tmp_path / "Old import" / "Renamed.mp3", silent_mp3)
    save(tmp_path / ".config/crate-desktop/library.json", {
        "download_outcomes": [
            {"id": TRACK_ID, "url": TRACK_URL, "paths": [str(file)], "title": "Clown Shoes"},
            {"id": "42", "url": TRACK_URL, "paths": ["~missing-user/no.mp3"]},
        ],
    })
    index = CatalogIndex(load_catalog(home=tmp_path))
    row = index.match(url=TRACK_URL)
    assert row["source_id"] == TRACK_ID and row["title"] == "Clown Shoes"
    dest = index.reuse(DownloadEntry(TRACK_URL), tmp_path / "Reviewed")
    assert dest.name == TRACK_NAME and dest.read_bytes() == silent_mp3


def test_corrupt_and_absent_indexes_untouched(tmp_path):
    assert load_catalog(home=tmp_path) == []
    assert not list(tmp_path.iterdir())
    broken = save(tmp_path / ".config/soundcloud-dl/config.json", {})
    broken.write_text("{")
    save(tmp_path / ".config/crate-desktop/library.json", {"tracks": [None, {"path": 12}]})
    assert load_catalog(home=tmp_path) == []
    assert broken.read_text() == "{" and not broken.with_suffix(".broken.json").exists()


def test_reuse_is_verified_and_independent(tmp_path, silent_mp3):
    local = audio(tmp_path / "Downloads/SoundCloud.app_Set" / TRACK_NAME, silent_mp3)
    index = CatalogIndex(load_catalog(home=tmp_path))
    target = tmp_path / "Reviewed"
    assert index.reuse(DownloadEntry(TRACK_URL, "999"), target) is None
    assert not target.exists()
    assert index.reuse(ENTRY, local.parent) == local
    path = index.reuse(ENTRY, target)
    assert path == target / TRACK_NAME and path.read_bytes() == silent_mp3
    assert not path.samefile(local)
    assert index.reuse(ENTRY, target) == path
    assert list(target.iterdir()) == [path]
    path.write_bytes(b"modified")
    assert local.read_bytes() == silent_mp3


def test_invalid_local_audio_never_published(tmp_path):
    local = audio(tmp_path / "Downloads/SoundCloud.app_Set" / TRACK_NAME, b"not mp3")
    index = CatalogIndex(load_catalog(home=tmp_path))
    target = tmp_path / "Reviewed"
    with pytest.raises(ValueError):
        index.reuse(ENTRY, target)
    assert not target.exists() or not list(target.iterdir())
    with pytest.raises(ValueError):
        index.reuse(ENTRY, local.parent)
    assert local.read_bytes() == b"not mp3"


@pytest.mark.parametrize("existing", ["invalid", "empty", "symlink"])
def test_collision_never_overwrites_existing_file(tmp_path, silent_mp3, existing):
    local = audio(tmp_path / "Downloads/SoundCloud.app_Set" / TRACK_NAME, silent_mp3)
    index = CatalogIndex(load_catalog(home=tmp_path))
    dest = tmp_path / "Reviewed" / TRACK_NAME
    dest.parent.mkdir()
    if existing == "symlink":
        dest.symlink_to(local)
    else:
        dest.write_bytes(b"" if existing == "empty" else b"invalid")
    before = dest.read_bytes()
    with pytest.raises((OSError, ValueError)):
        index.reuse(ENTRY, dest.parent)
    assert dest.read_bytes() == before and local.read_bytes() == silent_mp3
    assert dest.is_symlink() == (existing == "symlink")


def test_removable_volume_without_link_support(tmp_path, silent_mp3, monkeypatch):
    source = audio(tmp_path / "Downloads/SoundCloud.app_Set" / TRACK_NAME, silent_mp3)
    index = CatalogIndex(load_catalog(home=tmp_path))

    def unsupported(*args):
        raise OSError(errno.ENOTSUP, "operation not supported")

    monkeypatch.setattr(local_catalog.os, "link", unsupported)
    result = index.reuse(ENTRY, tmp_path / "Reviewed")
    assert result.read_bytes() == source.read_bytes() and not source.samefile(result)
