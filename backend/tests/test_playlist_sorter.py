"""Integration tests against an isolated, unencrypted SQLite fixture."""

import subprocess
import sys
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree

import pytest
from pyrekordbox.db6 import database, tables
from sqlalchemy import MetaData, event

from app import playlist_sorter as sorter


@pytest.fixture()
def library(tmp_path, monkeypatch):
    # Use the upstream playlist, XML, rollback and change tracking code without
    # discovering or connecting to any configured Rekordbox installation.
    monkeypatch.setattr(database, "get_config", lambda *_: {})
    monkeypatch.setattr(database, "get_rekordbox_pid", lambda: 0)
    monkeypatch.setattr(sorter, "rekordbox_running", lambda: False)
    path = tmp_path / "master.db"
    path.touch()
    (tmp_path / "masterPlaylists6.xml").write_text("<ROOT><PLAYLISTS/></ROOT>")

    def connect():
        return database.Rekordbox6Database(path=path, unlock=False)

    monkeypatch.setattr(sorter, "Rekordbox6Database", connect)
    with connect() as db:
        schema = MetaData()
        for source in tables.Base.metadata.sorted_tables:
            table = source.to_metadata(schema)
            for column in table.columns:
                if not column.primary_key:
                    column.nullable = True
        schema.create_all(db.engine)
        db.session.add_all([
            tables.AgentRegistry.create(
                registry_id="localUpdateCount", int_1=42,
                date_1=datetime.now(), date_2=datetime.now(),
            ),
            tables.DjmdArtist.create(ID="5", Name="Sunset"),
            tables.DjmdAlbum.create(ID="6", ImagePath="/PIONEER/Artwork/album.jpg"),
            tables.DjmdKey.create(ID="7", ScaleName="Dm"),
            tables.DjmdContent.create(
                ID="1", Title="Echo", ArtistID="5", KeyID="7", BPM=12750,
                Length=240, FolderPath="/tracks/echo.mp3", AlbumID="6",
            ),
            tables.DjmdContent.create(
                ID="2", FolderPath="/tracks/daylight.mp3",
                Commnt="soundcloud-dl | https://example.org | 11B | energy 6/10",
            ),
            tables.DjmdContent.create(ID="3", Title="Existing"),
            tables.DjmdContent.create(ID="4", Title="Removed", rb_local_deleted=1),
            tables.DjmdCue.create(ID="cue", ContentID="1", Comment="Manual", InMsec=900),
        ])
        for pid, name, parent, kind in [
            ("10", "SoundCloud", "root", 1),
            ("11", "Likes", "10", 0),
            ("12", "Indie", "root", 0),
            ("13", "Smart", "root", 4),
            ("14", "House", "10", 0),
            ("100000", "Reserved", "root", 0),
        ]:
            db.session.add(tables.DjmdPlaylist.create(
                ID=pid, Name=name, ParentID=parent, Attribute=kind,
            ))
        for pid, tracks in [("11", ["2", "1", "4", "2"]), ("12", ["3"])]:
            for i, track in enumerate(tracks, 1):
                db.session.add(tables.DjmdSongPlaylist.create(
                    ID=f"{pid}-{i}", PlaylistID=pid, ContentID=track, TrackNo=i,
                ))
        db.session.commit()
    return connect


def test_read_only_queue_in_order_with_metadata(library, monkeypatch, tmp_path):
    monkeypatch.setattr(sorter, "rekordbox_running", lambda: True)
    assert sorter.list_playlists() == [
        {"id": "12", "name": "Indie", "path": "Indie", "song_count": 1},
        {"id": "14", "name": "House", "path": "SoundCloud / House", "song_count": 0},
        {"id": "11", "name": "Likes", "path": "SoundCloud / Likes", "song_count": 3},
    ]
    tracks = sorter.playlist_tracks("11")
    assert [t["id"] for t in tracks] == ["2", "1", "2"]
    assert tracks[0]["title"] == "daylight"
    assert tracks[0]["camelot_key"] == "11B"
    assert tracks[1] == {
        "id": "1", "title": "Echo", "artist": "Sunset", "path": "/tracks/echo.mp3",
        "duration_sec": 240, "bpm": 127.5, "camelot_key": "7A",
        "artwork_path": str(tmp_path / "share/PIONEER/Artwork/album.jpg"),
    }
    assert not (tmp_path / "backups").exists()


