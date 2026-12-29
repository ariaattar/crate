//! Shared centered Hann STFT, Slaney mel flux, chroma and beat estimation.
//! Filter conventions follow librosa (ISC license; see THIRD_PARTY.md).
use rayon::prelude::*;
use rustfft::{num_complex::Complex, FftPlanner};
const N: usize = 2048;
const HOP: usize = 512;
const BINS: usize = N / 2 + 1;

pub struct Features {
    pub rms: Vec<f64>,
    pub onset: Vec<f64>,
    pub centroid: Vec<f64>,
    pub bandwidth: Vec<f64>,
    pub chroma: Vec<f64>,
    pub bpm: f64,
    pub first_beat: f64,
}
fn hz_mel(hz: f64) -> f64 {
    if hz < 1000.0 {
        hz / (200.0 / 3.0)
    } else {
        15.0 + (hz / 1000.0).ln() / (6.4_f64.ln() / 27.0)
    }
}
fn mel_hz(mel: f64) -> f64 {
    if mel < 15.0 {
        mel * (200.0 / 3.0)
    } else {
        1000.0 * ((mel - 15.0) * (6.4_f64.ln() / 27.0)).exp()
    }
}
fn mel_filters(sr: u32) -> Vec<Vec<(usize, f64)>> {
    let max = hz_mel(sr as f64 / 2.0);
    let edges: Vec<f64> = (0..130).map(|i| mel_hz(max * i as f64 / 129.0)).collect();
    (0..128)
        .map(|m| {
            (0..BINS)
                .filter_map(|k| {
                    let hz = k as f64 * sr as f64 / N as f64;
                    let weight = ((hz - edges[m]) / (edges[m + 1] - edges[m]))
                        .min((edges[m + 2] - hz) / (edges[m + 2] - edges[m + 1]))
                        .max(0.0)
                        * 2.0
                        / (edges[m + 2] - edges[m]);
                    (weight > 0.0).then_some((k, weight))
                })
                .collect()
        })
        .collect()
}
fn chroma_filters(sr: u32, tuning: f64) -> Vec<[f64; 12]> {
    let freq = |k: usize| {
        12.0 * ((k as f64 * sr as f64 / N as f64) / (27.5 * 2.0_f64.powf(tuning / 12.0))).log2()
    };
    (0..BINS)
        .map(|k| {
            let pos = if k == 0 { freq(1) - 18.0 } else { freq(k) };
            let width = (freq(k + 1) - pos).max(1.0);
            let mut weights = [0.0; 12];
            for (note, w) in weights.iter_mut().enumerate() {
                let d = (pos - note as f64 + 126.0).rem_euclid(12.0) - 6.0;
                *w = (-0.5 * (2.0 * d / width).powi(2)).exp();
            }
            let norm = weights.iter().map(|w| w * w).sum::<f64>().sqrt().max(1e-20);
            let oct = (-0.5 * ((pos / 12.0 - 5.0) / 2.0).powi(2)).exp();
            std::array::from_fn(|note| weights[(note + 3) % 12] / norm * oct)
        })
        .collect()
}
fn tuning(spectra: &[Vec<f64>], sr: u32) -> f64 {
    let mut pitches = Vec::new();
    for power in spectra {
        let threshold = power.iter().copied().fold(0.0, f64::max) * 0.1;
        for k in 1..BINS - 1 {
            let hz = k as f64 * sr as f64 / N as f64;
            let a = power[k - 1];
            let b = power[k];
            let c = power[k + 1];
            if !(150.0..4000.0).contains(&hz) || b < threshold || b <= a || b < c {
                continue;
            }
            let shift = 0.5 * (a - c) / (a - 2.0 * b + c);
            if shift.abs() > 1.0 {
                continue;
            }
            let frequency = (k as f64 + shift) * sr as f64 / N as f64;
            let residual = (12.0 * (frequency / 440.0).log2() + 0.5).rem_euclid(1.0) - 0.5;
            pitches.push((b + 0.25 * (c - a) * shift, residual));
        }
    }
    if pitches.is_empty() {
        return 0.0;
    }
    let mut magnitudes: Vec<f64> = pitches.iter().map(|p| p.0).collect();
    magnitudes.sort_by(f64::total_cmp);
    let median = (magnitudes[magnitudes.len() / 2] + magnitudes[(magnitudes.len() - 1) / 2]) / 2.0;
    let mut hist = [0usize; 100];
    for (m, r) in pitches {
        if m >= median {
            hist[((r + 0.5) * 100.0).floor().clamp(0.0, 99.0) as usize] += 1;
        }
    }
    let best = (0..100)
        .max_by_key(|&i| (hist[i], std::cmp::Reverse(i)))
        .unwrap();
    best as f64 / 100.0 - 0.5
}

