"""Read existing Crate libraries without importing, retagging or moving audio."""

from __future__ import annotations

import errno
import json
import math
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Iterable
from urllib.parse import urlsplit

from .audio_features import AUDIO_EXTS
from .soundcloud_downloader import DownloadEntry, _download_destination

_SUFFIX = re.compile(r"\[([0-9]+)\]$")


def _json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _rows(value):
    if isinstance(value, list):
        yield from (row for row in value if isinstance(row, dict))


def _saved_path(value, home: Path) -> Path | None:
    if not isinstance(value, (str, Path)) or not value:
        return None
    path = Path(value)
    if path.parts[:1] == ("~",):
        path = home.joinpath(*path.parts[1:])
    if path.is_absolute() and ".." not in path.parts:
        return path
    return None


def _url(value) -> str:
    """Only track permalinks and track API URLs. Never match a playlist URL."""
    if not isinstance(value, str):
        return ""
    try:
        parts = urlsplit(value.strip())
        host = parts.hostname
    except ValueError:
        return ""
    if parts.scheme not in {"https", "http"} or parts.username is not None:
        return ""
    path = parts.path.rstrip("/")
    if host in {"api.soundcloud.com", "api-v2.soundcloud.com"}:
        if re.fullmatch(r"/tracks/[0-9]+", path):
            return f"https://api.soundcloud.com{path}"
    if host in {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"}:
        if re.fullmatch(r"/[^/]+/[^/]+", path) and path.split("/")[-1] not in {
            "likes", "sets", "tracks", "reposts", "albums", "popular-tracks",
        }:
            return f"https://soundcloud.com{path}"
    return ""


def _local(path: Path) -> bool:
    try:
        return (
            path.is_absolute() and path.suffix.lower() in AUDIO_EXTS
            and not path.is_symlink() and path.is_file() and path.stat().st_size > 0
        )
    except (OSError, ValueError):
        return False


def _folder_tracks(folder: Path):
    # Only the managed top-level files, never a recursive search of Downloads.
    try:
        for path in sorted(folder.iterdir()):
            match = _SUFFIX.search(path.stem)
            if match and _local(path):
                yield match[1], path
    except (OSError, ValueError):
        return


def _feature(row: dict, path: Path, track_id: str) -> dict:
    """A complete Swift Feature even when only a managed filename is known."""
    result = {
        "path": str(path), "source_id": track_id, "source_url": _url(row.get("source_url")),
        "title": _SUFFIX.sub("", path.stem).strip() or track_id, "cue_hints": [],
    }
    for field in ("artist", "title", "musical_key", "camelot_key"):
        value = row.get(field)
        result[field] = value if isinstance(value, str) and value else result.get(field, "")
    for field in ("sample_rate", "energy", "analysis_version", "bpm", "duration_sec",
                  "key_confidence", "loudness_dbfs", "peak_dbfs", "first_downbeat_sec"):
        value = row.get(field)
        if type(value) not in (int, float) or not math.isfinite(value):
            value = 0
        result[field] = int(value) if field in ("sample_rate", "energy", "analysis_version") else value
    # A catalog entry is a source, never authorization to add old cues. A new
    # download with cues enabled runs the usual analysis and opt-in workflow.
    return result


def load_catalog(*, extra_folders: Iterable[Path] = (), home: Path | None = None) -> list[dict]:
    """Collect managed tracks with one metadata read per library and folder.

    The Swift library wins ties for the same file. A copy in Downloads always
    wins over a development output. Never create/repair config files here.
    """
    home = home or Path.home()
    config = home / ".config/soundcloud-dl"
    old = _json(home / ".config/crate-desktop/library.json")
    swift = _json(home / "Library/Application Support/Crate Swift/library.json")
    sources = old.get("sources")
    urls = {str(k): _url(v) for k, v in sources.items()} if isinstance(sources, dict) else {}
    picks = {}

    def consider(path: Path, track_id: str, row: dict):
        if row.get("source_url"):
            urls[track_id] = urls.get(track_id) or _url(row["source_url"])
        score = (path.is_relative_to(home / "Downloads"), bool(row))
        if track_id not in picks or score > picks[track_id][0]:
            picks[track_id] = (score, _feature(row, path, track_id))

    def saved_rows():
        for job in _rows(swift.get("jobs")):
            yield from _rows(job.get("features"))
        yield from _rows(old.get("tracks"))
        # Interrupted jobs can have downloaded audio before analysis populated
        # the library's tracks. Only use their explicitly recorded local paths.
        for outcome in _rows(old.get("download_outcomes")):
            paths = outcome.get("paths")
            if isinstance(paths, list):
                for path in paths:
                    yield {
                        "path": path, "title": outcome.get("title"),
                        "source_id": outcome.get("id"), "source_url": outcome.get("url"),
                    }

    for row in saved_rows():
        path = _saved_path(row.get("path"), home)
        if path is None:
            continue
        suffix = _SUFFIX.search(path.stem)
        track_id = str(row.get("source_id") or (suffix[1] if suffix else ""))
        if not re.fullmatch(r"[0-9]+", track_id) or (suffix and track_id != suffix[1]):
            continue
        if _local(path):
            consider(path, track_id, row)

    folders = [*extra_folders, _json(config / "config.json").get("output_dir"),
               home / "Downloads/SoundCloud.app_Set", old.get("download_output")]
    folders.extend(_json(p).get("target_dir") for p in (config / "sync").glob("*.json"))
    seen = set()
    for raw in folders:
        folder = _saved_path(raw, home)
        if folder is None or folder in seen:
            continue
        seen.add(folder)
        for track_id, path in _folder_tracks(folder):
            consider(path, track_id, {})

    result = []
    for track_id, (_, row) in picks.items():
        row["source_url"] = row["source_url"] or urls.get(track_id, "")
        result.append(row)
    return result


def _verify(path: Path):
    from mutagen import File, MutagenError
    from mutagen.mp3 import MP3

    if not _local(path):
        raise ValueError(f"Local audio is missing or invalid: {path.name}")
    try:
        audio = MP3(path) if path.suffix.lower() == ".mp3" else File(path)
        if audio is None or not (audio.info.length > 0):
            raise ValueError(f"No playable audio in {path.name}")
    except MutagenError as exc:
        raise ValueError(f"Invalid local audio: {path.name}") from exc


def _publish(source: Path, destination: Path):
    # Never link the original. The importer can independently tag the new copy.
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".crate-copy-") as work:
        staged = Path(work) / destination.name
        before = source.stat()
        shutil.copyfile(source, staged)
        after = source.stat()
        if (before.st_size != staged.stat().st_size or before.st_ino != after.st_ino
                or before.st_mtime_ns != after.st_mtime_ns):
            raise OSError(f"Local audio changed while copying: {source.name}")
        _verify(staged)
        try:
            os.link(staged, destination)  # atomically fails if a file already exists
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.ENOSYS):
                raise
            # Some removable filesystems lack hard links. Keep exclusive create.
            with staged.open("rb") as src, destination.open("xb") as dst:
                try:
                    shutil.copyfileobj(src, dst)
                    dst.flush()
                except Exception:
                    destination.unlink(missing_ok=True)
                    raise


