from __future__ import annotations
import hashlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import numpy as np
import pytest
import soundfile as sf
from app import _native
from app import audio_features as af


@pytest.fixture
def audio():
    sr = 22050
    t = np.arange(sr * 12) / sr
    y = (0.3*np.sin(2*np.pi*60*t)*np.exp(-(t % 0.5)*35)
         + 0.08*np.sin(2*np.pi*261.63*t) + 0.05*np.sin(2*np.pi*329.63*t)
         + 0.05*np.sin(2*np.pi*392*t)).astype(np.float32)
    return y, sr


def test_spectral_features_match_reference(audio):
    import librosa
    y, sr = audio
    rms, onset, centroid, bandwidth, chroma, bpm, first = _native.spectral(y, sr)
    np.testing.assert_allclose(rms, librosa.feature.rms(y=y)[0], atol=1e-6)
    np.testing.assert_allclose(centroid, librosa.feature.spectral_centroid(y=y, sr=sr)[0]/(sr/2), atol=1e-5)
    np.testing.assert_allclose(bandwidth, librosa.feature.spectral_bandwidth(y=y, sr=sr)[0]/(sr/2), atol=1e-5)
    np.testing.assert_allclose(onset, librosa.onset.onset_strength(y=y, sr=sr), atol=1e-4, rtol=1e-4)
    np.testing.assert_allclose(chroma, librosa.feature.chroma_stft(y=y, sr=sr), atol=0.003)
    tempo, beats = librosa.beat.beat_track(y=y, sr=sr, trim=False)
    assert bpm == pytest.approx(float(np.asarray(tempo).item()), abs=0.001)
    assert first == pytest.approx(float(librosa.frames_to_time(beats[0], sr=sr)), abs=512/sr)


@pytest.mark.parametrize('duration', [1, 128, 512, 2048])
def test_silence_and_short_audio_have_finite_features(duration):
    result = _native.spectral(np.zeros(duration, dtype=np.float32), 22050)
    assert all(np.isfinite(item).all() for item in result[:5])
    assert result[-2:] == (0.0, 0.0)


def test_invalid_audio_is_rejected():
    with pytest.raises(ValueError):
        _native.spectral(np.array([], dtype=np.float32), 22050)
    with pytest.raises(ValueError):
        _native.spectral(np.array([float('nan')], dtype=np.float32), 22050)


def test_analysis_matches_reference_and_uses_no_librosa(audio, tmp_path, monkeypatch):
    y, sr = audio
    path = tmp_path/'Artist - Fixture [123].wav'
    sf.write(path, y, sr)
    monkeypatch.setenv('CRATE_ENGINE', 'python')
    reference = af._analyze_uncached(path)
    monkeypatch.setenv('CRATE_ENGINE', 'rust')
    import librosa
    monkeypatch.setattr(librosa, 'load', lambda *a, **kw: pytest.fail('Rust path called librosa'))
    result = af._analyze_uncached(path)
    assert result.bpm == reference.bpm
    assert result.musical_key == reference.musical_key
    assert result.loudness_dbfs == pytest.approx(reference.loudness_dbfs, abs=0.001)
    assert [(c.name,c.hotcue_slot,c.kind) for c in result.cue_hints] == [(c.name,c.hotcue_slot,c.kind) for c in reference.cue_hints]


def test_parallel_analysis_preserves_input_order_and_cache(audio, tmp_path):
    y, sr = audio
    paths = [tmp_path/f'{i}.wav' for i in range(3)]
    for path in paths:
        sf.write(path, y[:sr], sr)
    results = af.analyze_paths(paths, output_dir=tmp_path, workers=2)
    cached = af.analyze_paths(paths, output_dir=tmp_path, workers=2)
    assert [f.path for f in results] == [str(p) for p in paths]
    assert results == cached