pub fn analyze(y: &[f32], sr: u32, estimate_beats: bool) -> Features {
    let frames = y.len() / HOP + 1;
    let fft = FftPlanner::<f64>::new().plan_fft_forward(N);
    let window: Vec<f64> = (0..N)
        .map(|i| 0.5 - 0.5 * (2.0 * std::f64::consts::PI * i as f64 / N as f64).cos())
        .collect();
    let rows: Vec<(Vec<f64>, f64, f64, f64)> = (0..frames)
        .into_par_iter()
        .map_init(
            || {
                (
                    vec![Complex::default(); N],
                    vec![Complex::default(); fft.get_inplace_scratch_len()],
                )
            },
            |(buf, scratch), frame| {
                let mut square = 0.0;
                for i in 0..N {
                    let index = (frame * HOP + i) as isize - (N / 2) as isize;
                    let sample = if index >= 0 {
                        (y.get(index as usize).copied().unwrap_or(0.0)) as f64
                    } else {
                        0.0
                    };
                    square += sample * sample;
                    buf[i] = Complex::new(sample * window[i], 0.0);
                }
                fft.process_with_scratch(buf, scratch);
                let power: Vec<f64> = buf[..BINS].iter().map(|z| z.norm_sqr()).collect();
                let mass = power.iter().map(|p| p.sqrt()).sum::<f64>();
                let centroid = if mass > 1e-20 {
                    power
                        .iter()
                        .enumerate()
                        .map(|(k, p)| k as f64 * p.sqrt())
                        .sum::<f64>()
                        / mass
                        * sr as f64
                        / N as f64
                } else {
                    0.0
                };
                let bandwidth = if mass > 1e-20 {
                    (power
                        .iter()
                        .enumerate()
                        .map(|(k, p)| {
                            (k as f64 * sr as f64 / N as f64 - centroid).powi(2) * p.sqrt()
                        })
                        .sum::<f64>()
                        / mass)
                        .sqrt()
                } else {
                    0.0
                };
                (power, (square / N as f64).sqrt(), centroid, bandwidth)
            },
        )
        .collect();
    let mut spectra = Vec::with_capacity(frames);
    let mut rms = Vec::new();
    let mut centroid = Vec::new();
    let mut bandwidth = Vec::new();
    for (p, r, c, b) in rows {
        spectra.push(p);
        rms.push(r);
        centroid.push(c / (sr as f64 / 2.0));
        bandwidth.push(b / (sr as f64 / 2.0));
    }
    let mel = mel_filters(sr);
    let weights = chroma_filters(sr, tuning(&spectra, sr));
    let mel_frames: Vec<[f64; 128]> = spectra
        .par_iter()
        .map(|p| {
            std::array::from_fn(|m| {
                10.0 * mel[m]
                    .iter()
                    .map(|&(k, w)| p[k] * w)
                    .sum::<f64>()
                    .max(1e-10)
                    .log10()
            })
        })
        .collect();
    let max_db = mel_frames
        .iter()
        .flat_map(|r| r.iter())
        .copied()
        .fold(f64::NEG_INFINITY, f64::max);
    let mut onset = vec![0.0; frames];
    for t in 1..frames.saturating_sub(2) {
        onset[t + 2] = (0..128)
            .map(|m| {
                (mel_frames[t][m].max(max_db - 80.0) - mel_frames[t - 1][m].max(max_db - 80.0))
                    .max(0.0)
            })
            .sum::<f64>()
            / 128.0;
    }
    let chroma_frames: Vec<[f64; 12]> = spectra
        .par_iter()
        .map(|p| {
            let mut c = [0.0; 12];
            for (k, p) in p.iter().enumerate() {
                for n in 0..12 {
                    c[n] += p * weights[k][n];
                }
            }
            let max = c.iter().copied().fold(0.0, f64::max);
            if max > f64::MIN_POSITIVE {
                for v in &mut c {
                    *v /= max;
                }
            }
            c
        })
        .collect();
    let chroma = (0..12)
        .flat_map(|n| chroma_frames.iter().map(move |c| c[n]))
        .collect();
    let (bpm, first_beat) = if estimate_beats {
        beat(&onset, sr)
    } else {
        (0.0, 0.0)
    };
    Features {
        rms,
        onset,
        centroid,
        bandwidth,
        chroma,
        bpm,
        first_beat,
    }
}

