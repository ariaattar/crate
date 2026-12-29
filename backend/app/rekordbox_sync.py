from __future__ import annotations

import datetime as dt
import shutil
import subprocess
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from pyrekordbox import Rekordbox6Database, RekordboxXml
from pyrekordbox.db6 import tables
from pyrekordbox.utils import get_rekordbox_pid
from sqlalchemy import func

from .audio_features import TrackFeatures, _source_id_from_filename

AUTO_CUE_NAMES = {"Intro", "Phrase 16", "Phrase 32", "Intro Loop", "Exit Loop", "Outro"}
HOT_CUE_KINDS = (1, 2, 3, 5, 6, 7, 8, 9)


@dataclass(frozen=True)
class PushResult:
    playlist_name: str
    added_to_collection: int
    already_in_collection: int
    added_to_playlist: int
    already_in_playlist: int
    added_cues: int
    skipped_cues: int
    added_loops: int
    skipped_loops: int
    backup_dir: Path
    reordered_in_playlist: int = 0
    playlist_id: str = ""


def rekordbox_running() -> bool:
    return bool(get_rekordbox_pid())


def backup_rekordbox(directory: Path) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup_dir = directory / "backups" / f"soundcloud-dl-{stamp}"
    if not (directory / "master.db").is_file():
        raise FileNotFoundError("Cannot back up the Rekordbox database.")
    backup_dir.mkdir(parents=True, exist_ok=False)
    for name in ["master.db", "master.db-wal", "master.db-shm", "masterPlaylists6.xml"]:
        src = directory / name
        if src.exists():
            shutil.copy2(src, backup_dir / name)
    return backup_dir


def _live(table):
    return func.coalesce(table.rb_local_deleted, 0) == 0


def _batches(values):
    values = list(values)
    for start in range(0, len(values), 500):
        yield values[start:start + 500]


class _RegisteredTracks:
    """Index active local records, handling pre-existing duplicates deterministically."""

    def __init__(self, db, source_ids: set[str], playlist_id: str | None, paths: set[Path]):
        from .local_catalog import _verify

        self.by_source: dict[str, tuple[str, Path]] = {}
        self.by_path: dict[Path, str] = {}
        self.in_target: set[str] = set()
        content, song, playlist = tables.DjmdContent, tables.DjmdSongPlaylist, tables.DjmdPlaylist
        # One narrow scan. Filenames can vary independently of the SoundCloud
        # ID and neither a title match nor a partial ID is an identity.
        candidates = {}
        rows = db.query(content.ID, content.FolderPath).filter(
            _live(content), content.FolderPath.like("/%"),
        )
        for content_id, location in rows:
            path = Path(location)
            source_id = _source_id_from_filename(path)
            if source_id in source_ids or path in paths:
                candidates[str(content_id)] = (source_id, path)

        memberships = defaultdict(set)
        for batch in _batches(candidates):
            rows = db.query(song.ContentID, song.PlaylistID).join(
                playlist, playlist.ID == song.PlaylistID,
            ).filter(_live(song), _live(playlist), playlist.Attribute == 0, song.ContentID.in_(batch))
            for content_id, owner in rows:
                memberships[str(content_id)].add(str(owner))

        def rank(content_id):
            owners = memberships[content_id]
            return (playlist_id not in owners, -len(owners), content_id)

        for content_id in sorted(candidates, key=rank):
            source_id, path = candidates[content_id]
            if path in paths:
                self.by_path.setdefault(path, content_id)
            if source_id not in source_ids:
                continue
            if playlist_id in memberships[content_id]:
                self.in_target.add(source_id)
            if source_id in self.by_source:
                continue
            try:
                _verify(path)
            except (ValueError, OSError):
                continue
            self.by_source[source_id] = (content_id, path)


def registered_audio(source_ids: set[str], *, playlist_id: str = "",
                     playlist_name: str = "") -> dict[str, Path]:
    """Find verified tracks for a reviewed import without opening a write transaction."""
    if not source_ids:
        return {}
    with closing(Rekordbox6Database()) as db:
        if not playlist_id and playlist_name:
            playlist = _find_playlist(db, playlist_name)
            if playlist is not None:
                playlist_id = str(playlist.ID)
        index = _RegisteredTracks(db, source_ids, playlist_id, set())
        return {source_id: row[1] for source_id, row in index.by_source.items()}


