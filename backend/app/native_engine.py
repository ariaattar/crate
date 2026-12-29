"""Rust DSP and pooled async transfer, with an explicit reference engine for benchmarks."""
from __future__ import annotations
import os
from functools import lru_cache
import numpy as np


def enabled() -> bool:
    return os.environ.get("CRATE_ENGINE", "rust").lower() != "python"


@lru_cache(maxsize=1)
def core():
    from . import _native
    return _native


def spectral(y: np.ndarray, sr: int, *, beats=True):
    return core().spectral(np.ascontiguousarray(y, dtype=np.float32), sr, beats)


def audio_info(path):
    import soundfile as sf
    try:
        return sf.info(str(path))
    except (sf.LibsndfileError, sf.SoundFileError):
        from mutagen import File
        from types import SimpleNamespace
        tagged = File(path)
        if tagged is None or tagged.info is None:
            raise ValueError(f"could not read audio metadata: {path}")
        return SimpleNamespace(duration=float(tagged.info.length),
                               samplerate=int(tagged.info.sample_rate))


def load_audio(path, *, sr=22050, offset=0.0, duration=None):
    """Decode once with libsndfile, resample with libsoxr; ffmpeg handles AAC/M4A."""
    import soundfile as sf
    import soxr
    try:
        with sf.SoundFile(str(path)) as source:
            source.seek(min(len(source), round(offset * source.samplerate)))
            frames = -1 if duration is None else round(duration * source.samplerate)
            audio = source.read(frames, dtype="float32", always_2d=True).mean(axis=1)
            original_sr = source.samplerate
        if original_sr != sr:
            audio = soxr.resample(audio, original_sr, sr, quality="HQ")
        return np.asarray(audio, dtype=np.float32), sr
    except (sf.LibsndfileError, sf.SoundFileError):
        import subprocess
        from .soundcloud_downloader import resolve_ffmpeg_location
        command = [resolve_ffmpeg_location(), "-v", "error", "-ss", str(offset), "-i", str(path)]
        if duration is not None:
            command += ["-t", str(duration)]
        command += ["-f", "f32le", "-ac", "1", "-ar", str(sr), "pipe:1"]
        result = subprocess.run(command, capture_output=True, check=True)
        return np.frombuffer(result.stdout, dtype="<f4").copy(), sr
