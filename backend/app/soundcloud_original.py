"""OAuth requests to SoundCloud for likes and creator-enabled original files.

Only use a track's download_url. A stream, preview, or storefront link is
not an original download. The token never goes into a URL or CDN request.
"""
from __future__ import annotations

import json
import re
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

_API = "https://api.soundcloud.com"
_MAX_ORIGINAL = 4 * 1024**3


class SoundCloudAPIError(RuntimeError):
    pass


def _api_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc == "api.soundcloud.com"


class _SoundCloudRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        if not _api_url(newurl) and not (
            parts.scheme == "https" and parts.netloc.endswith(".sndcdn.com")
            and parts.netloc == parts.hostname
        ):
            raise SoundCloudAPIError("Unexpected redirect from SoundCloud.")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        # /resolve redirects to /users/{urn}. Retain authorization only on
        # the original API host. File redirects to the CDN are already signed.
        auth = req.get_header("Authorization")
        if redirected and auth and _api_url(newurl):
            redirected.add_unredirected_header("Authorization", auth)
        return redirected


def _get(url: str, token: str):
    if not _api_url(url):
        raise SoundCloudAPIError("Unexpected SoundCloud API address.")
    if not token or not token.isascii() or not token.isprintable():
        raise SoundCloudAPIError("Invalid SoundCloud access token.")
    request = Request(url)
    request.add_unredirected_header("Authorization", f"OAuth {token}")
    try:
        return build_opener(_SoundCloudRedirect()).open(request, timeout=20)
    except HTTPError as exc:
        exc.close()
        message = {
            401: "SoundCloud access token expired or invalid.",
            403: "SoundCloud denied access to this item.",
            404: "This item is unavailable on SoundCloud.",
            429: "SoundCloud rate limit reached. Try again later.",
        }.get(exc.code, f"SoundCloud returned HTTP {exc.code}.")
        raise SoundCloudAPIError(message) from None
    except (HTTPException, OSError, ValueError):
        raise SoundCloudAPIError("Unable to connect to SoundCloud.") from None


def _metadata(url: str, token: str) -> dict:
    try:
        with _get(url, token) as response:
            data = json.loads(response.read(16 * 1024**2))
        if isinstance(data, dict):
            return data
    except (HTTPException, OSError, ValueError):
        pass
    raise SoundCloudAPIError("Incomplete SoundCloud metadata.")


def _id(item: dict, kind: str) -> str:
    identifier = str(item.get("urn") or item.get("id") or "").removeprefix(f"soundcloud:{kind}:")
    if not re.fullmatch(r"[0-9]+", identifier):
        raise SoundCloudAPIError("Missing SoundCloud ID.")
    return identifier


def _permitted(info: dict) -> bool:
    return (
        info.get("downloadable") is True
        and info.get("has_downloads_left") is not False
        and info.get("access") not in {"preview", "blocked"}
        and info.get("policy") not in {"SNIP", "BLOCK"}
        and not info.get("has_drm")
    )


def _track_fields(info: dict) -> dict:
    track_id = _id(info, "tracks")
    return {
        "id": track_id,
        "url": info.get("permalink_url") or f"{_API}/tracks/{track_id}",
        "title": info.get("title"),
        "artist": info.get("metadata_artist") or (info.get("user") or {}).get("username"),
        "artwork_url": info.get("artwork_url"),
        "downloadable": _permitted(info) if "downloadable" in info else None,
    }


def likes(user: str, token: str) -> dict:
    query = urlencode({"url": f"https://soundcloud.com/{user}"})
    profile = _metadata(f"{_API}/resolve?{query}", token)
    user_id = _id(profile, "users")
    url = f"{_API}/users/soundcloud:users:{user_id}/likes/tracks?linked_partitioning=true&limit=200"
    entries, seen = [], set()
    while url:
        if url in seen:
            raise SoundCloudAPIError("SoundCloud returned a repeated page of likes.")
        seen.add(url)
        page = _metadata(url, token)
        if not isinstance(page.get("collection"), list):
            raise SoundCloudAPIError("SoundCloud did not return a list of likes.")
        for item in page["collection"]:
            if isinstance(item, dict):
                track = item.get("track", item)
                if isinstance(track, dict) and (track.get("urn") or track.get("id")):
                    entries.append(_track_fields(track))
        url = page.get("next_href")
    return {"title": f"{user} Likes", "entries": entries}


def fetch_original(track_id: str, directory: Path, token: str) -> tuple[Path, dict]:
    if not re.fullmatch(r"[0-9]+", track_id):
        raise SoundCloudAPIError("No numeric SoundCloud ID for this track.")
    urn = f"soundcloud:tracks:{track_id}"
    info = _metadata(f"{_API}/tracks/{urn}", token)
    fields = _track_fields(info)
    url = info.get("download_url")
    if fields["id"] != track_id or not fields["downloadable"] or not url:
        raise SoundCloudAPIError("An original download is unavailable for this track.")
    if not _api_url(url) or unquote(urlsplit(url).path) not in {
        f"/tracks/{track_id}/download", f"/tracks/{urn}/download"
    }:
        raise SoundCloudAPIError("Invalid SoundCloud download address.")

    with _get(url, token) as response:
        expected = int(response.headers.get("Content-Length", 0))
        if expected > _MAX_ORIGINAL:
            raise SoundCloudAPIError("Oversized original file.")
        # Keep original MP3s intact. ffmpeg detects other formats from bytes.
        mime = response.headers.get_content_type()
        if not mime.startswith("audio/") and mime not in {"application/octet-stream", "application/ogg"}:
            raise SoundCloudAPIError("SoundCloud did not return an audio file.")
        extension = Path(response.headers.get_filename() or "").suffix.lower()
        mp3 = mime in {"audio/mpeg", "audio/mp3"} or extension == ".mp3"
        source = directory / ("original.mp3" if mp3 else "original.audio")
        written = 0
        with source.open("xb") as file:
            while data := response.read(256 * 1024):
                written += len(data)
                if written > _MAX_ORIGINAL:
                    raise SoundCloudAPIError("Oversized original file.")
                file.write(data)
        if not written or (expected and written != expected):
            raise SoundCloudAPIError("Incomplete SoundCloud download. Try again.")
    return source, fields
