"""Best-effort SoundCloud cover art for portable MP3s and the desktop library."""
from __future__ import annotations

import os
import subprocess
import tempfile
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from mutagen import MutagenError
from mutagen.id3 import APIC, ID3, ID3NoHeaderError, PictureType

_MAX_BYTES = 5 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _download(url: str) -> bytes:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not (parsed.hostname or "").endswith(".sndcdn.com")
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
    ):
        return b""
    # Don't follow an arbitrary URL in track metadata, even via a CDN redirect.
    request = Request(url, headers={"Accept": "image/jpeg,image/png,image/webp"})
    with build_opener(_NoRedirect()).open(request, timeout=5) as response:
        if int(response.headers.get("Content-Length", 0)) > _MAX_BYTES:
            return b""
        return response.read(_MAX_BYTES + 1)


def _jpeg(data: bytes) -> bytes:
    if not data or len(data) > _MAX_BYTES:
        return b""
    if data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9"):
        return data
    if not (data.startswith(b"\x89PNG\r\n\x1a\n") or
            (data.startswith(b"RIFF") and data[8:12] == b"WEBP")):
        return b""

    # Reuse the bundled converter for the less common PNG/WebP covers.
    from .soundcloud_downloader import resolve_ffmpeg_location

    decoder = "png" if data.startswith(b"\x89PNG") else "webp"
    result = subprocess.run(
        [resolve_ffmpeg_location(), "-v", "error", "-max_pixels", "25000000",
         "-f", "image2pipe", "-c:v", decoder, "-i", "pipe:0", "-frames:v", "1",
         "-vf", "scale='min(500,iw)':-1", "-q:v", "3", "-f", "mjpeg", "pipe:1"],
        input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8, check=True,
    )
    return result.stdout


def _front(pictures):
    return next((p for p in pictures if p.type == PictureType.COVER_FRONT and p.data), None)


def embed_cover(path: Path, artwork_url: str | None, *, cached: Path | None = None) -> bool:
    """Add a front cover to a managed MP3, preserving all existing artwork."""
    if path.suffix.lower() != ".mp3" or not (artwork_url or cached) or not path.is_file():
        return False
    try:
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        if _front(tags.getall("APIC")):
            return True
        data = _jpeg(cached.read_bytes() if cached else _download(artwork_url or ""))
        if not data:
            return False
        # ID3 keys pictures by description, independent of picture type.
        desc = "Crate"
        while f"APIC:{desc}" in tags:
            desc += " "
        tags.add(APIC(encoding=3, mime="image/jpeg", type=PictureType.COVER_FRONT,
                      desc=desc, data=data))
        tags.save(path)
        return True
    except (MutagenError, HTTPException, OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        # A missing image or a temporary CDN failure shouldn't discard the track.
        return False


def _embedded_data(path: Path) -> bytes:
    if path.suffix.lower() == ".mp3":
        pictures = ID3(path).getall("APIC")
    else:
        from mutagen import File

        audio = File(path)
        if audio is None:
            return b""
        pictures = getattr(audio, "pictures", None)
        if pictures is None:
            tags = audio.tags
            if tags is None:
                return b""
            covers = tags.get("covr")
            if covers:
                return bytes(covers[0])
            pictures = tags.getall("APIC") if hasattr(tags, "getall") else []
    cover = _front(pictures) or next((p for p in pictures if p.data), None)
    return cover.data if cover else b""


def extract_cover(path: Path, destination: Path) -> bool:
    """Publish a local JPEG for Rekordbox and Swift; never access the network."""
    if path == destination:
        return False
    try:
        if (destination.is_file() and destination.stat().st_size and
                destination.stat().st_mtime_ns >= path.stat().st_mtime_ns):
            return True
        data = _jpeg(_embedded_data(path))
        if not data:
            return False
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
            temporary = Path(output.name)
            try:
                output.write(data)
                output.close()
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
        return True
    except (MutagenError, OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return False


def _public_metadata(track_id: str) -> dict:
    """Use only a numeric public ID. Never send a private permalink or session token."""
    import json
    from urllib.parse import urlencode

    if not track_id.isascii() or not track_id.isdigit():
        return {}
    params = urlencode({"url": f"https://api.soundcloud.com/tracks/{track_id}", "format": "json"})
    with build_opener(_NoRedirect()).open(
        f"https://soundcloud.com/oembed?{params}", timeout=4
    ) as response:
        result = json.loads(response.read(256 * 1024))
    return result if isinstance(result, dict) else {}


def cached_cover(path: Path, track_id: str) -> Path | None:
    if not track_id or not track_id.isascii() or not track_id.isdigit():
        return None
    return path.parent / ".track-analysis" / "covers" / f"{track_id}.jpg"


def prepare_cover(path: Path, track_id: str, artwork_url: str | None) -> str:
    """Reuse embedded covers. For existing audio keep any fetched cover alongside the analysis."""
    destination = cached_cover(path, track_id)
    if destination is None:
        return ""
    author = ""
    try:
        if destination.is_file() and destination.stat().st_size:
            return ""
        if extract_cover(path, destination):
            return ""
        if not artwork_url:
            info = _public_metadata(track_id)
            author = str(info.get("author_name") or "")
            artwork_url = str(info.get("thumbnail_url") or "")
        if not artwork_url:
            return author
        data = _jpeg(_download(artwork_url))
        if data:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
                tmp = Path(stream.name)
                try:
                    stream.write(data)
                    stream.close()
                    os.replace(tmp, destination)
                finally:
                    tmp.unlink(missing_ok=True)
    except (MutagenError, OSError, HTTPException, ValueError, RuntimeError, subprocess.SubprocessError):
        pass
    return author
