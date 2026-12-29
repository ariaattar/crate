"""Read Rekordbox queues and apply a keyboard sorting session in one batch."""

from __future__ import annotations

import re
import subprocess
from collections import defaultdict
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from pyrekordbox import Rekordbox6Database
from pyrekordbox.db6.database import SPECIAL_PLAYLIST_IDS
from pyrekordbox.db6.tables import (
    DjmdAlbum,
    DjmdArtist,
    DjmdContent,
    DjmdKey,
    DjmdPlaylist,
    DjmdSongPlaylist,
    PlaylistType,
)
from sqlalchemy import func

from .audio_features import _source_id_from_filename, camelot_key
from .rekordbox_sync import rekordbox_running


def _live(table):
    return func.coalesce(table.rb_local_deleted, 0) == 0


def _ordinary(playlist) -> bool:
    return bool(
        playlist is not None
        and playlist.is_playlist
        and not playlist.rb_local_deleted
        and str(playlist.ID) not in SPECIAL_PLAYLIST_IDS
    )


def _songs(db, *fields):
    return (
        db.query(*fields)
        .select_from(DjmdSongPlaylist)
        .join(DjmdContent, DjmdContent.ID == DjmdSongPlaylist.ContentID)
        .filter(_live(DjmdSongPlaylist), _live(DjmdContent))
    )


def list_playlists() -> list[dict]:
    """Return folder-qualified, writable playlists without loading song objects."""
    with closing(Rekordbox6Database()) as db:
        playlists = {p.ID: p for p in db.get_playlist().filter(_live(DjmdPlaylist))}
        counts = dict(
            _songs(db, DjmdSongPlaylist.PlaylistID, func.count())
            .group_by(DjmdSongPlaylist.PlaylistID)
            .all()
        )
        return _playlist_list(playlists, counts)


def _playlist_list(playlists, counts):
    result = []
    for playlist in playlists.values():
        if not _ordinary(playlist):
            continue
        name = playlist.Name or ""
        names = [name]
        seen = {playlist.ID}
        parent_id = playlist.ParentID
        while parent_id in playlists and parent_id not in seen:
            seen.add(parent_id)
            parent = playlists[parent_id]
            names.append(parent.Name or "")
            parent_id = parent.ParentID
        result.append({
            "id": str(playlist.ID),
            "name": name,
            "path": " / ".join(reversed(names)),
            "song_count": counts.get(playlist.ID, 0),
        })
    return sorted(result, key=lambda item: item["path"].casefold())


def _key(scale: str | None, comment: str | None) -> str:
    # Some libraries store Camelot directly, others use a musical scale. A
    # Crate import may only have a comment if no matching key row existed.
    scale = (scale or "").strip()
    if re.fullmatch(r"(?:1[0-2]|[1-9])[AB]", scale):
        return scale
    key = camelot_key(scale.replace("♯", "#").replace("♭", "b"))
    if not key and comment and comment.startswith("soundcloud-dl | "):
        match = re.search(r"\| ((?:1[0-2]|[1-9])[AB])(?: \||$)", comment)
        if match:
            return match[1]
    return key


def _artwork(share: Path, path: str | None) -> str:
    if not path:
        return ""
    if path.startswith("/PIONEER/") or not Path(path).is_absolute():
        return str(share / path.lstrip("/"))
    return path


def _recording_id(track_id: str, path: str | None) -> str:
    if path:
        file = Path(path)
        source_id = _source_id_from_filename(file)
        if source_id:
            return f"sc:{source_id}"
        if file.is_absolute():
            return path
    return f"rb:{track_id}"


