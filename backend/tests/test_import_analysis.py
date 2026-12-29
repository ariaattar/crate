from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest
import soundfile as sf

from app import audio_features as af


def _accented_ticks(path, bpm, accent=0):
    """Unpitched timing pulses and a sustained C triad for key detection."""
    sr = 22050
    t = np.arange(sr * 25) / sr
    beat = 60 / bpm
    phase = (t - 0.153) % beat
    strong = ((t - 0.153 - accent * beat) % (4 * beat)) < beat
    audio = np.sin(2 * np.pi * 65 * phase) * np.exp(-phase * 52) * (0.23 + 0.69 * strong)
    audio[t < 0.153] = 0
    audio += (0.08 * np.sin(2 * np.pi * 261.63 * t) + 0.05 * np.sin(2 * np.pi * 329.63 * t)
              + 0.05 * np.sin(2 * np.pi * 392 * t))
    sf.write(path, audio, sr)


@pytest.mark.parametrize("engine", ["python", "rust"])
def test_default_includes_key_and_grid_without_scoring_loops(engine, monkeypatch, tmp_path):
    monkeypatch.setenv("CRATE_ENGINE", engine)
    path = tmp_path / "Test [194123].wav"
    _accented_ticks(path, 127, accent=1)

    def no_cues(*a, **kw):
        pytest.fail("Cues, loops and extra decodes require an explicit opt-in")

    for fn in ("_cue_hints", "_loop_profile_from_audio", "_load_loop_profile"):
        monkeypatch.setattr(af, fn, no_cues)

    track, = af.analyze_paths([path])
    assert track.cue_hints == []
    assert track.camelot_key == "8B"
    assert track.bpm == pytest.approx(127, abs=0.02)
    grid = track.beat_times_sec
    assert len(grid) > 50
    expected = 0.153 + (1 + np.arange(len(grid))) * 60 / 127
    np.testing.assert_allclose(grid, expected, atol=0.01)
    assert grid[-1] < track.duration_sec
    assert replace(track, bpm=0).beat_times_sec == []


def test_cues_are_opt_in_even_when_cached(monkeypatch, tmp_path):
    path = tmp_path / "Test [193141].wav"
    _accented_ticks(path, 120)
    original = af.analyze_file(path)
    assert original.cue_hints == []

    def unexpected(*a, **kw):
        pytest.fail("Duplicated analysis on cache hit")

    monkeypatch.setattr(af, "_analyze_uncached", unexpected)
    opted_in = af.analyze_file(path, generate_cues=True)
    assert [(cue.name, cue.hotcue_slot) for cue in opted_in.cue_hints[:3]] == [
        ("Intro", 0), ("Phrase 16", 1), ("Phrase 32", 2),
    ]
    assert replace(opted_in, cue_hints=[]) == original
    monkeypatch.setattr(af, "_load_loop_profile", unexpected)
    assert af.analyze_file(path) == original
    assert af.analyze_file(path, generate_cues=True) == opted_in


def test_replacement_with_same_soundcloud_id_gets_new_grid(tmp_path):
    path = tmp_path / "Test [193141].wav"
    _accented_ticks(path, 120)
    assert af.analyze_file(path).bpm == pytest.approx(120, abs=0.02)
    _accented_ticks(path, 127)
    assert af.analyze_file(path).bpm == pytest.approx(127, abs=0.02)


@pytest.mark.parametrize("engine", ["python", "rust"])
def test_opt_in_analyzes_each_audio_window_once(engine, monkeypatch, tmp_path):
    monkeypatch.setenv("CRATE_ENGINE", engine)
    monkeypatch.setattr(af, "_GRID_WINDOW_SEC", 12.0)
    path = tmp_path / "Fixture [987654].wav"
    _accented_ticks(path, 120)
    calls = []
    real_spectrum = af._spectrum

    def observe(samples, sr, *, beats, loops):
        calls.append((len(samples) / sr, beats, loops))
        return real_spectrum(samples, sr, beats=beats, loops=loops)

    monkeypatch.setattr(af, "_spectrum", observe)
    track = af.analyze_file(path, generate_cues=True)
    assert calls == [(12, True, True), (13, False, True)]
    assert track.cue_hints[0].seconds == track.first_downbeat_sec
    assert af.analyze_file(path).cue_hints == []
