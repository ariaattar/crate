from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from pyrekordbox import Rekordbox6Database
from pyrekordbox.db6 import tables
from pyrekordbox.db6.registry import RekordboxAgentRegistry
from sqlalchemy import MetaData, create_engine
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Session

from app import swift_bridge as bridge
from app import rekordbox_sync as sync
from app.audio_features import TrackFeatures
from app.rekordbox_sync import _add_content_with_string_id, _get_or_add_artist


class SqliteRekordbox:
    """Exercise upstream creation helpers and real ORM flushes without a user DB."""

    add_content = Rekordbox6Database.add_content
    add_artist = Rekordbox6Database.add_artist
    add_to_playlist = Rekordbox6Database.add_to_playlist

    def __init__(self, session):
        self.db_directory = None
        self.session = session
        self.query = session.query
        self.add = session.add
        self.flush = session.flush
        self.commit = session.commit
        self.close = session.close
        self.registry = RekordboxAgentRegistry(self)
        self.next_id = 200

    def generate_unused_id(self, table, is_28_bit=True, id_field_name="ID"):
        self.next_id += 1
        return self.next_id

    def get_artist(self, **filters):
        return self.query(tables.DjmdArtist).filter_by(**filters)

    def get_content(self, **filters):
        return self.query(tables.DjmdContent).filter_by(**filters)

    def get_playlist(self, **filters):
        query = self.query(tables.DjmdPlaylist).filter_by(**filters)
        return query.one_or_none() if "ID" in filters else query

    def get_playlist_songs(self, **filters):
        return self.query(tables.DjmdSongPlaylist).filter_by(**filters)

    def get_menu_items(self, **filters):
        return SimpleNamespace(one=lambda: SimpleNamespace(rb_local_usn=10))

    def get_device(self):
        return SimpleNamespace(
            first=lambda: SimpleNamespace(ID="device-1", MasterDBID="master-1")
        )


@pytest.fixture
def db():
    metadata = MetaData()
    for table in tables.Base.metadata.sorted_tables:
        copied = table.to_metadata(metadata)
        # Optional Rekordbox fields are irrelevant to identity-map sorting.
        for column in copied.columns:
            if not column.primary_key:
                column.nullable = True
    engine = create_engine("sqlite:///:memory:")
    metadata.create_all(engine)
    try:
        with Session(engine, expire_on_commit=False) as session:
            yield SqliteRekordbox(session)
    finally:
        engine.dispose()


@pytest.mark.parametrize("kind", ["artist", "content"])
def test_existing_and_new_rekordbox_rows_commit_together(db, tmp_path, kind):
    if kind == "artist":
        existing = tables.DjmdArtist.create(ID="100", Name="Existing")
    else:
        existing = tables.DjmdContent.create(
            ID="100", Title="Existing", FolderPath=str(tmp_path / "existing.mp3")
        )
    db.add(existing)
    db.session.commit()
    db.session.expunge_all()
    existing = db.session.get(type(existing), "100")

    if kind == "artist":
        new = _get_or_add_artist(db, "New")
        existing.Name = "Existing updated"
        new.Name = "New updated"
    else:
        path = tmp_path / "new.mp3"
        path.write_bytes(b"mp3")
        item = TrackFeatures(
            path=str(path), title="New", artist="", duration_sec=180,
            sample_rate=44100, bpm=128, musical_key="Dm", camelot_key="7A",
            key_confidence=0.8, loudness_dbfs=-10, peak_dbfs=-0.1,
            energy=8, first_downbeat_sec=0.5, cue_hints=[],
        )
        new = _add_content_with_string_id(db, path, item)
        existing.Title = "Existing updated"
        new.Title = "New updated"

    # Updating both persistent states reproduces the int/str primary-key sort
    # failure; checking only IDs after a single INSERT would miss the crash.
    db.session.commit()
    assert isinstance(new.ID, str)
    if kind == "artist":
        assert _get_or_add_artist(db, "New updated") is new
    else:
        assert isinstance(new.MasterSongID, str)
        assert isinstance(new.rb_file_id, str)
        assert db.get_content(FolderPath=item.path).one() is new


