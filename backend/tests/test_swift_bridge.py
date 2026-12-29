"""The Swift client's reviewed import path, with no real downloads or DB changes."""
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from app import artwork, local_catalog, rekordbox_sync, soundcloud_downloader, swift_bridge
from app.soundcloud_config import AppConfig
from app.soundcloud_downloader import DownloadEntry, DownloadResult
from tests.test_import_analysis import _accented_ticks
from tests.test_artwork import PNG, COVER_URL


def test_local_recovery_art_grid_and_cue_policy(tmp_path, monkeypatch):
    folder = tmp_path / "target"
    folder.mkdir()
    local = folder / "Clown Shoes [2423373312].wav"
    _accented_ticks(local, 127)
    original = local.read_bytes()
    monkeypatch.setattr(swift_bridge, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(swift_bridge, "load_config", lambda: AppConfig(output_dir=str(folder)))
    load = local_catalog.load_catalog
    monkeypatch.setattr(local_catalog, "load_catalog", lambda **kw: load(home=tmp_path, **kw))
    monkeypatch.setattr(soundcloud_downloader, "download_entries", lambda *a, **kw: pytest.fail("attempted download"))
    monkeypatch.setattr(soundcloud_downloader, "collect_download_plan", lambda *a: pytest.fail("attempted extraction"))
    monkeypatch.setattr(artwork, "_public_metadata", lambda _: {"thumbnail_url": COVER_URL, "author_name": "Brunello"})
    monkeypatch.setattr(artwork, "_download", lambda _: PNG)
    plan = swift_bridge.resolve({"url": "https://api.soundcloud.com/tracks/2423373312"})
    assert plan["entries"][0]["existing"]
    exports = []
    for flag, opt in [({}, False), ({"hot_cues": True}, True), ({"hot_cues": "false"}, False)]:
        result = swift_bridge.prepare(dict(plan=plan, **flag))
        assert result["failures"] == []
        feature, = result["features"]
        assert feature["camelot_key"] and abs(feature["bpm"] - 127) < 0.02
        assert bool(feature["cue_hints"]) == opt
        xml = ElementTree.parse(Path(result["export_dir"]) / "rekordbox-import.xml")
        assert xml.find(".//TEMPO") is not None
        marks = xml.findall(".//POSITION_MARK")
        assert bool(marks) == opt
        assert all(mark.attrib["Num"] != "-1" for mark in marks)
        exports.append(result["export_dir"])
    assert len(set(exports)) == 3
    assert local.read_bytes() == original
    assert artwork.cached_cover(local, "2423373312").is_file()


def test_mixed_import_preserves_reviewed_order(tmp_path, monkeypatch):
    folder = tmp_path / "downloads"
    folder.mkdir()
    _accented_ticks(folder / "Cached [100002].wav", 124)
    monkeypatch.setattr(swift_bridge, "load_config", AppConfig)
    load = local_catalog.load_catalog
    monkeypatch.setattr(local_catalog, "load_catalog", lambda **kw: load(home=tmp_path, **kw))
    monkeypatch.setattr(artwork, "_public_metadata", lambda _: {})

    def provide(entries, **kw):
        assert [e.id for e in entries] == ["100001", "100003"]
        assert entries[1].downloadable is False
        path = folder / "New [100001].wav"
        _accented_ticks(path, 128)
        return [DownloadResult(entries[0], True, (path,)), DownloadResult(entries[1], False, error="Unavailable")]

    monkeypatch.setattr(soundcloud_downloader, "download_entries", provide)
    plan = {"title": "Test", "folder": folder, "entries": [
        asdict(DownloadEntry(f"https://soundcloud.com/u/t{i}", str(100000+i), downloadable=i != 3))
        for i in (1, 2, 3)
    ]}
    result = swift_bridge.prepare({"plan": plan})
    assert [x["source_id"] for x in result["features"]] == ["100001", "100002"]
    assert result["failures"][0]["entry"]["id"] == "100003"


def test_sync_requires_explicit_opt_in(monkeypatch):
    from dataclasses import dataclass

    @dataclass
    class Result:
        mode: str

    monkeypatch.setattr(rekordbox_sync, "push_tracks_to_playlist", lambda items, **kw: Result(kw["cue_mode"]))
    payload = {"features": [], "playlist_name": "Set"}
    assert swift_bridge.sync(payload)["mode"] == "off"
    assert swift_bridge.sync(dict(payload, hot_cues="true"))["mode"] == "off"
    assert swift_bridge.sync(dict(payload, hot_cues=True))["mode"] == "fill"


def test_rekordbox_cover_thumbnails_and_existing_image(tmp_path, monkeypatch):
    import sys
    if sys.platform != "darwin":
        pytest.skip("Rekordbox thumbnail generation uses macOS sips")
    path = tmp_path / "track [123456].mp3"
    path.write_bytes(b"placeholder")
    monkeypatch.setattr(artwork, "_download", lambda _: PNG)
    artwork.prepare_cover(path, "123456", COVER_URL)
    db = SimpleNamespace(share_directory=tmp_path)
    content = SimpleNamespace(ImagePath=None)
    rekordbox_sync._publish_artwork(db, content, path, "123456")
    assert content.ImagePath.startswith("/PIONEER/Artwork/")
    cover = tmp_path / content.ImagePath.lstrip("/")
    assert cover.is_file() and cover.with_name("artwork_m.jpg").is_file() and cover.with_name("artwork_s.jpg").is_file()
    content.ImagePath = "manual.jpg"
    rekordbox_sync._publish_artwork(db, content, path, "123456")
    assert content.ImagePath == "manual.jpg"


def test_prepare_can_export_locally_without_rekordbox(tmp_path, monkeypatch):
    local = tmp_path / "Song [555555].wav"
    _accented_ticks(local, 125)
    load = local_catalog.load_catalog
    monkeypatch.setattr(local_catalog, "load_catalog", lambda **kw: load(home=tmp_path, **kw))
    monkeypatch.setattr(swift_bridge, "load_config", AppConfig)
    monkeypatch.setattr(artwork, "prepare_cover", lambda *args: "")
    monkeypatch.setattr(soundcloud_downloader, "download_entries", lambda *a, **kw: pytest.fail("download"))

    def unavailable():
        raise FileNotFoundError("No library installed")

    monkeypatch.setattr(rekordbox_sync, "Rekordbox6Database", unavailable)
    plan = dict(title="Offline", folder=tmp_path, entries=[
        {"url": "https://soundcloud.com/example/song", "id": "555555"},
    ])
    result = swift_bridge.prepare({"plan": plan, "reuse_registered": True})
    assert result["features"][0]["path"] == str(local)
    assert (Path(result["export_dir"]) / "playlist.m3u8").is_file()
