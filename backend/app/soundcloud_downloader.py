"""Download creator-enabled SoundCloud originals and prepare managed MP3s."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import soundcloud_original
from .artwork import embed_cover

DEFAULT_WORKERS = min(8, max(2, os.cpu_count() or 4))
DEFAULT_FRAGMENTS = 8
DEFAULT_QUALITY = "320"

StatusCallback = Callable[[str], None]


class SoundCloudDownloadError(RuntimeError):
    """Raised when a SoundCloud URL cannot be expanded or downloaded."""


@dataclass(frozen=True)
class DownloadEntry:
    url: str
    id: str | None = None
    title: str | None = None
    artist: str | None = None
    artwork_url: str | None = None
    downloadable: bool | None = None

    @property
    def label(self) -> str:
        return self.title or self.url


@dataclass(frozen=True)
class DownloadResult:
    entry: DownloadEntry
    ok: bool
    output_paths: tuple[Path, ...] = ()
    error: str | None = None
    download_method: str = "yt-dlp"
    fallback_attempted: bool = False
    primary_error: str | None = None


@dataclass(frozen=True)
class DownloadPlan:
    entries: list[DownloadEntry]
    title: str = ""


class _YtdlpLogger:
    def __init__(self, verbose: bool) -> None:
        self.verbose = verbose

    def debug(self, msg: str) -> None:
        if self.verbose:
            print(msg)

    def warning(self, msg: str) -> None:
        if self.verbose:
            print(f"warning: {msg}")

    def error(self, msg: str) -> None:
        if self.verbose:
            print(f"error: {msg}", file=sys.stderr)


def validate_soundcloud_url(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not (
        host == "soundcloud.com" or host.endswith(".soundcloud.com")
    ):
        raise ValueError(f"expected a SoundCloud URL, got: {url}")
    return url


def resolve_ffmpeg_location(explicit: str | None = None) -> str:
    if explicit:
        found = shutil.which(explicit)
        if found:
            return found
        path = Path(explicit).expanduser()
        if path.exists():
            return str(path)
        raise SoundCloudDownloadError(f"ffmpeg not found at: {explicit}")

    found = shutil.which("ffmpeg")
    if found:
        return found

    try:
        import imageio_ffmpeg
    except ImportError as exc:
        raise SoundCloudDownloadError(
            "ffmpeg is required for MP3 conversion. Install ffmpeg or install "
            "the backend dependencies so imageio-ffmpeg is available."
        ) from exc

    ffmpeg = Path(imageio_ffmpeg.get_ffmpeg_exe())
    if not ffmpeg.exists():
        raise SoundCloudDownloadError(f"imageio-ffmpeg returned a missing binary: {ffmpeg}")
    return str(ffmpeg)


def collect_download_plan(urls: Sequence[str], *, verbose: bool = False) -> DownloadPlan:
    if not urls:
        return DownloadPlan([])

    ydl_cls = _youtube_dl_cls()
    opts = {
        "extract_flat": "in_playlist",
        "skip_download": True,
        "quiet": not verbose,
        "no_warnings": not verbose,
        "ignoreerrors": False,
        "ignore_no_formats_error": True,
        "extractor_args": {"soundcloud": {"formats": ["none"]}},
        "socket_timeout": 15,
        "logger": _YtdlpLogger(verbose),
    }

    entries: list[DownloadEntry] = []
    collection_titles: list[str] = []
    token = os.environ.get("SOUNDCLOUD_ACCESS_TOKEN", "").strip()
    with ydl_cls(opts) as ydl:
        for url in urls:
            validate_soundcloud_url(url)
            profile = re.fullmatch(r"/([\w-]+)/likes/?", urlparse(url).path)
            if token and profile:
                try:
                    info = soundcloud_original.likes(profile.group(1), token)
                except soundcloud_original.SoundCloudAPIError as exc:
                    raise SoundCloudDownloadError(str(exc)) from exc
            else:
                info = ydl.extract_info(url, download=False)
            title = _collection_title(info, url)
            if title:
                collection_titles.append(title)
            entries.extend(_flatten_info(info))

    deduped: list[DownloadEntry] = []
    seen: set[str] = set()
    for entry in entries:
        if entry.url.startswith(("http://", "https://")):
            validate_soundcloud_url(entry.url)
        key = entry.id or entry.url
        if key in seen:
            continue
        seen.add(key)
        deduped.append(entry)

    title = collection_titles[0] if len(set(collection_titles)) == 1 else ""
    return DownloadPlan(entries=deduped, title=title)


def download_entries(
    entries: Sequence[DownloadEntry],
    *,
    output_dir: Path,
    workers: int = DEFAULT_WORKERS,
    quality: str = DEFAULT_QUALITY,
    fragments: int = DEFAULT_FRAGMENTS,
    ffmpeg: str | None = None,
    archive: Path | None = None,
    verbose: bool = False,
    status: StatusCallback | None = None,
) -> list[DownloadResult]:
    if workers < 1:
        raise ValueError("workers must be at least 1")
    if fragments < 1:
        raise ValueError("fragments must be at least 1")
    if not entries:
        return []

    output_dir = output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    token = os.environ.get("SOUNDCLOUD_ACCESS_TOKEN", "").strip()
    existing = local_track_index(output_dir)
    needs_download = any(e.id not in existing and e.downloadable is not False for e in entries)
    ffmpeg_location = resolve_ffmpeg_location(ffmpeg) if needs_download else ""
    if needs_download:
        from .native_engine import enabled
        if enabled():
            from .rust_downloader import register
            register()

    if archive:
        archive = archive.expanduser()
        _retry_missing_archived_entries(archive, existing, entries)
    lock = threading.Lock()
    results: list[DownloadResult | None] = [None] * len(entries)
    archived: set[str] = set()

    def emit(index: int, message: str) -> None:
        if status is not None:
            with lock:
                status(f"[{index + 1}/{len(entries)}] {message}")

    def finish(index: int, result: DownloadResult) -> None:
        results[index] = result
        if not result.ok:
            emit(index, f"failed {result.entry.label}: {result.error}")
            return
        track_id = result.entry.id
        # Stale entries were removed in a single pass. Append only after the
        # validated MP3 is visible, without rereading a large archive per song.
        if archive and track_id and track_id not in existing:
            with lock:
                if track_id not in archived:
                    archive.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open("a", encoding="utf-8") as file:
                        file.write(f"soundcloud {track_id}\n")
                    archived.add(track_id)
        files = ", ".join(path.name for path in result.output_paths)
        emit(index, f"saved {files or result.entry.label}")

    def primary(index: int, entry: DownloadEntry) -> DownloadResult:
        emit(index, f"downloading {entry.label}")
        try:
            return _download_one(
                entry, output_dir=output_dir, quality=quality, fragments=fragments,
                ffmpeg_location=ffmpeg_location, verbose=verbose,
            )
        except Exception as exc:  # The extractor and its postprocessors have different errors.
            # Never store raw errors that may contain temporary signed URLs.
            if "HTTP Error 429" in str(exc):
                reason = "SoundCloud rate limit reached. Try again later."
                return DownloadResult(entry, False, error=reason, download_method="none")
            reason = "SoundCloud did not provide an original download."
            if not token:
                reason += " Add an access token or choose a local file."
            return DownloadResult(entry, False, error=reason, primary_error=reason)

    def authenticated(index: int, previous: DownloadResult | None = None) -> None:
        entry = previous.entry if previous else entries[index]
        action = "retrying original" if previous else "downloading original"
        emit(index, f"{action} {entry.label}")
        try:
            path, entry = _download_original(entry, output_dir, token, ffmpeg_location, quality)
            result = DownloadResult(entry, True, (path,), download_method="soundcloud-original")
        except Exception as exc:
            reason = str(exc) if isinstance(exc, soundcloud_original.SoundCloudAPIError) else "Original download failed."
            result = DownloadResult(entry, False, error=f"{reason} Choose a local file.", download_method="none")
        if previous:
            result = replace(result, fallback_attempted=True, primary_error=previous.error)
        finish(index, result)

    # Signed-in originals have a separate capped queue so slow requests do
    # not block public downloads. Publish progress immediately in both pools.
    worker_count = min(workers, len(entries))
    with (
        ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="crate-primary") as public,
        ThreadPoolExecutor(max_workers=min(4, worker_count), thread_name_prefix="crate-original") as oauth,
    ):
        pending, authorized = {}, []
        for index, entry in enumerate(entries):
            if entry.id in existing:
                emit(index, f"already downloaded {entry.label}")
                finish(index, DownloadResult(entry, True, tuple(existing[entry.id])))
            elif entry.downloadable is False:
                finish(index, DownloadResult(entry, False, error="Original download unavailable. Choose a local file.",
                                             download_method="none"))
            elif token and entry.downloadable is True:
                # Signed-in Likes already identified an eligible original.
                authorized.append(oauth.submit(authenticated, index))
            else:
                pending[public.submit(primary, index, entry)] = index
        for future in as_completed(pending):
            index = pending[future]
            result = future.result()
            if not result.ok and token and result.download_method != "none":
                authorized.append(oauth.submit(authenticated, index, result))
            else:
                finish(index, result)
        for future in authorized:
            future.result()
    return [result for result in results if result is not None]


def _retry_missing_archived_entries(archive: Path, existing: dict[str, list[Path]], entries: Sequence[DownloadEntry]) -> None:
    if not archive.is_file():
        return
    missing = {f"soundcloud {entry.id}" for entry in entries if entry.id and entry.id not in existing}
    original = archive.read_text()
    updated = "".join(line for line in original.splitlines(keepends=True) if line.strip() not in missing)
    if updated != original:
        temporary = archive.with_name(f".{archive.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(updated)
            os.replace(temporary, archive)
        finally:
            temporary.unlink(missing_ok=True)


def _write_download_metadata(path: Path, entry: DownloadEntry) -> None:
    from mutagen.easyid3 import EasyID3
    from mutagen.id3 import ID3NoHeaderError
    try:
        tags = EasyID3(path)
    except ID3NoHeaderError:
        tags = EasyID3()
    if entry.title and entry.title != entry.id:
        tags["title"] = entry.title
    if entry.artist:
        tags["artist"] = entry.artist
    tags.save(path)


def _download_destination(output_dir: Path, entry: DownloadEntry) -> Path:
    title = entry.title or urlparse(entry.url).path.rstrip("/").rsplit("/", 1)[-1]
    title = re.sub(r"[\x00-\x1f/:\\]+", "-", title).strip(" .-")
    title = title.encode("utf-8")[:180].decode("utf-8", errors="ignore") or "SoundCloud track"
    track_id = re.sub(r"[^A-Za-z0-9_-]", "", entry.id or "")
    suffix = f" [{track_id}]" if track_id else ""
    return output_dir / f"{title}{suffix}.mp3"


def _download_one(
    entry: DownloadEntry,
    *,
    output_dir: Path,
    quality: str,
    fragments: int,
    ffmpeg_location: str,
    verbose: bool,
) -> DownloadResult:
    from mutagen.mp3 import MP3

    with tempfile.TemporaryDirectory(dir=output_dir, prefix=".crate-") as target:
        opts = _download_options(
            output_dir=Path(target), quality=quality, fragments=fragments,
            ffmpeg_location=ffmpeg_location, verbose=verbose,
        )
        ydl_cls = _youtube_dl_cls()
        with ydl_cls(opts) as ydl:
            info = ydl.extract_info(entry.url, download=False) or {}
            resolved_id = _pick_str(info, "id")
            if entry.id and resolved_id and resolved_id != entry.id:
                return DownloadResult(entry, False, error="SoundCloud returned a different track.",
                                      download_method="none")
            if not entry.id:
                entry = replace(entry, id=resolved_id)
            entry = _with_metadata(entry, info)
            # Preserve the metadata for a local replacement if no original
            # exists. Never substitute a stream, preview or unrelated file.
            if entry.downloadable is False:
                return DownloadResult(entry, False, download_method="none",
                                      error="Original download unavailable. Choose a local file.")
            if not resolved_id or info.get("format_id") != "download":
                reason = "No original download available. Add an access token or choose a local file."
                return DownloadResult(entry, False, error=reason, primary_error=reason)
            ydl.process_ie_result(info, download=True)
        files = local_track_index(Path(target)).get(entry.id)
        if not files:
            raise SoundCloudDownloadError("Download completed without a local MP3.")
        source = files[0]
        MP3(source)
        embed_cover(source, entry.artwork_url)
        destination = output_dir / source.name
        os.replace(source, destination)
        return DownloadResult(entry, True, (destination,))


def _download_original(
    entry: DownloadEntry, output_dir: Path, token: str, ffmpeg: str, quality: str
) -> tuple[Path, DownloadEntry]:
    """Publish an authenticated original only after conversion and validation."""
    with tempfile.TemporaryDirectory(dir=output_dir, prefix=".crate-original-") as staging:
        source, fields = soundcloud_original.fetch_original(entry.id or "", Path(staging), token)
        entry = _with_metadata(entry, fields)
        converted = Path(staging) / "converted.mp3"
        _convert_audio(source, converted, ffmpeg, quality)
        _write_download_metadata(converted, entry)
        embed_cover(converted, entry.artwork_url)
        destination = _download_destination(output_dir, entry)
        os.replace(converted, destination)
        return destination, entry


def import_local_replacement(
    source: Path,
    *,
    output_dir: Path,
    track_id: str,
    title: str,
    ffmpeg: str | None = None,
) -> Path:
    """Copy or convert a user-supplied licensed file into the managed folder."""
    source = source.expanduser().resolve()
    if not source.is_file():
        raise SoundCloudDownloadError(f"replacement audio file not found: {source}")
    if source.suffix.lower() not in {".mp3", ".wav", ".aiff", ".aif", ".flac", ".m4a", ".aac", ".ogg", ".opus"}:
        raise SoundCloudDownloadError(f"unsupported replacement audio type: {source.suffix or 'none'}")
    if not re.fullmatch(r"\d+", track_id):
        raise ValueError("a numeric SoundCloud track ID is required")

    output_dir = output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = _download_destination(output_dir, DownloadEntry("", track_id, title))
    if source == destination:
        return destination

    with tempfile.TemporaryDirectory(dir=output_dir, prefix=".crate-replacement-") as staging:
        temporary = Path(staging) / "converted.mp3"
        _convert_audio(source, temporary, ffmpeg, DEFAULT_QUALITY)
        os.replace(temporary, destination)
    return destination


def _convert_audio(source: Path, destination: Path, ffmpeg: str | None, quality: str) -> None:
    from mutagen.mp3 import MP3

    if source.suffix.lower() == ".mp3":
        shutil.copy2(source, destination)
    else:
        completed = subprocess.run(
            [
                resolve_ffmpeg_location(ffmpeg), "-hide_banner", "-loglevel", "error",
                "-nostdin", "-protocol_whitelist", "file", "-i", str(source),
                "-vn", "-map_metadata", "0", "-codec:a", "libmp3lame",
                "-b:a", f"{quality}k", str(destination),
            ],
            capture_output=True, text=True, check=False,
        )
        if completed.returncode != 0:
            detail = completed.stderr.strip().splitlines()[-1:] or ["conversion failed"]
            raise SoundCloudDownloadError(detail[0])
    MP3(destination)


def _download_options(
    *,
    output_dir: Path,
    quality: str,
    fragments: int,
    ffmpeg_location: str,
    verbose: bool,
) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "format": "download",
        "extractor_args": {"soundcloud": {"formats": ["none"]}},
        "socket_timeout": 20,
        "ignore_no_formats_error": True,
        "outtmpl": {
            "default": str(output_dir / "%(title).200B [%(id)s].%(ext)s"),
        },
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": quality,
            },
            {"key": "FFmpegMetadata", "add_metadata": True},
        ],
        "ffmpeg_location": ffmpeg_location,
        "concurrent_fragment_downloads": fragments,
        "continuedl": True,
        "ignoreerrors": False,
        "noplaylist": True,
        "no_warnings": not verbose,
        "quiet": not verbose,
        "retries": 10,
        "windowsfilenames": True,
        "logger": _YtdlpLogger(verbose),
    }
    from .native_engine import enabled
    if enabled():
        opts["external_downloader"] = "crate"
    return opts


def _artwork_url(info: dict[str, Any]) -> str | None:
    thumbnails = [
        item for item in (info.get("thumbnails") or [])
        if isinstance(item, dict) and item.get("url")
    ]
    for item in thumbnails:
        if item.get("id") == "t500x500" or "-t500x500.jpg" in item["url"]:
            return item["url"]
    sized = [item for item in thumbnails if isinstance(item.get("width"), int) and 0 < item["width"] <= 500]
    if sized:
        return max(sized, key=lambda item: item["width"])["url"]
    url = _pick_str(info, "artwork_url") or _pick_str(info, "thumbnail")
    if not url:
        return None
    return re.sub(r"-(?:large|original)\.(?:jpe?g|png)$", "-t500x500.jpg", url)


def _with_metadata(entry: DownloadEntry, info: dict[str, Any]) -> DownloadEntry:
    unavailable = (
        info.get("downloadable") is False or info.get("has_downloads_left") is False
        or info.get("has_drm") or info.get("access") in {"preview", "blocked"}
        or info.get("policy") in {"SNIP", "BLOCK"}
        or info.get("is_preview") or str(info.get("format_id", "")).endswith("_preview")
    )
    return replace(
        entry,
        downloadable=False if unavailable else entry.downloadable,
        title=entry.title if entry.title and entry.title != entry.id else _pick_str(info, "title") or entry.title,
        artist=entry.artist or _pick_str(info, "artist") or _pick_str(info, "uploader"),
        artwork_url=_artwork_url(info) or entry.artwork_url,
    )


def _flatten_info(info: dict[str, Any] | None) -> list[DownloadEntry]:
    if not info:
        return []
    if "entries" in info:
        entries: list[DownloadEntry] = []
        for child in info.get("entries") or []:
            entries.extend(_flatten_info(child))
        return entries

    url = _pick_str(info, "webpage_url") or _pick_str(info, "original_url") or _pick_str(info, "url")
    if not url:
        return []
    entry = DownloadEntry(url=url, id=_pick_str(info, "id"), downloadable=info.get("downloadable"))
    return [_with_metadata(entry, info)]


def local_track_index(output_dir: Path) -> dict[str, list[Path]]:
    """One directory scan even for large likes collections."""
    index: dict[str, list[Path]] = {}
    for path in sorted(output_dir.expanduser().resolve().glob("*.mp3")):
        match = re.search(r"\[([^]]+)\]\.mp3$", path.name)
        if match and path.is_file() and path.stat().st_size > 0:
            index.setdefault(match.group(1), []).append(path)
    return index


def _collection_title(info: dict[str, Any] | None, url: str) -> str:
    if not info or "entries" not in info:
        return ""

    title = (
        _pick_str(info, "title")
        or _pick_str(info, "playlist_title")
        or _pick_str(info, "album")
        or ""
    ).strip()
    if title:
        return _clean_collection_title(title)

    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    if parts[-1:] == ["likes"] and parts[:1]:
        return f"{parts[0]} Likes"
    if "sets" in parts:
        index = parts.index("sets")
        if index + 1 < len(parts):
            return _slug_title(parts[index + 1])
    return _slug_title(parts[-1]) if parts else "SoundCloud"


def _clean_collection_title(title: str) -> str:
    title = title.strip()
    for suffix in (
        " playlist | Listen on SoundCloud",
        " playlist online for free on SoundCloud",
        " | Free Listening on SoundCloud",
    ):
        if title.endswith(suffix):
            title = title[: -len(suffix)].strip()
    return title


def _slug_title(value: str) -> str:
    return value.replace("-", " ").replace("_", " ").strip() or "SoundCloud"


def _pick_str(info: dict[str, Any], key: str) -> str | None:
    value = info.get(key)
    if value is None:
        return None
    return str(value)


def _youtube_dl_cls():
    from yt_dlp import YoutubeDL

    return YoutubeDL