def test_bridge_reports_sqlalchemy_errors_as_json(monkeypatch, capsys):
    def fail(_args):
        raise InvalidRequestError("Could not sort objects by primary key")

    from io import StringIO

    monkeypatch.setattr(bridge, "sync", fail)
    monkeypatch.setattr(bridge.sys, "argv", ["worker", "sync"])
    monkeypatch.setattr(bridge.sys, "stdin", StringIO("{}"))

    assert bridge.main() == 1
    output = capsys.readouterr()
    event = json.loads(output.out)
    assert event["event"] == "error"
    assert "Could not sort objects by primary key" in event["message"]
    assert output.err == ""


@pytest.mark.parametrize("initial,source,expected", [
    ([], ["c", "a", "b"], ["c", "a", "b"]),
    (["a", "b", "c"], ["c", "a", "b"], ["c", "a", "b"]),
    (["manual", "a", "other", "b", "c"], ["c", "a", "b"], ["manual", "c", "other", "a", "b"]),
    (["a", "manual", "b"], ["c", "a", "b"], ["c", "manual", "a", "b"]),
    (["a", "b", "a", "c"], ["c", "a", "b", "c"], ["c", "a", "a", "b"]),
])
def test_sync_restores_source_order_without_removing_manual_tracks_or_duplicates(
    db, tmp_path, monkeypatch, initial, source, expected
):
    features = {}
    for content_id in set(initial + source):
        path = tmp_path / f"{content_id}.mp3"
        path.write_bytes(b"mp3")
        db.add(tables.DjmdContent.create(ID=content_id, Title=content_id, FolderPath=str(path)))
        features[content_id] = TrackFeatures(
            path=str(path), title=content_id, artist="", duration_sec=180,
            sample_rate=44100, bpm=128, musical_key="", camelot_key="",
            key_confidence=0, loudness_dbfs=-10, peak_dbfs=-0.1,
            energy=8, first_downbeat_sec=0.5, cue_hints=[],
        )
    for playlist_id in ["target", "untouched"]:
        db.add(tables.DjmdPlaylist.create(ID=playlist_id, Name=playlist_id, Attribute=0, ParentID="root"))
        for index, content_id in enumerate(initial, 1):
            db.add(tables.DjmdSongPlaylist.create(ID=f"{playlist_id}-{index}", PlaylistID=playlist_id,
                                                ContentID=content_id, TrackNo=index))
    db.add(tables.DjmdCue.create(ID="manual-cue", ContentID=source[0], Comment="My manual cue", Kind=1, InMsec=1234))
    db.commit()
    backups = []
    monkeypatch.setattr(sync, "rekordbox_running", lambda: False)
    monkeypatch.setattr(sync, "backup_rekordbox", lambda directory: backups.append(True) or tmp_path)
    monkeypatch.setattr(sync, "Rekordbox6Database", lambda: db)

    def playlist_order(playlist_id):
        rows = db.get_playlist_songs(PlaylistID=playlist_id).order_by(tables.DjmdSongPlaylist.TrackNo).all()
        assert [row.TrackNo for row in rows] == list(range(1, len(rows) + 1))
        return [row.ContentID for row in rows]

    for attempt in range(2):
        result = sync.push_tracks_to_playlist([features[id_] for id_ in source],
                                             playlist_name="target", playlist_id="target",
                                             create_playlist=False, cue_mode="off")
        assert playlist_order("target") == expected
        assert playlist_order("untouched") == initial
        cue = db.query(tables.DjmdCue).one()
        assert (cue.ID, cue.Comment, cue.InMsec) == ("manual-cue", "My manual cue", 1234)
        if attempt:
            assert result.added_to_playlist == 0
            assert result.reordered_in_playlist == 0
    assert len(backups) == 2