def _include_memberships(db, tracks: list[dict]) -> None:
    # Scan only three columns once, including copies imported under other
    # Rekordbox IDs. A playlist can contain multiple occurrences of one ID.
    wanted = {}
    for track in tracks:
        key = _recording_id(track["id"], track["path"])
        track["recording_id"] = key
        wanted.setdefault(key, set())
    if not wanted:
        return
    rows = (
        _songs(db, DjmdSongPlaylist.PlaylistID, DjmdContent.ID, DjmdContent.FolderPath)
        .join(DjmdPlaylist, DjmdPlaylist.ID == DjmdSongPlaylist.PlaylistID)
        .filter(
            _live(DjmdPlaylist),
            DjmdPlaylist.Attribute == PlaylistType.PLAYLIST,
            DjmdPlaylist.ID.notin_(SPECIAL_PLAYLIST_IDS),
        )
        .yield_per(2048)
    )
    keys = {}
    for playlist_id, track_id, path in rows:
        if track_id not in keys:
            keys[track_id] = _recording_id(track_id, path)
        key = keys[track_id]
        if key in wanted:
            wanted[key].add((playlist_id, track_id))
    memberships = {
        key: [{"playlist_id": p, "track_id": t} for p, t in sorted(pairs)]
        for key, pairs in wanted.items()
    }
    for track in tracks:
        track["memberships"] = memberships[track["recording_id"]]


def _track_fields():
    return (
        DjmdContent.ID, DjmdContent.Title, DjmdArtist.Name,
        DjmdContent.FolderPath, DjmdContent.BPM, DjmdKey.ScaleName,
        DjmdContent.Commnt, DjmdContent.Length,
        func.coalesce(func.nullif(DjmdContent.ImagePath, ""), DjmdAlbum.ImagePath),
    )


def _track_rows(db, query):
    rows = (
        query.outerjoin(DjmdArtist, DjmdArtist.ID == DjmdContent.ArtistID)
        .outerjoin(DjmdKey, DjmdKey.ID == DjmdContent.KeyID)
        .outerjoin(DjmdAlbum, DjmdAlbum.ID == DjmdContent.AlbumID)
        .yield_per(2048)
    )
    return [
        {
            "id": str(track_id),
            "title": title or Path(path or "").stem or "Untitled",
            "artist": artist or "",
            "path": path or "",
            "bpm": (bpm or 0) / 100,
            "camelot_key": _key(scale, comment),
            "duration_sec": float(length or 0),
            "artwork_path": _artwork(db.share_directory, artwork),
        }
        for track_id, title, artist, path, bpm, scale, comment, length, artwork in rows
    ]


def library_snapshot() -> dict:
    """One collection row per content ID plus ordered links for regular playlists.

    Include unfiled content in search. Never duplicate metadata for every
    playlist appearance or rely on the title to establish identity.
    """
    with closing(Rekordbox6Database()) as db:
        playlists = {p.ID: p for p in db.get_playlist().filter(_live(DjmdPlaylist))}
        order = {str(p.ID): [] for p in playlists.values() if _ordinary(p)}
        tracks = _track_rows(db, db.query(*_track_fields()).select_from(DjmdContent).filter(_live(DjmdContent)))
        for t in tracks:
            t["recording_id"] = _recording_id(t["id"], t["path"])
        link = DjmdSongPlaylist
        for pid, tid in _songs(db, link.PlaylistID, link.ContentID).order_by(
            link.PlaylistID, link.TrackNo, link.ID,
        ).yield_per(2048):
            if str(pid) in order:
                order[str(pid)].append(str(tid))
        counts = {pid: len(ids) for pid, ids in order.items()}
        return dict(playlists=_playlist_list(playlists, counts), collection=tracks, order=order)


def playlist_tracks(playlist_id: str, *, include_memberships: bool = False) -> list[dict]:
    """Read a source once, preserving Rekordbox order and repeated entries."""
    with closing(Rekordbox6Database()) as db:
        if not _ordinary(db.get_playlist(ID=playlist_id)):
            raise ValueError("Choose an available, regular Rekordbox playlist.")
        query = (
            _songs(db, *_track_fields())
            .filter(DjmdSongPlaylist.PlaylistID == playlist_id)
            .order_by(DjmdSongPlaylist.TrackNo, DjmdSongPlaylist.ID)
        )
        result = _track_rows(db, query)
        if include_memberships:
            _include_memberships(db, result)
        return result


def _require_closed() -> None:
    if rekordbox_running():
        raise RuntimeError("Close Rekordbox before saving playlist assignments.")


@contextmanager
def _write_session():
    _require_closed()
    with closing(Rekordbox6Database()) as db:
        try:
            # Reserve the batch before checking membership so another sorter
            # cannot concurrently decide to append the same tracks.
            db.session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield db
        except Exception:
            db.rollback()
            raise