fn beat(onset: &[f64], sr: u32) -> (f64, f64) {
    if onset.iter().all(|&v| v <= 1e-12) {
        return (0.0, 0.0);
    }
    let fps = sr as f64 / HOP as f64;
    // Windowed, normalized autocorrelation and the original log-normal tempo prior.
    let win = (fps * 8.0) as usize;
    let fft_len = (2 * win - 1).next_power_of_two();
    let mut planner = FftPlanner::<f64>::new();
    let forward = planner.plan_fft_forward(fft_len);
    let inverse = planner.plan_fft_inverse(fft_len);
    let ac_window: Vec<f64> = (0..win)
        .map(|i| 0.5 - 0.5 * (2.0 * std::f64::consts::PI * i as f64 / win as f64).cos())
        .collect();
    let ac = (0..onset.len())
        .into_par_iter()
        .map(|frame| {
            let mut buf = vec![Complex::default(); fft_len];
            for j in 0..win {
                let k = frame as isize + j as isize - (win / 2) as isize;
                let value = if k < 0 {
                    onset[0] * (k + (win / 2) as isize) as f64 / (win / 2) as f64
                } else if k >= onset.len() as isize {
                    onset[onset.len() - 1]
                        * (onset.len() as isize + (win / 2) as isize - 1 - k) as f64
                        / (win / 2) as f64
                } else {
                    onset[k as usize]
                };
                buf[j].re = value * ac_window[j];
            }
            forward.process(&mut buf);
            for v in &mut buf {
                *v = Complex::new(v.norm_sqr(), 0.0);
            }
            inverse.process(&mut buf);
            let norm = buf[0].re.max(f64::MIN_POSITIVE);
            buf[..win].iter().map(|v| v.re / norm).collect::<Vec<_>>()
        })
        .reduce(
            || vec![0.0; win],
            |mut a, b| {
                for (a, b) in a.iter_mut().zip(b) {
                    *a += b;
                }
                a
            },
        );
    let mut best = (f64::NEG_INFINITY, 1usize);
    for (lag, value) in ac.iter().enumerate().skip(1) {
        let bpm = 60.0 * fps / lag as f64;
        if bpm >= 320.0 {
            continue;
        }
        let score = (1.0 + 1e6 * value / onset.len() as f64).ln()
            - 0.5 * (bpm.log2() - 120.0_f64.log2()).powi(2);
        if score > best.0 {
            best = (score, lag);
        }
    }
    let lag = best.1;
    // Dynamic programming tracks beat positions instead of selecting an onset peak as a downbeat.
    let mean = onset.iter().sum::<f64>() / onset.len() as f64;
    let std = (onset.iter().map(|v| (v - mean).powi(2)).sum::<f64>()
        / (onset.len() - 1).max(1) as f64)
        .sqrt()
        .max(1e-12);
    let local: Vec<f64> = (0..onset.len())
        .map(|i| {
            let start = (i + lag + 1).saturating_sub(onset.len());
            let end = (i + lag).min(2 * lag + 1);
            (start..end)
                .map(|k| {
                    let d = k as f64 - lag as f64;
                    onset[i + lag - k] / std * (-0.5 * (d * 32.0 / lag as f64).powi(2)).exp()
                })
                .sum()
        })
        .collect();
    let mut scores = vec![0.0; onset.len()];
    let mut links = vec![None; onset.len()];
    let threshold = local.iter().copied().fold(0.0, f64::max) * 0.01;
    let mut started = false;
    for i in 0..onset.len() {
        let mut candidate = (f64::NEG_INFINITY, None);
        for delta in ((lag as f64 / 2.0).round_ties_even() as usize).max(1)..=lag * 2 {
            if delta > i {
                continue;
            }
            let value = scores[i - delta] - 100.0 * ((delta as f64 / lag as f64).ln()).powi(2);
            if value > candidate.0 {
                candidate = (value, Some(i - delta));
            }
        }
        scores[i] = local[i]
            + if candidate.1.is_some() {
                candidate.0
            } else {
                0.0
            };
        if started || local[i] >= threshold {
            links[i] = candidate.1;
            started = true;
        }
    }
    let peaks: Vec<usize> = (1..scores.len())
        .filter(|&i| {
            scores[i] > scores[i - 1] && (i + 1 == scores.len() || scores[i] >= scores[i + 1])
        })
        .collect();
    let mut peak_scores: Vec<f64> = peaks.iter().map(|&i| scores[i]).collect();
    peak_scores.sort_by(f64::total_cmp);
    let median = if peak_scores.is_empty() {
        0.0
    } else {
        (peak_scores[peak_scores.len() / 2] + peak_scores[(peak_scores.len() - 1) / 2]) / 2.0
    };
    let mut i = peaks
        .iter()
        .rev()
        .copied()
        .find(|&i| scores[i] >= median * 0.5)
        .unwrap_or(0);
    let mut positions = vec![i];
    while let Some(prev) = links[i] {
        i = prev;
        positions.push(i);
    }
    i = positions
        .into_iter()
        .rev()
        .find(|&i| local[i] > 0.0)
        .unwrap_or(0);
    (60.0 * fps / lag as f64, i as f64 / fps)
}