def test_batch_append_preserves_order_likes_cues_and_retries(library, tmp_path):
    before = (tmp_path / "master.db").read_bytes()
    xml = (tmp_path / "masterPlaylists6.xml").read_bytes()
    assignments = [
        {"track_id": "2", "playlist_id": "12"},
        {"track_id": "1", "playlist_name": "Tech House"},
        {"track_id": "3", "playlist_id": "12"},
        {"track_id": "1", "playlist_name": "indie"},
        {"track_id": "2", "playlist_name": " Tech HOUSE "},
        {"track_id": "2", "playlist_id": "12"},
    ]
    result = sorter.apply_assignments(assignments)
    backup = Path(result["backup_dir"])
    assert (result["added"], result["created"], result["skipped"]) == (4, 1, 2)
    assert (backup / "master.db").read_bytes() == before
    assert (backup / "masterPlaylists6.xml").read_bytes() == xml
    assert [t["id"] for t in sorter.playlist_tracks("11")] == ["2", "1", "2"]
    assert [t["id"] for t in sorter.playlist_tracks("12")] == ["3", "2", "1"]
    new_id = next(p["id"] for p in sorter.list_playlists() if p["name"] == "Tech House")
    assert [t["id"] for t in sorter.playlist_tracks(new_id)] == ["1", "2"]
    assert sorter.apply_assignments(assignments) == {
        "added": 0, "created": 0, "skipped": len(assignments), "backup_dir": "",
    }
    assert list((tmp_path / "backups").iterdir()) == [backup]
    with library() as db:
        cue = db.get_cue().one()
        assert (cue.Comment, cue.InMsec) == ("Manual", 900)
        assert db.playlist_xml.get(new_id)
        songs = db.get_playlist_songs(PlaylistID=new_id).all()
        assert all(s.rb_local_usn > 42 for s in songs)
        assert db.get_agent_registry(registry_id="localUpdateCount").int_1 == 48


def test_empty_playlist_creation_and_retry(library, tmp_path):
    result = sorter.create_playlist("  House ")
    assert result["name"] == "House"
    assert result["id"] != "14"  # The existing House is inside a folder.
    assert sorter.playlist_tracks(result["id"]) == []
    assert Path(result["backup_dir"], "master.db").is_file()
    assert sorter.create_playlist("house") == {**result, "backup_dir": ""}
    xml = ElementTree.parse(tmp_path / "masterPlaylists6.xml")
    assert len(xml.findall("PLAYLISTS/NODE")) == 1


@pytest.mark.parametrize("invalid", [
    {"track_id": "4", "playlist_id": "12"},
    {"track_id": "999", "playlist_id": "12"},
    {"track_id": "1", "playlist_id": "10"},
    {"track_id": "1", "playlist_id": "13"},
    {"track_id": "1", "playlist_id": "100000"},
    {"track_id": "1", "playlist_id": "999", "playlist_name": "Indie"},
    {"track_id": "1", "playlist_name": " "},
    {"track_id": "1", "playlist_name": "Smart"},
])
def test_invalid_batch_rejected_before_changes(library, tmp_path, invalid):
    with pytest.raises(ValueError):
        sorter.apply_assignments([{"track_id": "1", "playlist_name": "New"}, invalid])
    assert not (tmp_path / "backups").exists()
    assert all(p["name"] != "New" for p in sorter.list_playlists())


def test_running_rekordbox_blocks_writes_before_connecting(monkeypatch):
    monkeypatch.setattr(sorter, "rekordbox_running", lambda: True)
    monkeypatch.setattr(sorter, "Rekordbox6Database", lambda: pytest.fail("connected"))
    with pytest.raises(RuntimeError, match="Close Rekordbox"):
        sorter.create_playlist("Indie")
    with pytest.raises(RuntimeError, match="Close Rekordbox"):
        sorter.apply_assignments([{"track_id": "1", "playlist_id": "12"}])


