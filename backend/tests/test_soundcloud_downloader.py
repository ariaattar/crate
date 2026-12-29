from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock

import pytest

from app import soundcloud_downloader as sc


def test_validate_soundcloud_url_rejects_other_hosts():
    with pytest.raises(ValueError):
        sc.validate_soundcloud_url("https://example.com/not-soundcloud")


def test_collect_download_entries_expands_and_dedupes(monkeypatch):
    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def extract_info(self, url, download=False):
            assert not download
            return {
                "_type": "playlist",
                "entries": [
                    {
                        "_type": "url_transparent",
                        "id": "1",
                        "url": "https://soundcloud.com/user/one",
                        "title": "One",
                    },
                    {
                        "_type": "url_transparent",
                        "id": "2",
                        "url": "https://soundcloud.com/user/two",
                        "title": "Two",
                    },
                    {
                        "_type": "url_transparent",
                        "id": "1",
                        "url": "https://soundcloud.com/user/one",
                        "title": "One duplicate",
                    },
                ],
            }

    monkeypatch.setattr(sc, "_youtube_dl_cls", lambda: FakeYDL)

    entries = sc.collect_download_plan(["https://soundcloud.com/me/sets/set"]).entries

    assert [entry.id for entry in entries] == ["1", "2"]
    assert [entry.url for entry in entries] == [
        "https://soundcloud.com/user/one",
        "https://soundcloud.com/user/two",
    ]


def test_collect_download_plan_reads_playlist_title(monkeypatch):
    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def extract_info(self, url, download=False):
            assert not download
            return {
                "_type": "playlist",
                "title": "set-2",
                "entries": [
                    {
                        "id": "1",
                        "url": "https://soundcloud.com/user/one",
                        "title": "One",
                    },
                ],
            }

    monkeypatch.setattr(sc, "_youtube_dl_cls", lambda: FakeYDL)

    plan = sc.collect_download_plan(["https://soundcloud.com/me/sets/set-2"])

    assert plan.title == "set-2"
    assert [entry.id for entry in plan.entries] == ["1"]


def test_download_options_only_request_original_files(tmp_path):
    opts = sc._download_options(
        output_dir=tmp_path, quality="256", fragments=4,
        ffmpeg_location="/tmp/ffmpeg", verbose=False,
    )
    assert opts["format"] == "download"
    assert opts["extractor_args"] == {"soundcloud": {"formats": ["none"]}}
    assert opts["postprocessors"][0]["preferredquality"] == "256"
    assert opts["concurrent_fragment_downloads"] == 4


def test_paths_for_entries_finds_existing_downloads_by_soundcloud_id(tmp_path):
    path = tmp_path / "Song [12345].mp3"
    path.write_bytes(b"mp3")

    assert sc.local_track_index(tmp_path) == {"12345": [path]}


def test_cached_entries_keep_reviewed_order_without_network(tmp_path):
    paths = [tmp_path / name for name in ["Zulu [3].mp3", "Alpha [1].mp3", "Middle [2].mp3"]]
    for path in paths:
        path.write_bytes(b"mp3")
    entries = [sc.DownloadEntry(f"https://soundcloud.com/u/{id_}", id=id_) for id_ in ["3", "1", "2"]]
    assert [r.output_paths[0] for r in sc.download_entries(entries, output_dir=tmp_path)] == paths


def test_signed_in_recovery_overlaps_public_and_is_limited_to_four(monkeypatch, tmp_path):
    monkeypatch.setenv("SOUNDCLOUD_ACCESS_TOKEN", "fixture-token")
    monkeypatch.setattr(sc, "resolve_ffmpeg_location", lambda _: "/ffmpeg")
    entered, release, primary_finished = Event(), Event(), Event()
    lock = Lock()
    active = peak = 0

    def primary(entry, **kwargs):
        if int(entry.id) <= 6:
            raise RuntimeError("Sign-in required")
        assert entered.wait(3), "public downloads did not overlap authorized originals"
        path = tmp_path / f"Primary [{entry.id}].mp3"
        path.write_bytes(b"ID3primary")
        primary_finished.set()
        return sc.DownloadResult(entry, True, (path,))

    def authorized(entry, output_dir, token, *args):
        nonlocal active, peak
        assert token == "fixture-token"
        with lock:
            active += 1
            peak = max(peak, active)
            if active == 4:
                entered.set()
        assert release.wait(5)
        destination = output_dir / f"Original [{entry.id}].mp3"
        destination.write_bytes(b"ID3recovered")
        with lock:
            active -= 1
        return destination, entry

    monkeypatch.setattr(sc, "_download_one", primary)
    monkeypatch.setattr(sc, "_download_original", authorized)
    entries = [sc.DownloadEntry(f"https://soundcloud.com/u/{i}", id=str(i)) for i in range(1, 9)]
    archive = tmp_path / "archive.txt"
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(sc.download_entries, entries, output_dir=tmp_path, workers=8, archive=archive)
        try:
            assert entered.wait(3), "authorized requests ran serially"
            assert primary_finished.wait(3), "authorized requests blocked public downloads"
        finally:
            release.set()
        results = future.result(timeout=5)
    assert peak == 4
    assert [result.entry for result in results] == entries
    assert [result.download_method for result in results] == ["soundcloud-original"] * 6 + ["yt-dlp"] * 2
    assert all(result.ok for result in results)
    assert sorted(archive.read_text().splitlines()) == [f"soundcloud {i}" for i in range(1, 9)]


def test_missing_archived_files_are_retried_but_failed_recovery_is_not_archived(monkeypatch, tmp_path):
    monkeypatch.setenv("SOUNDCLOUD_ACCESS_TOKEN", "fixture-token")
    monkeypatch.setattr(sc, "resolve_ffmpeg_location", lambda _: "/ffmpeg")
    archive = tmp_path / "archive.txt"
    archive.write_text("soundcloud 1\nsoundcloud 2\n")
    (tmp_path / "Existing [2].mp3").write_bytes(b"ID3existing")

    def primary(*args, **kwargs):
        assert archive.read_text() == "soundcloud 2\n"
        raise RuntimeError("private signed URL")

    def authorized(*args, **kwargs):
        raise sc.soundcloud_original.SoundCloudAPIError("Access denied.")

    monkeypatch.setattr(sc, "_download_one", primary)
    monkeypatch.setattr(sc, "_download_original", authorized)
    entry = sc.DownloadEntry("https://soundcloud.com/u/a", id="1")
    result = sc.download_entries([entry], output_dir=tmp_path, archive=archive)[0]
    assert not result.ok and result.fallback_attempted
    assert "Access denied" in result.error and "private signed URL" not in str(result)
    assert archive.read_text() == "soundcloud 2\n"