def _match_batch(db, features, playlist_id, replacement_paths):
    """Keep source order, giving intentionally selected local versions precedence."""
    requested = {}
    for item in features:
        path = Path(item.path).resolve()
        source_id = _source_id_from_filename(path)
        if item.source_id and item.source_id != source_id:
            source_id = ""
        identity = source_id or path
        if identity not in requested or str(path) in replacement_paths:
            requested[identity] = (item, path, source_id)
    index = _RegisteredTracks(
        db, {sid for _, _, sid in requested.values() if sid},
        str(playlist_id), {path for _, path, _ in requested.values()},
    )
    matches = []
    for item, path, source_id in requested.values():
        content_id = index.by_path.get(path)
        if source_id in index.by_source and str(path) not in replacement_paths:
            content_id, _ = index.by_source[source_id]
        matches.append((item, path, source_id in index.in_target, content_id))
    existing = {}
    for batch in _batches({cid for _, _, _, cid in matches if cid is not None}):
        rows = db.query(tables.DjmdContent).filter(tables.DjmdContent.ID.in_(batch))
        existing.update((str(row.ID), row) for row in rows)
    return [(item, path, in_target, existing[cid] if cid is not None else None)
            for item, path, in_target, cid in matches]


def push_tracks_to_playlist(
    features: list[TrackFeatures],
    *,
    playlist_name: str,
    create_playlist: bool,
    playlist_id: str | None = None,
    cue_mode: str = "off",
    replacement_paths: frozenset[str] = frozenset(),
) -> PushResult:
    if cue_mode not in {"off", "fill", "replace_generated"}:
        raise ValueError("invalid cue mode")
    if rekordbox_running():
        raise RuntimeError("Close Rekordbox before direct playlist push.")
    if not features:
        raise ValueError("no tracks to push")

    db = Rekordbox6Database()
    added_collection = 0
    existing_collection = 0
    added_playlist = 0
    existing_playlist = 0
    added_cues = 0
    skipped_cues = 0
    added_loops = 0
    skipped_loops = 0
    try:
        backup_dir = backup_rekordbox(db.db_directory)
        if rekordbox_running():
            raise RuntimeError("Close Rekordbox before direct playlist push.")
        playlist = db.get_playlist(ID=playlist_id) if playlist_id else _find_playlist(db, playlist_name)
        if playlist is None:
            if not create_playlist:
                raise ValueError(f"playlist not found: {playlist_name}")
            playlist = db.create_playlist(playlist_name)
            db.flush()
        if not playlist.is_playlist or playlist.rb_local_deleted:
            raise ValueError(f"'{playlist_name}' is not an available regular playlist.")

        existing_playlist_ids = {
            str(song.ContentID)
            for song in db.get_playlist_songs(PlaylistID=playlist.ID).all()
            if not song.rb_local_deleted
        }
        ordered_content_ids = []

        for item, path, in_target, content in _match_batch(db, features, playlist.ID, replacement_paths):
            if in_target and (content is None or str(content.ID) not in existing_playlist_ids):
                raise ValueError(
                    f"Another version of {item.title or path.name} is already in this playlist. "
                    "Resolve it in Rekordbox before adding the replacement."
                )
            if content is None:
                content = _add_content_with_string_id(db, path, item)
                _apply_metadata(db, content, item)
                added_collection += 1
            else:
                # An existing record may have a manual key, title, beat grid
                # and comments. Adding to another playlist must preserve them.
                existing_collection += 1
            ordered_content_ids.append(str(content.ID))
            same_recording = Path(content.FolderPath) == path
            if same_recording:
                _publish_artwork(db, content, path, item.source_id)
            # An alternate file under the same ID may have a different lead-in.
            if cue_mode == "off" or not same_recording:
                cue_added = cue_skipped = loop_added = loop_skipped = 0
            else:
                if cue_mode == "fill":
                    item = replace(item, cue_hints=[hint for hint in item.cue_hints if hint.hotcue_slot is not None])
                cue_added, cue_skipped, loop_added, loop_skipped = _sync_cue_hints(db, content, item, replace_generated=cue_mode == "replace_generated")
            added_cues += cue_added
            skipped_cues += cue_skipped
            added_loops += loop_added
            skipped_loops += loop_skipped
            if str(content.ID) in existing_playlist_ids:
                existing_playlist += 1
                continue
            db.add_to_playlist(playlist, content)
            existing_playlist_ids.add(str(content.ID))
            added_playlist += 1

        if rekordbox_running():
            raise RuntimeError("Rekordbox opened during import. Close it and try again.")
        reordered = _reorder_playlist_tracks(db, playlist.ID, ordered_content_ids)
        db.commit()
        return PushResult(
            playlist_name=playlist.Name,
            playlist_id=str(playlist.ID),
            added_to_collection=added_collection,
            already_in_collection=existing_collection,
            added_to_playlist=added_playlist,
            already_in_playlist=existing_playlist,
            added_cues=added_cues,
            skipped_cues=skipped_cues,
            added_loops=added_loops,
            skipped_loops=skipped_loops,
            backup_dir=backup_dir,
            reordered_in_playlist=reordered,
        )
    except Exception:
        db.session.rollback()
        raise
    finally:
        db.close()