def test_rollback_if_rekordbox_launches_mid_batch(library, monkeypatch):
    running = iter([False, False, True])
    monkeypatch.setattr(sorter, "rekordbox_running", lambda: next(running))
    with pytest.raises(RuntimeError, match="Close Rekordbox"):
        sorter.apply_assignments([
            {"track_id": "1", "playlist_id": "12"},
            {"track_id": "2", "playlist_name": "New"},
        ])
    assert all(p["name"] != "New" for p in sorter.list_playlists())
    assert [t["id"] for t in sorter.playlist_tracks("12")] == ["3"]


def test_failed_backup_aborts_changes(library, monkeypatch):
    def fail(*args, **kwargs):
        return subprocess.CompletedProcess(args, 1, stderr="disk full")

    monkeypatch.setattr(sorter.subprocess, "run", fail)
    with pytest.raises(OSError, match="disk full"):
        sorter.apply_assignments([{"track_id": "1", "playlist_id": "12"}])
    assert [t["id"] for t in sorter.playlist_tracks("12")] == ["3"]


def test_backup_preserves_sqlite_writer_lock(library, tmp_path):
    with sorter._write_session() as db:
        sorter._backup(db)
        probe = subprocess.run([
            sys.executable, "-c",
            "import sqlite3, sys; sqlite3.connect(sys.argv[1], timeout=0).execute('BEGIN IMMEDIATE')",
            tmp_path / "master.db",
        ], text=True, capture_output=True)
        assert probe.returncode != 0 and "database is locked" in probe.stderr