class CatalogIndex:
    def __init__(self, catalog: list[dict]):
        self.by_id = {track["source_id"]: track for track in catalog}
        self.by_url = {}
        for track in catalog:
            url = _url(track.get("source_url"))
            if url:
                # Reused permalinks across different IDs require an explicit ID.
                self.by_url[url] = track if url not in self.by_url else None
        self._targets = {}

    def match(self, track_id: str | None = None, url: str = "") -> dict | None:
        if track_id:
            return self.by_id.get(str(track_id))
        direct = _url(url)
        if direct.startswith("https://api.soundcloud.com/tracks/"):
            return self.by_id.get(direct.rsplit("/", 1)[-1])
        return self.by_url.get(direct)

    def reuse(self, entry: DownloadEntry, output_dir: Path) -> Path | None:
        """Return verified audio in the reviewed folder without overwriting files."""
        track = self.match(entry.id, entry.url)
        if track is None:
            return None
        source = Path(track["path"])
        folder = output_dir.expanduser().resolve()
        track_id = track["source_id"]
        if folder not in self._targets:
            self._targets[folder] = dict(_folder_tracks(folder))
        target = self._targets[folder].get(track_id)
        if target is not None or source.parent.resolve() == folder:
            _verify(target or source)
            return target or source
        if not _local(source):
            raise ValueError(f"Local audio is missing: {source.name}")
        title = entry.title if entry.title and entry.title != track_id else track["title"]
        destination = _download_destination(folder, DownloadEntry("", track_id, title))
        destination = destination.with_suffix(source.suffix.lower())
        folder.mkdir(parents=True, exist_ok=True)
        _publish(source, destination)
        self._targets[folder][track_id] = destination
        return destination