@pytest.fixture
def overlap(db, tmp_path, monkeypatch):
    """Two historical copies, a broken row, and an unrelated ID sharing digits."""
    from app import artwork, local_catalog, soundcloud_downloader, swift_bridge
    from app.soundcloud_config import AppConfig
    from tests.test_import_analysis import _accented_ticks

    def register(content_id, folder, source_id="123456", *, deleted=False):
        path = tmp_path / folder / f"Song [{source_id}].wav"
        path.parent.mkdir()
        if folder != "missing":
            _accented_ticks(path, 127)
        db.add(tables.DjmdContent.create(
            ID=content_id, Title="Hand edited", FolderPath=str(path), Commnt="My rating",
            BPM=12900, rb_local_deleted=deleted, ImagePath="/manual.jpg",
        ))
        return path

    popular = register("201", "likes")
    alternate = register("202", "old")
    register("203", "missing")
    register("204", "unrelated", "9123456")
    register("205", "deleted", deleted=True)
    for playlist_id, contents in {
        "likes": ["201", "204"], "favorites": ["201"], "house": ["202"],
        "broken": ["203"], "target": [], "deleted": ["205"],
    }.items():
        db.add(tables.DjmdPlaylist.create(ID=playlist_id, Name=playlist_id, Attribute=0, ParentID="root"))
        for i, content_id in enumerate(contents, 1):
            db.add(tables.DjmdSongPlaylist.create(ID=f"{playlist_id}-{i}", PlaylistID=playlist_id,
                                                  ContentID=content_id, TrackNo=i))
    db.add(tables.DjmdCue.create(ID="my-cue", ContentID="201", Kind=1, Comment="Intro", InMsec=1250))
    db.commit()

    db.next_id = 300
    db.get_key = lambda **kw: db.query(tables.DjmdKey).filter_by(**kw)
    db.get_cue = lambda **kw: db.query(tables.DjmdCue).filter_by(**kw)
    monkeypatch.setattr(sync, "rekordbox_running", lambda: False)
    monkeypatch.setattr(sync, "backup_rekordbox", lambda directory: tmp_path / "backup")
    monkeypatch.setattr(sync, "Rekordbox6Database", lambda: db)
    monkeypatch.setattr(swift_bridge, "load_config", AppConfig)
    monkeypatch.setattr(artwork, "prepare_cover", lambda *a: "")
    monkeypatch.setattr(local_catalog, "load_catalog", lambda **kw: [])
    monkeypatch.setattr(soundcloud_downloader, "download_entries",
                        lambda *a, **kw: pytest.fail("Unexpected download"))
    return SimpleNamespace(popular=popular, alternate=alternate, folder=tmp_path / "requested",
                           plan=dict(title="House finds", folder=tmp_path / "requested",
                                     playlist_id="target", playlist_name="target",
                                     entries=[{"id": "123456", "title": "Song",
                                               "url": "https://soundcloud.com/artist/song"}]))


@pytest.mark.parametrize("target, preferred", [
    ("house", "alternate"), ("target", "popular"), ("broken", "popular"), ("deleted", "popular"),
])
def test_prepare_reuses_registered_audio_in_place(target, preferred, overlap, monkeypatch):
    from app import audio_features, swift_bridge

    selected = getattr(overlap, preferred)
    original = selected.read_bytes()
    monkeypatch.setattr(audio_features, "write_id3_tags",
                        lambda *a: pytest.fail("Reused audio was retagged"))
    plan = dict(overlap.plan, playlist_id=target, entries=overlap.plan["entries"] * 2)
    result = swift_bridge.prepare({"plan": plan, "reuse_registered": True})
    assert not result["failures"]
    feature, = result["features"]
    assert feature["path"] == str(selected)
    assert selected.read_bytes() == original
    assert not list(overlap.folder.glob("*.wav"))
    assert not list(overlap.folder.glob("*.mp3"))