def test_large_batch_has_bounded_queries(library, monkeypatch):
    ids = [str(i) for i in range(2000, 3001)]
    with library() as db:
        db.session.add_all(tables.DjmdContent.create(ID=i) for i in ids)
        db.session.commit()

    statements = []

    def instrument():
        db = library()
        event.listen(db.engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
        return db

    monkeypatch.setattr(sorter, "Rekordbox6Database", instrument)
    result = sorter.apply_assignments([{"track_id": i, "playlist_id": "12"} for i in ids])
    assert result["added"] == len(ids)
    assert len(statements) < 30
    assert [t["id"] for t in sorter.playlist_tracks("12")] == ["3", *ids]


@pytest.fixture
def duplicates(library):
    """One recording under three IDs, plus a copy identified only by path."""
    with library() as db:
        db.get_content(ID="1").FolderPath = "/likes/Echo [2423373312].mp3"
        db.session.add_all([
            tables.DjmdContent.create(ID="5", FolderPath="/usb/Alternate [2423373312].mp3"),
            tables.DjmdContent.create(ID="6", FolderPath="/a/Echo [2423373312].wav"),
            tables.DjmdContent.create(ID="7", FolderPath="/tracks/daylight.mp3"),
            tables.DjmdContent.create(ID="8", FolderPath="relative/song.mp3"),
            tables.DjmdContent.create(ID="9", FolderPath="relative/song.mp3"),
            tables.DjmdContent.create(
                ID="20", FolderPath="/old/Echo [2423373312].mp3", rb_local_deleted=1,
            ),
            tables.DjmdPlaylist.create(
                ID="15", ParentID="root", Name="Deleted", Attribute=0, rb_local_deleted=1,
            ),
            tables.DjmdCue.create(ID="cue-5", ContentID="5", Comment="Keep", InMsec=56),
            tables.DjmdSongPlaylist.create(
                ID="dead", PlaylistID="14", TrackNo=1, ContentID="5", rb_local_deleted=1,
            ),
        ])
        for pid, start, tracks in [
            ("12", 2, ["5", "7", "5", "6", "8"]),
            ("14", 1, ["20", "9"]),
            ("10", 1, ["5"]), ("13", 1, ["5"]), ("15", 1, ["5"]), ("100000", 1, ["5"]),
        ]:
            for i, track in enumerate(tracks, start):
                db.session.add(tables.DjmdSongPlaylist.create(
                    ID=f"{pid}-{i}", PlaylistID=pid, TrackNo=i, ContentID=track,
                ))
        db.session.commit()
    return library


def test_memberships_match_recording_and_keep_source_occurrences(duplicates, monkeypatch):
    statements = []

    def instrument():
        db = duplicates()
        event.listen(db.engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
        return db

    monkeypatch.setattr(sorter, "Rekordbox6Database", instrument)
    tracks = sorter.playlist_tracks("11", include_memberships=True)
    assert len(statements) == 3
    assert [t["id"] for t in tracks] == ["2", "1", "2"]
    assert tracks[0]["recording_id"] == "/tracks/daylight.mp3"
    assert tracks[0]["memberships"] == [
        {"playlist_id": "11", "track_id": "2"},
        {"playlist_id": "12", "track_id": "7"},
    ]
    assert tracks[0] == tracks[2]
    assert tracks[1]["recording_id"] == "sc:2423373312"
    assert tracks[1]["memberships"] == [
        {"playlist_id": "11", "track_id": "1"},
        {"playlist_id": "12", "track_id": "5"},
        {"playlist_id": "12", "track_id": "6"},
    ]
    indie = sorter.playlist_tracks("12", include_memberships=True)
    assert indie[0]["recording_id"] == "rb:3"
    assert indie[-1]["recording_id"] == "rb:8"
    assert indie[-1]["memberships"] == [{"playlist_id": "12", "track_id": "8"}]


def test_add_once_per_recording_in_existing_and_new_playlists(duplicates):
    assignments = [
        {"track_id": "1", "playlist_id": "12"},
        {"track_id": "2", "playlist_id": "12"},
        {"track_id": "8", "playlist_id": "14"},
        {"track_id": "1", "playlist_id": "14"},
        {"track_id": "5", "playlist_id": "14"},
        {"track_id": "7", "playlist_name": "Other"},
        {"track_id": "2", "playlist_name": "other"},
    ]
    result = sorter.apply_assignments(assignments)
    assert (result["added"], result["skipped"], result["created"]) == (3, 4, 1)
    assert [t["id"] for t in sorter.playlist_tracks("14")] == ["9", "8", "1"]
    other = next(p["id"] for p in sorter.list_playlists() if p["name"] == "Other")
    assert [t["id"] for t in sorter.playlist_tracks(other)] == ["7"]
    assert sorter.apply_assignments(assignments)["skipped"] == len(assignments)


REMOVE_COPY = {"remove": True, "source_id": "11", "playlist_id": "12", "track_id": "5"}


def test_remove_only_reviewed_pairs_and_compact_once(duplicates, tmp_path):
    before = (tmp_path / "master.db").read_bytes()
    assignments = [REMOVE_COPY, REMOVE_COPY, {"track_id": "1", "playlist_id": "14"}]
    result = sorter.apply_assignments(assignments)
    backup = Path(result["backup_dir"])
    assert (backup / "master.db").read_bytes() == before
    assert (result["removed"], result["skipped"], result["added"]) == (1, 1, 1)
    assert [t["id"] for t in sorter.playlist_tracks("11")] == ["2", "1", "2"]
    assert [t["id"] for t in sorter.playlist_tracks("14")] == ["9", "1"]
    with duplicates() as db:
        indie = db.get_playlist_songs(PlaylistID="12").order_by(tables.DjmdSongPlaylist.TrackNo).all()
        assert [(t.TrackNo, t.ContentID) for t in indie] == [(1, "3"), (2, "7"), (3, "6"), (4, "8")]
        # The three retained, repositioned links share one registry move event.
        assert indie[1].rb_local_usn > 42
        assert len({song.rb_local_usn for song in indie[1:]}) == 1
        assert db.get_content(ID="5") is not None
        assert {(t.ContentID, t.Comment) for t in db.get_cue()} == {("1", "Manual"), ("5", "Keep")}
        assert db.get_playlist_songs(ID="dead").rb_local_deleted == 1
    assert sorter.apply_assignments(assignments) == {
        "added": 0, "removed": 0, "skipped": 3, "created": 0, "backup_dir": "",
    }
    assert list((tmp_path / "backups").iterdir()) == [backup]


def test_remove_and_append_same_playlist_order(library):
    sorter.apply_assignments([
        {"track_id": "1", "playlist_id": "12"},
        {"track_id": "2", "playlist_id": "12"},
    ])
    sorter.apply_assignments([
        {**REMOVE_COPY, "track_id": "1"},
        {"track_id": "1", "playlist_id": "14"},
    ])
    sorter.apply_assignments([
        {**REMOVE_COPY, "track_id": "2"},
        {"track_id": "1", "playlist_id": "12"},
    ])
    with library() as db:
        songs = db.get_playlist_songs(PlaylistID="12").order_by(tables.DjmdSongPlaylist.TrackNo)
        assert [(song.TrackNo, song.ContentID) for song in songs] == [(1, "3"), (2, "1")]


@pytest.mark.parametrize("invalid", [
    {"remove": "true"},
    {"source_id": ""},
    {"source_id": "12"},
    {"source_id": "13"},
    {"source_id": "14"},  # No copy of the recording in this source.
    {"source_id": "15"},
    {"playlist_id": "", "playlist_name": "Indie"},
    {"playlist_id": "100000"},
    {"playlist_id": "11"},
    {"track_id": ""},
    {"track_id": "20"},
])
def test_invalid_removal_rejected_before_any_changes(duplicates, tmp_path, invalid):
    before = (tmp_path / "master.db").read_bytes()
    with pytest.raises(ValueError):
        sorter.apply_assignments([
            {"track_id": "1", "playlist_id": "14"}, {**REMOVE_COPY, **invalid},
        ])
    assert not (tmp_path / "backups").exists()
    assert (tmp_path / "master.db").read_bytes() == before


def test_conflicting_edits_of_different_copies_rejected(duplicates, tmp_path):
    with pytest.raises(ValueError, match="added to and removed"):
        sorter.apply_assignments([REMOVE_COPY, {"track_id": "1", "playlist_name": "Indie"}])
    assert not (tmp_path / "backups").exists()


def test_rollback_after_removal_and_playlist_creation(duplicates, monkeypatch):
    running = iter([False, False, True])
    monkeypatch.setattr(sorter, "rekordbox_running", lambda: next(running))
    with pytest.raises(RuntimeError, match="Close Rekordbox"):
        sorter.apply_assignments([REMOVE_COPY, {"track_id": "5", "playlist_name": "New"}])
    assert all(p["name"] != "New" for p in sorter.list_playlists())
    assert [t["id"] for t in sorter.playlist_tracks("12")] == ["3", "5", "7", "5", "6", "8"]


def test_snapshot_indexes_regular_playlists_and_unfiled_tracks_in_three_queries(library, monkeypatch):
    with library() as db:
        db.session.add_all([
            tables.DjmdContent.create(ID="8", Title="Unfiled"),
            tables.DjmdContent.create(ID="9", Title="Echo", FolderPath="/music/Echo [123456].mp3"),
            tables.DjmdContent.create(ID="7", Title="Other name", FolderPath="/old/E [123456].mp3"),
            tables.DjmdSongPlaylist.create(ID="s", PlaylistID="13", ContentID="9", TrackNo=1),
            tables.DjmdSongPlaylist.create(ID="d", PlaylistID="11", ContentID="8", TrackNo=10, rb_local_deleted=1),
        ])
        db.session.commit()
    requests = []

    def instrument():
        db = library()
        event.listen(db.engine, "before_cursor_execute", lambda *args: requests.append(args[2]))
        return db

    monkeypatch.setattr(sorter, "Rekordbox6Database", instrument)
    result = sorter.library_snapshot()
    assert len(requests) == 3
    assert result["order"] == {"11": ["2", "1", "2"], "12": ["3"], "14": []}
    tracks = {row["id"]: row for row in result["collection"]}
    assert len(result["collection"]) == len(tracks) == 6
    assert tracks["8"]["title"] == "Unfiled" and "4" not in tracks
    assert tracks["9"]["recording_id"] == tracks["7"]["recording_id"] == "sc:123456"
    assert tracks["1"]["recording_id"] != tracks["9"]["recording_id"]
    assert tracks["1"]["artist"] == "Sunset"
    assert result["playlists"] == sorter.list_playlists()