@pytest.fixture
def server():
    payload = bytes(range(256)) * 12288  # 3 MiB, exercises range splitting
    attempts = {}
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *args):
            pass
        def do_HEAD(self):
            self.send_response(200)
            self.send_header('Content-Length', str(len(payload)))
            self.send_header('Accept-Ranges', 'bytes')
            self.end_headers()
        def do_GET(self):
            attempts[self.path] = attempts.get(self.path, 0) + 1
            if self.path == '/retry' and attempts[self.path] == 1:
                self.send_response(503);self.send_header('Content-Length','0');self.end_headers();return
            if self.path == '/missing':
                self.send_response(404);self.send_header('Content-Length','0');self.end_headers();return
            if self.headers.get('Range') and self.path != '/ignore-range':
                start,end = map(int,self.headers['Range'].removeprefix('bytes=').split('-'))
                data=payload[start:end+1]
                self.send_response(206);self.send_header('Content-Range',f'bytes {start}-{end}/{len(payload)}')
            else:
                data=payload;self.send_response(200)
            self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    httpd = ThreadingHTTPServer(('127.0.0.1',0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True);thread.start()
    yield f'http://127.0.0.1:{httpd.server_port}', payload, attempts
    httpd.shutdown();httpd.server_close();thread.join()


@pytest.mark.parametrize('route', ['/file','/ignore-range','/retry'])
def test_native_download_integrity_ranges_and_retries(server, tmp_path, route):
    url,payload,attempts=server
    path=tmp_path/'result'
    total=_native.download_many([(url+route,str(path),None)],{},4,1,True)
    assert total == len(payload)
    assert hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(payload).digest()
    assert list(tmp_path.iterdir()) == [path]


def test_missing_fragment_fails_without_publishing_a_file(server, tmp_path):
    url,_,_=server
    path=tmp_path/'missing'
    with pytest.raises(OSError):
        _native.download_many([(url+'/missing',str(path),None)],{},2,0)
    assert not path.exists()
    assert not list(tmp_path.iterdir())


def test_existing_downloads_skip_extraction(monkeypatch, tmp_path):
    from app import soundcloud_downloader as sc
    monkeypatch.setenv('CRATE_ENGINE','rust')
    path=tmp_path/'Already downloaded [123].mp3';path.write_bytes(b'complete')
    monkeypatch.setattr(sc,'_youtube_dl_cls',lambda:pytest.fail('existing track performed network extraction'))
    results=sc.download_entries([sc.DownloadEntry('https://soundcloud.com/u/t',id='123')],output_dir=tmp_path)
    assert results[0].ok and results[0].output_paths == (path,)


@pytest.mark.parametrize("tempo", [90.0, 128.0, 140.0])
def test_beats_match_reference_across_tempos(tempo):
    import librosa
    sr = 22050
    t = np.arange(sr * 20) / sr
    phase = t % (60 / tempo)
    y = (0.4 * np.sin(2*np.pi*65*t) * np.exp(-phase*40)).astype(np.float32)
    *_, bpm, first = _native.spectral(y, sr)
    reference, beats = librosa.beat.beat_track(y=y, sr=sr, trim=False)
    assert bpm == pytest.approx(float(np.asarray(reference).item()), abs=0.001)
    assert first == pytest.approx(float(librosa.frames_to_time(beats[0], sr=sr)), abs=512/sr)


def test_invalid_ranges_and_duplicate_destinations_are_rejected(tmp_path):
    path = str(tmp_path/'out')
    with pytest.raises(ValueError):
        _native.download_many([('http://localhost/',path,(10,1))],{})
    with pytest.raises(ValueError):
        _native.download_many([('http://localhost/',path,None)]*2,{})


def test_aac_decode_fallback_keeps_duration_and_sample_rate(audio, tmp_path):
    import subprocess
    from app.soundcloud_downloader import resolve_ffmpeg_location
    y, sr = audio
    source = tmp_path/'source.wav'
    destination = tmp_path/'fixture.m4a'
    sf.write(source, y, sr)
    subprocess.run([resolve_ffmpeg_location(), '-v', 'error', '-i', str(source),
                    '-c:a', 'aac', str(destination)], capture_output=True, check=True)
    result = af._analyze_uncached(destination)
    assert result.duration_sec == pytest.approx(len(y)/sr, abs=0.2)
    assert result.sample_rate == sr
    assert np.isfinite(result.bpm) and np.isfinite(result.loudness_dbfs)


def test_shared_soundcloud_cache_keeps_the_requested_import_path(audio, tmp_path):
    y,sr=audio
    one=tmp_path/'one'/'Track [12345].wav'
    two=tmp_path/'two'/'Track [12345].wav'
    for path in [one,two]:
        path.parent.mkdir()
        sf.write(path,y[:sr],sr)
    first=af.analyze_file(one,output_dir=tmp_path/'shared')
    cached=af.analyze_file(two,output_dir=tmp_path/'shared')
    assert first.path==str(one.resolve())
    assert cached.path==str(two.resolve())
    assert cached.bpm==first.bpm