def _backup(db) -> Path:
    # Back up the library actually opened, including libraries on other drives.
    # Distinguish successive batches even when they land in the same second.
    root = db.db_directory
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder = root / "backups" / f"crate-sort-{stamp}"
    folder.mkdir(parents=True, exist_ok=False)
    # A second open/close of master.db in *this* process drops SQLite's
    # POSIX locks. Keep the writer reservation in force during the copy.
    companions = ("master.db-wal", "master.db-shm", "masterPlaylists6.xml")
    files = [root / "master.db", *(root / f for f in companions if (root / f).exists())]
    result = subprocess.run(["/bin/cp", "-p", *files, folder], capture_output=True, text=True)
    if result.returncode:
        raise OSError(f"Rekordbox backup failed. {result.stderr.strip()}")
    _require_closed()
    return folder


def _destinations(db):
    playlists = {p.ID: p for p in db.get_playlist().filter(_live(DjmdPlaylist))}
    roots = defaultdict(list)
    for playlist in playlists.values():
        if playlist.ParentID == "root":
            roots[(playlist.Name or "").strip().casefold()].append(playlist)
    return playlists, roots


def _existing_root(roots, name: str):
    if not name or len(name) > 255 or not name.isprintable():
        raise ValueError("Enter a playlist name of 1 to 255 printable characters.")
    matches = roots.get(name.casefold(), [])
    if len(matches) > 1:
        raise ValueError(f"Multiple playlists named {name!r}. Choose one by ID.")
    if not matches:
        return None
    if not _ordinary(matches[0]):
        raise ValueError(f"{name!r} already exists and cannot accept tracks.")
    return matches[0]


def create_playlist(name: str) -> dict:
    """Create an empty root playlist, or return the existing one on retry."""
    name = name.strip()
    with _write_session() as db:
        _, roots = _destinations(db)
        playlist = _existing_root(roots, name)
        if playlist is not None:
            return {"id": str(playlist.ID), "name": playlist.Name, "backup_dir": ""}
        backup = _backup(db)
        playlist_id = db.create_playlist(name).ID
        _require_closed()
        db.commit()
        return {"id": str(playlist_id), "name": name, "backup_dir": str(backup)}


@dataclass
class _Requests:
    add: list[str] = field(default_factory=list)
    remove: set[str] = field(default_factory=set)


@dataclass
class _Edit:
    playlist_id: str | None
    name: str | None
    additions: list[str] = field(default_factory=list)
    delete: list[DjmdSongPlaylist] = field(default_factory=list)
    move: list[tuple[DjmdSongPlaylist, int]] = field(default_factory=list)
    last: int = 0


def _requests(db, assignments: list[dict]):
    playlists, roots = _destinations(db)
    new_names = {}
    targets = defaultdict(_Requests)
    sources = defaultdict(set)
    for item in assignments:
        track = str(item.get("track_id") or "").strip()
        target = str(item.get("playlist_id") or "").strip()
        remove = item.get("remove", False)
        if not isinstance(remove, bool):
            raise ValueError("The remove flag must be true or false.")
        if not track:
            raise ValueError("A playlist assignment is missing its track ID.")
        if remove:
            source = str(item.get("source_id") or "").strip()
            if not target or not _ordinary(playlists.get(source)):
                raise ValueError("Removal requires source and destination playlist IDs.")
            if target == source:
                raise ValueError("Quick Sort cannot remove a track from its source playlist.")
            sources[source].add(track)
        elif not target:
            name = str(item.get("playlist_name") or "").strip()
            root = _existing_root(roots, name)
            if root is None:
                name = new_names.setdefault(name.casefold(), name)
                targets[None, name].add.append(track)
                continue
            target = root.ID
        if not _ordinary(playlists.get(target)):
            raise ValueError(f"Playlist {target} is missing or cannot accept tracks.")
        request = targets[target, None]
        if remove:
            request.remove.add(track)
        else:
            request.add.append(track)
    return targets, sources


def _recordings(db, ids: list[str]) -> dict[str, str]:
    # Keep queries below SQLite's parameter limit even for long sessions.
    recordings = {}
    for start in range(0, len(ids), 500):
        rows = db.query(DjmdContent.ID, DjmdContent.FolderPath).filter(
            _live(DjmdContent), DjmdContent.ID.in_(ids[start:start + 500])
        )
        for track, path in rows:
            recordings[track] = _recording_id(track, path)
    if len(recordings) != len(ids):
        raise ValueError("A track is no longer in Rekordbox. Refresh the source playlist.")
    return recordings