def test_repeated_sync_prefers_existing_membership_and_preserves_manual_data(db, overlap):
    from app import swift_bridge

    data = swift_bridge.prepare({"plan": overlap.plan, "reuse_registered": True})
    original, = data["features"]
    alternate = dict(original, path=str(overlap.alternate))
    for target, expected in [("target", 1), ("target", 0), ("house", 0)]:
        result = swift_bridge.sync({
            "features": [alternate, original], "playlist_name": target, "playlist_id": target,
        })
        assert result["playlist_id"] == target
        assert result["added_to_collection"] == 0
        assert result["added_to_playlist"] == expected
        song = db.get_playlist_songs(PlaylistID=target).one()
        assert song.ContentID == ("202" if target == "house" else "201")
    assert db.get_content().count() == 5
    assert db.get_cue().one().InMsec == 1250
    for track in db.get_content():
        assert (track.Title, track.BPM, track.Commnt, track.ImagePath) == (
            "Hand edited", 12900, "My rating", "/manual.jpg",
        )


def test_same_new_track_in_two_folders_registers_only_once(db, overlap, tmp_path):
    from app import swift_bridge
    from app.audio_features import analyze_file
    from app.soundcloud_common import features_to_dict

    files = []
    for subfolder in ("set-a", "set-b"):
        location = tmp_path / subfolder / "Song [888888].wav"
        location.parent.mkdir()
        location.write_bytes(overlap.popular.read_bytes())
        files.append(features_to_dict(analyze_file(location)))
    for attempt in (0, 1):
        result = swift_bridge.sync({
            "features": files[attempt:], "playlist_name": "target", "playlist_id": "target",
        })
        assert result["added_to_collection"] == result["added_to_playlist"] == 1 - attempt
        record = db.get_playlist_songs(PlaylistID="target").one()
        assert db.get_content(ID=record.ContentID).one().FolderPath == files[0]["path"]
        assert db.get_content().count() == 6


def test_explicit_replacement_keeps_selected_version_and_other_playlists(db, overlap, tmp_path):
    from app import swift_bridge
    from tests.test_import_analysis import _accented_ticks

    original = overlap.popular.read_bytes()
    selected = tmp_path / "My alternate version.wav"
    _accented_ticks(selected, 120)
    result = swift_bridge.prepare({
        "plan": overlap.plan, "reuse_registered": True, "replacement": str(selected),
    })
    row, = result["features"]
    assert row["local_replacement"] is True
    assert row["bpm"] == pytest.approx(120, abs=0.1)
    assert row["path"] != str(overlap.popular)
    for attempt in (0, 1):
        pushed = swift_bridge.sync({
            "features": [row], "playlist_name": "target", "playlist_id": "target",
        })
        assert pushed["added_to_playlist"] == pushed["added_to_collection"] == 1 - attempt
        current = db.get_playlist_songs(PlaylistID="target").one()
        assert db.get_content(ID=current.ContentID).one().FolderPath == row["path"]
    assert overlap.popular.read_bytes() == original
    assert db.get_playlist_songs(PlaylistID="favorites").one().ContentID == "201"
    assert db.get_playlist_songs(PlaylistID="house").one().ContentID == "202"


def test_new_playlist_reuses_likes_grid_without_decoding_again(overlap, monkeypatch):
    from app import audio_features, swift_bridge

    first = audio_features.analyze_file(overlap.popular, generate_cues=True)
    assert first.cue_hints
    monkeypatch.setattr(audio_features, "_analyze_uncached",
                        lambda *a, **kw: pytest.fail("Decoded a known recording twice"))
    result = swift_bridge.prepare({"plan": overlap.plan, "reuse_registered": True})
    assert not result["failures"]
    item, = result["features"]
    assert item["path"] == str(overlap.popular)
    assert item["bpm"] == first.bpm
    assert item["camelot_key"] == first.camelot_key
    assert item["first_downbeat_sec"] == first.first_downbeat_sec
    assert not item["cue_hints"]
