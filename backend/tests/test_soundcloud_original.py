"""Offline integration coverage for SoundCloud discovery and original-file downloads."""
from __future__ import annotations

import json
import wave
from email.message import Message
from io import BytesIO
from urllib.error import HTTPError
from urllib.request import Request

import pytest
from mutagen.easyid3 import EasyID3
from yt_dlp import YoutubeDL
from yt_dlp.extractor.soundcloud import SoundcloudBaseIE

from app import soundcloud_downloader as sc
from app import soundcloud_original as api

_original_urlopen = YoutubeDL.urlopen
TRACK = "https://soundcloud.com/crate-fixture/wave"
API = "https://api.soundcloud.com"
COVER = "https://i1.sndcdn.com/artworks-test-t500x500.jpg"
ORIGINAL = {
    "urn": "soundcloud:tracks:47",
    "title": "Example",
    "user": {"username": "Fixture Artist"},
    "permalink_url": TRACK,
    "downloadable": True,
    "download_url": f"{API}/tracks/47/download",
    "artwork_url": "https://i1.sndcdn.com/artworks-test-large.jpg",
}


def forbidden(*args, **kwargs):
    pytest.fail("Unexpected network request")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("CRATE_ENGINE", "python")
    monkeypatch.delenv("SOUNDCLOUD_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(YoutubeDL, "urlopen", forbidden)
    monkeypatch.setattr(api, "build_opener", forbidden)
    monkeypatch.setattr(sc, "embed_cover", lambda path, url: False)


class Response(BytesIO):
    def __init__(self, data, mime="application/json", length=None):
        if isinstance(data, dict):
            data = json.dumps(data).encode()
        super().__init__(data)
        self.headers = Message()
        self.headers["Content-Type"] = mime
        self.headers["Content-Length"] = str(length if length is not None else len(data))


def fake_api(monkeypatch, *responses):
    requests = []
    queue = iter(responses)

    class Opener:
        def open(self, request, timeout):
            assert request.get_header("Authorization") == "OAuth fixture-token"
            assert "fixture-token" not in request.full_url
            requests.append(request.full_url)
            return next(queue)

    monkeypatch.setenv("SOUNDCLOUD_ACCESS_TOKEN", "fixture-token")
    monkeypatch.setattr(api, "build_opener", lambda handler: Opener())
    return requests


def silence():
    buffer = BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(bytes(44100 * 2))
    return buffer.getvalue()


def test_anonymous_routing_with_real_offline_extractor(monkeypatch, tmp_path):
    track = {"id": 47, "title": "Example", "permalink_url": TRACK, "user": {"username": "Fixture Artist"}}

    def respond(self, url, *args, **kwargs):
        if "/users/1/likes" in url:
            return {"collection": [{"track": track}]}
        if "sets" in url:
            return {"title": "Test Set", "id": 42, "tracks": [track]}
        if "wave" in url:
            return track
        return {"id": 1, "username": "Fixture Artist"}

    monkeypatch.setattr(SoundcloudBaseIE, "_initialize_pre_login", lambda self: setattr(self, "_CLIENT_ID", "fixture"))
    monkeypatch.setattr(SoundcloudBaseIE, "_call_api", respond)
    for slug in ("wave", "sets/example", "likes"):
        plan = sc.collect_download_plan(["https://soundcloud.com/crate-fixture/" + slug])
        assert [item.id for item in plan.entries] == ["47"]
        assert plan.entries[0].url == TRACK
    result = sc.download_entries(plan.entries, output_dir=tmp_path)[0]
    assert not result.ok and not result.fallback_attempted
    assert result.entry.title == "Example" and result.entry.artist == "Fixture Artist"
    assert "local file" in result.error
    assert not list(tmp_path.iterdir())


def test_signed_in_likes_preserve_order_and_skip_known_restrictions(monkeypatch, tmp_path):
    another = dict(ORIGINAL, urn="soundcloud:tracks:8", downloadable=False)
    next_page = f"{API}/users/soundcloud:users:1/likes/tracks?cursor=abc"
    requests = fake_api(
        monkeypatch, Response({"urn": "soundcloud:users:1"}),
        Response({"collection": [another], "next_href": next_page}),
        Response({"collection": [{"track": ORIGINAL}, another]}),
    )
    plan = sc.collect_download_plan(["https://soundcloud.com/crate-fixture/likes?x=y"])
    assert plan.title == "crate-fixture Likes"
    assert [e.id for e in plan.entries] == ["8", "47"]
    assert [e.downloadable for e in plan.entries] == [False, True]
    assert plan.entries[1].artwork_url == COVER
    assert requests[-1] == next_page
    monkeypatch.setattr(sc, "_download_one", forbidden)
    result = sc.download_entries(plan.entries[:1], output_dir=tmp_path)[0]
    assert not result.ok and not result.fallback_attempted
    cached = tmp_path / "Already here [8].mp3"
    cached.write_bytes(b"existing")
    assert sc.download_entries(plan.entries[:1], output_dir=tmp_path)[0].output_paths == (cached,)
    assert len(requests) == 3


@pytest.mark.parametrize("known", [True, None])
def test_authorized_original_recovers_converts_tags_and_caches(monkeypatch, tmp_path, known):
    requests = fake_api(monkeypatch, Response(ORIGINAL), Response(silence(), "audio/wav"))
    calls, artwork, messages = [], [], []

    def primary(entry, **kwargs):
        calls.append(entry)
        raise RuntimeError("private signed URL")

    monkeypatch.setattr(sc, "_download_one", primary)
    monkeypatch.setattr(sc, "embed_cover", lambda path, url: artwork.append(url))
    archive = tmp_path / "archive.txt"
    entry = sc.DownloadEntry(TRACK, "47", downloadable=known)
    result = sc.download_entries([entry], output_dir=tmp_path, archive=archive, status=messages.append)[0]
    assert result.ok and result.download_method == "soundcloud-original"
    assert result.fallback_attempted == (known is None)
    assert len(calls) == (0 if known else 1)
    file = tmp_path / "Example [47].mp3"
    assert result.output_paths == (file,)
    assert EasyID3(file)["artist"] == ["Fixture Artist"]
    assert artwork == [COVER]
    assert archive.read_text() == "soundcloud 47\n"
    assert "fixture-token" not in str(messages) and "private signed URL" not in str(result)
    assert sc.download_entries([entry], output_dir=tmp_path)[0].ok
    assert requests == [f"{API}/tracks/soundcloud:tracks:47", ORIGINAL["download_url"]]


@pytest.mark.parametrize("changes", [
    {"downloadable": False}, {"has_downloads_left": False}, {"has_drm": True},
    {"access": "preview"}, {"access": "blocked"}, {"policy": "BLOCK"},
    {"download_url": f"{API}/tracks/47/streams"}, {"download_url": f"{API}/tracks/8/download"},
    {"download_url": "https://api.soundcloud.com.example.org/tracks/47/download"},
    {"urn": "soundcloud:tracks:8"}, {"download_url": None},
])
def test_refuse_non_original_or_unrelated_destinations(monkeypatch, tmp_path, changes):
    requests = fake_api(monkeypatch, Response(dict(ORIGINAL, **changes)))
    with pytest.raises(api.SoundCloudAPIError):
        api.fetch_original("47", tmp_path, "fixture-token")
    assert len(requests) == 1 and not list(tmp_path.iterdir())


def test_incomplete_download_never_published_or_archived(monkeypatch, tmp_path):
    fake_api(monkeypatch, Response(ORIGINAL), Response(b"partial", "audio/mpeg", length=500))
    result = sc.download_entries([sc.DownloadEntry(TRACK, "47", downloadable=True)],
                                 output_dir=tmp_path, archive=tmp_path / "archive.txt")[0]
    assert not result.ok and "Incomplete" in result.error
    assert not list(tmp_path.iterdir())


def test_auth_only_follows_exact_api_origin():
    request = Request(f"{API}/resolve")
    request.add_unredirected_header("Authorization", "OAuth fixture-token")
    redirect = api._SoundCloudRedirect().redirect_request

    def follow(url):
        return redirect(request, None, 302, "Found", {}, url)

    assert follow(f"{API}/users/1").get_header("Authorization") == "OAuth fixture-token"
    assert follow("https://cf-media.sndcdn.com/audio").get_header("Authorization") is None
    for invalid in ("http://api.soundcloud.com/users/1", "https://other.example.com/",
                    "https://api.soundcloud.com@host.example.com/"):
        with pytest.raises(api.SoundCloudAPIError):
            follow(invalid)


def test_expired_token_has_actionable_message_without_secret(monkeypatch):
    class Opener:
        def open(self, request, timeout):
            raise HTTPError("https://example.org/?signature=private", 401, "denied", {}, None)

    monkeypatch.setattr(api, "build_opener", lambda handler: Opener())
    with pytest.raises(api.SoundCloudAPIError, match="expired") as err:
        api.likes("fixture", "fixture-token")
    assert "fixture-token" not in str(err.value) and "signature" not in str(err.value)


@pytest.mark.parametrize("engine,interrupt", [("python", False), ("rust", False), ("rust", True)])
def test_creator_enabled_original_pipeline_offline(monkeypatch, tmp_path, engine, interrupt):
    """Exercise the real extractor and converter against silence on loopback."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    payload = silence()
    received, native_calls = [], []
    if engine == "rust":
        from app import _native
        download = _native.download_many

        def capture(jobs, headers, workers, retries, split):
            native_calls.append((jobs[0][0], workers, split))
            if interrupt:
                raise OSError("Transfer interrupted")
            return download(jobs, headers, workers, retries, split)

        monkeypatch.setattr(_native, "download_many", capture)

    class Server(BaseHTTPRequestHandler):
        def do_HEAD(self):
            assert self.path == "/file.wav"
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()

        def do_GET(self):
            self.do_HEAD()
            received.append(self.path)
            self.wfile.write(payload)

    monkeypatch.setenv("CRATE_ENGINE", engine)
    monkeypatch.setattr(SoundcloudBaseIE, "_initialize_pre_login", lambda self: setattr(self, "_CLIENT_ID", "fixture"))
    monkeypatch.setattr(SoundcloudBaseIE, "_call_api",
                        lambda *args, **kwargs: dict(ORIGINAL, id=47, has_downloads_left=True, artwork_url=None))
    with ThreadingHTTPServer(("127.0.0.1", 0), Server) as server:
        base = f"http://127.0.0.1:{server.server_port}/"
        monkeypatch.setattr(SoundcloudBaseIE, "_download_json",
                            lambda *args, **kwargs: {"redirectUri": base + "file.wav"})

        def local(self, request):
            assert request.url.startswith(base)
            return _original_urlopen(self, request)

        monkeypatch.setattr(YoutubeDL, "urlopen", local)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            archive = tmp_path / "archive.txt"
            result = sc.download_entries([sc.DownloadEntry(TRACK, "47")],
                                         output_dir=tmp_path, fragments=4, archive=archive)[0]
        finally:
            server.shutdown()
            thread.join()
    assert result.ok and not result.fallback_attempted
    assert received == ["/file.wav"]
    if engine == "rust":
        assert native_calls == [(base + "file.wav", 4, True)]
    assert result.output_paths == (tmp_path / "Example [47].mp3",)
    assert archive.read_text() == "soundcloud 47\n"


@pytest.mark.parametrize("metadata", [
    {"format_id": "hls_mp3_preview"}, {"access": "blocked"},
    {"has_drm": True}, {"downloadable": False}, {"has_downloads_left": False},
    {"id": 48}, {"policy": "SNIP"},
])
def test_restricted_or_mismatched_public_metadata_is_terminal(monkeypatch, tmp_path, metadata):
    monkeypatch.setenv("SOUNDCLOUD_ACCESS_TOKEN", "fixture-token")
    monkeypatch.setattr(sc, "_download_original", forbidden)
    monkeypatch.setattr(YoutubeDL, "process_ie_result", forbidden)
    info = {"id": "47", "format_id": "download", **metadata}
    monkeypatch.setattr(YoutubeDL, "extract_info", lambda *args, **kwargs: info)
    result = sc.download_entries([sc.DownloadEntry(TRACK, "47")], output_dir=tmp_path)[0]
    assert not result.ok and not result.fallback_attempted
    assert not list(tmp_path.iterdir())


def test_rate_limit_is_reported_without_additional_requests(monkeypatch, tmp_path):
    monkeypatch.setenv("SOUNDCLOUD_ACCESS_TOKEN", "fixture-token")
    monkeypatch.setattr(sc, "_download_original", forbidden)

    def throttled(*args, **kwargs):
        raise RuntimeError("HTTP Error 429: Too Many Requests")

    monkeypatch.setattr(sc, "_download_one", throttled)
    result = sc.download_entries([sc.DownloadEntry(TRACK, "47")], output_dir=tmp_path)[0]
    assert "rate limit" in result.error and not result.fallback_attempted
