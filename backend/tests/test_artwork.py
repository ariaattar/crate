from __future__ import annotations

import base64

import pytest
from mutagen.id3 import APIC, COMM, ID3, TIT2, PictureType

from app import artwork
from app.audio_features import TrackFeatures, _cache_key, write_id3_tags


COVER_URL = "https://i1.sndcdn.com/artworks-123-t500x500.jpg"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def test_portable_cover_and_id3_analysis_preserve_user_metadata(tmp_path, monkeypatch):
    path = tmp_path / "Title [123456].mp3"
    path.write_bytes(b"audio placeholder" * 5000)
    key = _cache_key(path)
    tags = ID3()
    tags.add(COMM(encoding=3, desc="Notes", text="Manual comment", lang="eng"))
    tags.add(TIT2(encoding=3, text="Original title"))
    tags.add(APIC(encoding=3, mime="image/png", type=PictureType.COVER_BACK, desc="Crate", data=PNG))
    tags.save(path)

    monkeypatch.setattr(artwork, "_download", lambda url: PNG)
    features = TrackFeatures(
        path=str(path), title="From filename", artist="Fixture", duration_sec=15, sample_rate=44100,
        bpm=128, musical_key="Am", camelot_key="8A", key_confidence=0.8, loudness_dbfs=-8,
        peak_dbfs=-1, energy=7, first_downbeat_sec=0.15, cue_hints=[],
    )
    write_id3_tags(path, features, artwork_url=COVER_URL)

    tags = ID3(path)
    assert len(tags.getall("APIC")) == 2
    assert tags["APIC:Crate"].data == PNG
    cover, = [p for p in tags.getall("APIC") if p.type == PictureType.COVER_FRONT]
    assert cover.mime == "image/jpeg"
    assert cover.data.startswith(b"\xff\xd8\xff")
    assert str(tags["TIT2"]) == "Original title"
    assert str(tags["COMM:Notes:eng"]) == "Manual comment"
    assert str(tags["TKEY"]) == "8A"
    assert float(str(tags["TBPM"])) == 128
    assert _cache_key(path) == key

    def unexpected(*a, **kw):
        pytest.fail("Unchanged tags, cover and thumbnail should be reused")

    monkeypatch.setattr(artwork, "_download", unexpected)
    monkeypatch.setattr(ID3, "save", unexpected)
    write_id3_tags(path, features, artwork_url=COVER_URL)
    destination = tmp_path / ".track-analysis" / "covers" / "track.jpg"
    assert artwork.extract_cover(path, destination)
    assert destination.read_bytes() == cover.data
    monkeypatch.setattr(artwork, "_embedded_data", unexpected)
    assert artwork.extract_cover(path, destination)


@pytest.mark.parametrize("url", [
    "https://example.org/i1.sndcdn.com", "https://i1.sndcdn.com.invalid/track",
    "file:///tmp/track", "http://i1.sndcdn.com/track",
])
def test_untrusted_image_sources_never_requested(tmp_path, monkeypatch, url):
    path = tmp_path / "Test.mp3"
    path.touch()
    monkeypatch.setattr(artwork, "build_opener", lambda *a: pytest.fail("Unexpected URL"))
    assert not artwork.embed_cover(path, url)


def test_unavailable_or_invalid_artwork_keeps_mp3_untouched(tmp_path, monkeypatch):
    path = tmp_path / "Test.mp3"
    path.write_bytes(b"fixture")
    monkeypatch.setattr(artwork, "_download", lambda url: b"<!DOCTYPE html>")
    assert not artwork.embed_cover(path, COVER_URL)
    monkeypatch.setattr(artwork, "_download", lambda url: b"x" * (artwork._MAX_BYTES + 1))
    assert not artwork.embed_cover(path, COVER_URL)

    def timeout(_):
        raise TimeoutError

    monkeypatch.setattr(artwork, "_download", timeout)
    assert not artwork.embed_cover(path, COVER_URL)
    assert not artwork.extract_cover(path, tmp_path / "empty.jpg")
    assert path.read_bytes() == b"fixture"