def _reorder_playlist_tracks(db: Rekordbox6Database, playlist_id: str, content_ids: list[str]) -> int:
    """Keep imported songs in source order while retaining unrelated song slots."""
    ranks = {content_id: index for index, content_id in enumerate(dict.fromkeys(content_ids))}
    songs = sorted(db.get_playlist_songs(PlaylistID=playlist_id).all(), key=lambda song: song.TrackNo)
    imported = [song for song in songs if str(song.ContentID) in ranks]
    positions = [song.TrackNo for song in imported]
    desired = sorted(imported, key=lambda song: ranks[str(song.ContentID)])
    changes = [(song, position) for song, position in zip(desired, positions) if song.TrackNo != position]
    if not changes:
        return 0

    # Match pyrekordbox's move bookkeeping, with one batch instead of shifting
    # every intermediate position for each individual song.
    now = dt.datetime.now()
    with db.registry.disabled():
        for song, position in changes:
            song.TrackNo = position
            song.updated_at = now
    db.registry.on_move([song for song, _ in changes])
    return len(changes)


def write_m3u(features: list[TrackFeatures], out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["#EXTM3U"]
    for item in features:
        title = f"{item.artist} - {item.title}" if item.artist else item.title
        lines.append(f"#EXTINF:{int(round(item.duration_sec))},{title}")
        lines.append(str(Path(item.path).resolve()))
    out_path.write_text("\n".join(lines) + "\n")
    return out_path


def write_rekordbox_xml(features: list[TrackFeatures], out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    xml = RekordboxXml(name="rekordbox", version="6.0.0", company="Pioneer DJ")
    for idx, item in enumerate(features, start=1):
        path = Path(item.path)
        track = xml.add_track(
            location=str(path.resolve()),
            TrackID=idx,
            Name=item.title or path.stem,
            Artist=item.artist,
            TotalTime=int(round(item.duration_sec)),
            AverageBpm=round(item.bpm, 2),
            SampleRate=item.sample_rate,
            BitRate=320,
            Kind=_kind_for_suffix(path.suffix),
            Comments=_comment(item),
            Tonality=item.camelot_key or item.musical_key,
        )
        if item.bpm > 0:
            track.add_tempo(
                Inizio=round(item.first_downbeat_sec, 3),
                Bpm=round(item.bpm, 2),
                Metro="4/4",
                Battito=1,
            )
        for cue in item.cue_hints:
            mark_type = "loop" if cue.kind == "loop" and cue.end_seconds is not None else "cue"
            track.add_mark(
                Name=cue.name,
                Type=mark_type,
                Start=round(cue.seconds, 3),
                End=round(cue.end_seconds, 3) if mark_type == "loop" else None,
                Num=cue.hotcue_slot if cue.hotcue_slot is not None else -1,
            )
    xml.save(str(out_path))
    return out_path


def doctor(output_dir: Path) -> dict:
    db = Rekordbox6Database()
    try:
        contents = list(db.get_content())
        local = [c for c in contents if c.FolderPath and str(c.FolderPath).startswith("/")]
        missing = [c.FolderPath for c in local if not Path(c.FolderPath).exists()]
        output_files = [path for path in output_dir.expanduser().glob("*.mp3")]
        collection_paths = {str(c.FolderPath) for c in contents if c.FolderPath}
        unimported = [str(path) for path in output_files if str(path.resolve()) not in collection_paths]
        return {
            "collection_tracks": len(contents),
            "local_tracks": len(local),
            "missing_files": missing,
            "unimported_output_files": unimported,
            "rekordbox_running": rekordbox_running(),
        }
    finally:
        db.close()


def _find_playlist(db: Rekordbox6Database, name: str):
    matches = [pl for pl in db.get_playlist(Name=name, ParentID="root").all() if not pl.rb_local_deleted]
    if len(matches) > 1:
        raise ValueError("More than one playlist has that name. Select the destination by ID.")
    return matches[0] if matches else None


def _new_rekordbox_id(db: Rekordbox6Database, table, *, id_field_name: str = "ID") -> str:
    # pyrekordbox 0.4.4 returns integers for VARCHAR identifiers. Converting
    # before the first flush keeps new and loaded ORM identities comparable.
    return str(db.generate_unused_id(table, id_field_name=id_field_name))


def _add_content_with_string_id(db: Rekordbox6Database, path: Path, item: TrackFeatures):
    path = path.resolve()
    try:
        file_type = getattr(tables.FileType, path.suffix.lstrip(".").upper())
    except AttributeError as exc:
        raise ValueError(f"Invalid file type: {path.suffix}") from exc
    content_id = _new_rekordbox_id(db, tables.DjmdContent)
    file_id = _new_rekordbox_id(db, tables.DjmdContent, id_field_name="rb_file_id")
    content_link = db.get_menu_items(Name="TRACK").one()
    device = db.get_device().first()
    date_created = dt.date.today()
    content = tables.DjmdContent.create(
        ID=content_id,
        UUID=str(uuid4()),
        ContentLink=content_link.rb_local_usn,
        DateCreated=date_created,
        DeviceID=device.ID,
        FileNameL=path.name,
        FileSize=path.stat().st_size,
        FileType=file_type.value,
        FolderPath=str(path),
        HotCueAutoLoad="on",
        MasterDBID=device.MasterDBID,
        MasterSongID=content_id,
        StockDate=date_created,
        rb_file_id=file_id,
        Title=item.title or path.stem,
        BPM=int(round(item.bpm * 100)) if item.bpm > 0 else None,
        Length=int(round(item.duration_sec)) if item.duration_sec else None,
        BitRate=320,
        SampleRate=item.sample_rate,
        Commnt=_comment(item),
        Analysed=0,
    )
    db.add(content)
    db.flush()
    return content


def _publish_artwork(db: Rekordbox6Database, content, path: Path, track_id: str = "") -> None:
    """Mirror the Rekordbox share layout. Never replace a user's chosen artwork."""
    from .artwork import cached_cover, extract_cover

    if getattr(content, "ImagePath", None) or not path.is_file():
        return
    uid = uuid4()
    relative = Path("PIONEER/Artwork") / uid.hex[:3] / str(uid)[3:]
    try:
        target = db.share_directory / relative
    except AttributeError:
        return
    cover = target / "artwork.jpg"
    try:
        if not extract_cover(path, cover):
            sidecar = cached_cover(path, track_id)
            if sidecar is None or not sidecar.is_file() or sidecar.is_symlink():
                return
            target.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(sidecar, cover)
        for size, suffix in ((240, "m"), (80, "s")):
            subprocess.run(["/usr/bin/sips", "-Z", str(size), str(cover),
                            "--out", str(target / f"artwork_{suffix}.jpg")],
                           capture_output=True, check=True, timeout=8)
    except (OSError, subprocess.SubprocessError):
        shutil.rmtree(target, ignore_errors=True)
        return
    content.ImagePath = "/" + str(relative / cover.name)


def _apply_metadata(db: Rekordbox6Database, content, item: TrackFeatures) -> None:
    content.Title = item.title or content.Title
    content.BPM = int(round(item.bpm * 100)) if item.bpm > 0 else content.BPM
    content.Length = int(round(item.duration_sec)) if item.duration_sec else content.Length
    content.SampleRate = item.sample_rate or content.SampleRate
    content.Commnt = _comment(item)
    if item.artist:
        artist = _get_or_add_artist(db, item.artist)
        content.ArtistID = artist.ID
    if item.rekordbox_key:
        key = db.get_key(ScaleName=item.rekordbox_key).first()
        if key is not None:
            content.KeyID = key.ID


def _sync_cue_hints(db: Rekordbox6Database, content, item: TrackFeatures, *, replace_generated: bool = True) -> tuple[int, int, int, int]:
    existing = list(db.get_cue(ContentID=content.ID).all())
    removed_cues = 0
    if replace_generated and _is_soundcloud_dl_content(content):
        existing, removed_cues = _remove_generated_cues(db, existing)
    existing_hotcue_kinds = {int(cue.Kind) for cue in existing if cue.Kind and int(cue.Kind) > 0}
    existing_memory_ms = [
        int(cue.InMsec)
        for cue in existing
        if int(cue.Kind or 0) == 0 and cue.InMsec is not None
    ]

    added_cues = 0
    skipped_cues = 0
    added_loops = 0
    skipped_loops = 0
    for hint in item.cue_hints:
        is_loop = _is_loop_hint(hint)
        kind = _cue_kind(hint)
        if kind is None:
            if is_loop:
                skipped_loops += 1
            else:
                skipped_cues += 1
            continue
        in_msec = max(0, int(round(hint.seconds * 1000.0)))
        if kind > 0 and kind in existing_hotcue_kinds:
            if is_loop:
                skipped_loops += 1
            else:
                skipped_cues += 1
            continue
        if kind == 0 and any(abs(in_msec - current) <= 500 for current in existing_memory_ms):
            if is_loop:
                skipped_loops += 1
            else:
                skipped_cues += 1
            continue
        out_msec = (
            max(in_msec + 1, int(round(hint.end_seconds * 1000.0)))
            if is_loop and hint.end_seconds is not None
            else -1
        )

        cue = tables.DjmdCue.create(
            ID=str(db.generate_unused_id(tables.DjmdCue, is_28_bit=False)),
            ContentID=str(content.ID),
            ContentUUID=str(content.UUID),
            InMsec=in_msec,
            OutMsec=out_msec,
            Kind=kind,
            CueMicrosec=0 if is_loop else None,
            Color=255 if is_loop else -1,
            ColorTableIndex=0 if is_loop else None,
            ActiveLoop=0 if is_loop else None,
            Comment=hint.name,
            BeatLoopSize=_beat_loop_size(hint) if is_loop else None,
        )
        db.add(cue)
        if kind > 0:
            existing_hotcue_kinds.add(kind)
        else:
            existing_memory_ms.append(in_msec)
        if is_loop:
            added_loops += 1
        else:
            added_cues += 1

    total_changed = removed_cues + added_cues + added_loops
    if total_changed:
        content.HotCueAutoLoad = "on"
        try:
            current = int(content.CueUpdated or 0)
        except (TypeError, ValueError):
            current = 0
        content.CueUpdated = str(max(current + 1, len(existing) + total_changed))
    return added_cues, skipped_cues, added_loops, skipped_loops


def _remove_generated_cues(db: Rekordbox6Database, existing: list) -> tuple[list, int]:
    kept = []
    removed = 0
    for cue in existing:
        if (cue.Comment or "") in AUTO_CUE_NAMES:
            db.delete(cue)
            removed += 1
        else:
            kept.append(cue)
    return kept, removed


def _is_soundcloud_dl_content(content) -> bool:
    return "soundcloud-dl" in str(getattr(content, "Commnt", "") or "")


def _cue_kind(hint) -> int | None:
    if hint.hotcue_slot is None:
        return 0
    slot = int(hint.hotcue_slot)
    if slot < 0 or slot >= len(HOT_CUE_KINDS):
        return None
    return HOT_CUE_KINDS[slot]


def _is_loop_hint(hint) -> bool:
    return hint.kind == "loop" and hint.end_seconds is not None and hint.end_seconds > hint.seconds


def _beat_loop_size(hint) -> int | None:
    if hint.loop_beats is None:
        return None
    beats = int(hint.loop_beats)
    if beats <= 0:
        return None
    return beats * 65536 + 1


def _get_or_add_artist(db: Rekordbox6Database, name: str):
    artist = db.get_artist(Name=name).first()
    if artist is not None:
        return artist
    artist = tables.DjmdArtist.create(
        ID=_new_rekordbox_id(db, tables.DjmdArtist), Name=name, UUID=str(uuid4())
    )
    db.add(artist)
    db.flush()
    return artist


def _comment(item: TrackFeatures) -> str:
    parts = ["soundcloud-dl"]
    if item.source_url:
        parts.append(item.source_url)
    if item.camelot_key or item.musical_key:
        parts.append(f"{item.camelot_key or item.musical_key}")
    if item.energy:
        parts.append(f"energy {item.energy}/10")
    return " | ".join(parts)


def _kind_for_suffix(suffix: str) -> str:
    return {
        ".mp3": "MP3 File",
        ".wav": "WAV File",
        ".aiff": "AIFF File",
        ".aif": "AIFF File",
        ".flac": "FLAC File",
        ".m4a": "M4A File",
    }.get(suffix.lower(), "Audio File")
