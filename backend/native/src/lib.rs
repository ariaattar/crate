mod dsp;
mod transfer;

use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use std::collections::HashMap;

type SpectralResult<'py> = (
    Bound<'py, PyArray1<f64>>,
    Bound<'py, PyArray1<f64>>,
    Bound<'py, PyArray1<f64>>,
    Bound<'py, PyArray1<f64>>,
    Bound<'py, PyArray2<f64>>,
    f64,
    f64,
);

#[pyfunction]
#[pyo3(signature = (audio, sr, beats=true))]
fn spectral<'py>(
    py: Python<'py>,
    audio: PyReadonlyArray1<'py, f32>,
    sr: u32,
    beats: bool,
) -> PyResult<SpectralResult<'py>> {
    if sr == 0 || audio.len()? == 0 {
        return Err(PyValueError::new_err(
            "audio and sample rate must be nonempty",
        ));
    }
    let samples = audio.as_slice()?.to_vec();
    if samples.iter().any(|v| !v.is_finite()) {
        return Err(PyValueError::new_err("audio must contain finite samples"));
    }
    let f = py.detach(move || dsp::analyze(&samples, sr, beats));
    let chroma = numpy::ndarray::Array2::from_shape_vec((12, f.rms.len()), f.chroma).unwrap();
    Ok((
        f.rms.into_pyarray(py),
        f.onset.into_pyarray(py),
        f.centroid.into_pyarray(py),
        f.bandwidth.into_pyarray(py),
        chroma.into_pyarray(py),
        f.bpm,
        f.first_beat,
    ))
}

#[pyfunction]
#[pyo3(signature = (jobs, headers, workers=8, retries=3, split=false))]
fn download_many(
    py: Python<'_>,
    jobs: Vec<transfer::Job>,
    headers: HashMap<String, String>,
    workers: usize,
    retries: usize,
    split: bool,
) -> PyResult<u64> {
    if !(1..=32).contains(&workers) || retries > 10 {
        return Err(PyValueError::new_err(
            "workers must be 1..32 and retries 0..10",
        ));
    }
    let mut destinations = std::collections::HashSet::new();
    if jobs.iter().any(|(_, path, range)| {
        path.is_empty() || !destinations.insert(path.clone()) || range.is_some_and(|(a, b)| a > b)
    }) {
        return Err(PyValueError::new_err(
            "download destinations must be unique and ranges valid",
        ));
    }
    py.detach(move || transfer::download(jobs, headers, workers, retries, split))
        .map_err(pyo3::exceptions::PyIOError::new_err)
}

#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(spectral, m)?)?;
    m.add_function(wrap_pyfunction!(download_many, m)?)?;
    Ok(())
}