def _plan(db, assignments: list[dict]) -> list[_Edit]:
    targets, sources = _requests(db, assignments)
    ids = {track for req in targets.values() for track in (*req.add, *req.remove)}
    recordings = _recordings(db, list(ids))

    for source, tracks in sources.items():
        rows = _songs(db, DjmdContent.ID, DjmdContent.FolderPath).filter(
            DjmdSongPlaylist.PlaylistID == source
        )
        present = {_recording_id(track, path) for track, path in rows}
        if any(recordings[track] not in present for track in tracks):
            raise ValueError("A recording is no longer in the source playlist. Refresh Quick Sort.")

    plan = []
    for (target, name), request in targets.items():
        removed_keys = {recordings[t] for t in request.remove}
        if any(recordings[t] in removed_keys for t in request.add):
            raise ValueError("A recording cannot be added to and removed from the same playlist.")
        edit = _Edit(target, name)
        existing = set()
        if target:
            # Only load ORM song objects when editing existing positions.
            rows = _songs(
                db, DjmdSongPlaylist.ContentID, DjmdSongPlaylist.TrackNo, DjmdContent.FolderPath,
            ).filter(DjmdSongPlaylist.PlaylistID == target)
            survivors = []
            if request.remove:
                rows = rows.add_columns(DjmdSongPlaylist).order_by(
                    DjmdSongPlaylist.TrackNo, DjmdSongPlaylist.ID
                )
            for row in rows:
                if row.ContentID in request.remove:
                    edit.delete.append(row.DjmdSongPlaylist)
                    continue
                if request.remove:
                    survivors.append(row.DjmdSongPlaylist)
                existing.add(_recording_id(row.ContentID, row.FolderPath))
                edit.last = max(edit.last, row.TrackNo or 0)
            if edit.delete:
                edit.last = len(survivors)
                edit.move = [
                    (song, n) for n, song in enumerate(survivors, 1) if song.TrackNo != n
                ]

        for track in request.add:
            recording = recordings[track]
            if recording not in existing:
                existing.add(recording)
                edit.additions.append(track)
        if edit.additions or edit.delete:
            plan.append(edit)
    return plan


def _apply_edit(db, edit: _Edit):
    target = edit.playlist_id or db.create_playlist(edit.name).ID
    # remove_from_playlist commits midway. Deleting just the requested link
    # rows keeps moves and additions in the same transaction and leaves cues alone.
    for song in edit.delete:
        db.delete(song)
    if edit.move:
        now = datetime.now()
        with db.registry.disabled():
            for song, number in edit.move:
                song.TrackNo = number
                song.updated_at = now
        db.registry.on_move([song for song, _ in edit.move])

    # db.add registers each new song without recounting the playlist per key.
    for number, track in enumerate(edit.additions, start=edit.last + 1):
        db.add(DjmdSongPlaylist.create(
            ID=str(uuid4()), UUID=str(uuid4()), PlaylistID=str(target),
            ContentID=track, TrackNo=number,
        ))


def apply_assignments(assignments: list[dict]) -> dict:
    """Apply reviewed additions and exact membership removals in one transaction.

    Additions use a playlist ID or a new root playlist name. Removals require
    remove=true plus explicit track_id, source_id and destination playlist_id.
    Duplicate occurrences of one exact pair count as one membership.
    """
    if not isinstance(assignments, list) or not assignments or not all(isinstance(a, dict) for a in assignments):
        raise ValueError("Choose at least one track and destination playlist.")
    with _write_session() as db:
        plan = _plan(db, assignments)
        added = sum(len(edit.additions) for edit in plan)
        removed = sum(len({song.ContentID for song in edit.delete}) for edit in plan)
        result = {
            "added": added, "skipped": len(assignments) - added - removed,
            "created": sum(edit.playlist_id is None for edit in plan), "backup_dir": "",
        }
        if any(item.get("remove") for item in assignments):
            result["removed"] = removed
        if plan:
            result["backup_dir"] = str(_backup(db))
            for edit in plan:
                _apply_edit(db, edit)
            _require_closed()
            db.commit()
        return result
