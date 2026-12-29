use futures_util::{stream, StreamExt, TryStreamExt};
use reqwest::{
    header::{HeaderMap, HeaderName, HeaderValue, CONTENT_RANGE, RANGE},
    Client,
};
use std::{collections::HashMap, sync::OnceLock, time::Duration};
use tokio::{io::AsyncWriteExt, sync::Semaphore};
pub type Job = (String, String, Option<(u64, u64)>);
static RUNTIME: OnceLock<tokio::runtime::Runtime> = OnceLock::new();
static CLIENT: OnceLock<Client> = OnceLock::new();
static LIMIT: Semaphore = Semaphore::const_new(32);

struct PartialFile(String);
impl Drop for PartialFile {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}

async fn one(
    client: &Client,
    headers: &HeaderMap,
    job: &Job,
    retries: usize,
) -> Result<u64, String> {
    let _permit = LIMIT.acquire().await.map_err(|e| e.to_string())?;
    let (url, path, range) = job;
    let staging = format!("{path}.crate-transfer");
    let _cleanup = PartialFile(staging.clone());
    let mut last = String::new();
    for attempt in 0..=retries {
        let result = async {
            let mut request = client.get(url).headers(headers.clone());
            if let Some((start, end)) = range {
                request = request.header(RANGE, format!("bytes={start}-{end}"));
            }
            let response = request
                .send()
                .await
                .map_err(|e| e.to_string())?
                .error_for_status()
                .map_err(|e| e.to_string())?;
            if let Some((start, end)) = range {
                let expected = format!("bytes {start}-{end}/");
                if response.status() != 206
                    || !response
                        .headers()
                        .get(CONTENT_RANGE)
                        .and_then(|v| v.to_str().ok())
                        .unwrap_or("")
                        .starts_with(&expected)
                {
                    return Err("server did not honor byte range".into());
                }
            }
            let expected = range.map(|(a, b)| b - a + 1).or(response.content_length());
            let mut file = tokio::fs::File::create(&staging)
                .await
                .map_err(|e| e.to_string())?;
            let mut chunks = response.bytes_stream();
            let mut bytes = 0;
            while let Some(chunk) = chunks.next().await {
                let chunk = chunk.map_err(|e| e.to_string())?;
                file.write_all(&chunk).await.map_err(|e| e.to_string())?;
                bytes += chunk.len() as u64;
            }
            if expected.is_some_and(|n| n != bytes) {
                return Err("incomplete response body".into());
            }
            file.flush().await.map_err(|e| e.to_string())?;
            drop(file);
            tokio::fs::rename(&staging, path)
                .await
                .map_err(|e| e.to_string())?;
            Ok(bytes)
        }
        .await;
        match result {
            Ok(n) => return Ok(n),
            Err(e) => last = e,
        }
        if attempt < retries {
            tokio::time::sleep(Duration::from_millis(
                (100 * 2u64.pow(attempt.min(5) as u32)).min(3200),
            ))
            .await;
        }
    }
    let _ = tokio::fs::remove_file(staging).await;
    Err(last)
}

pub fn download(
    jobs: Vec<Job>,
    headers: HashMap<String, String>,
    workers: usize,
    retries: usize,
    split: bool,
) -> Result<u64, String> {
    let runtime = RUNTIME.get_or_init(|| {
        tokio::runtime::Builder::new_multi_thread()
            .worker_threads(4)
            .enable_all()
            .build()
            .expect("Tokio runtime")
    });
    runtime.block_on(async {
        let client = CLIENT.get_or_init(|| {
            Client::builder()
                .connect_timeout(Duration::from_secs(15))
                .timeout(Duration::from_secs(120))
                .pool_max_idle_per_host(32)
                .build()
                .expect("HTTP client")
        });
        let mut header_map = HeaderMap::new();
        for (k, v) in headers {
            header_map.insert(
                HeaderName::from_bytes(k.as_bytes()).map_err(|e| e.to_string())?,
                HeaderValue::from_str(&v).map_err(|e| e.to_string())?,
            );
        }
        // No automatic decompression: byte ranges and lengths refer to the wire representation.
        let mut expanded = jobs.clone();
        let mut parts: Vec<String> = Vec::new();
        if split && jobs.len() == 1 && jobs[0].2.is_none() && workers > 1 {
            if let Ok(head) = client
                .head(&jobs[0].0)
                .headers(header_map.clone())
                .send()
                .await
            {
                let len = head.content_length().unwrap_or(0);
                if head.status().is_success()
                    && len >= 2 * 1024 * 1024
                    && head
                        .headers()
                        .get("accept-ranges")
                        .is_some_and(|v| v == "bytes")
                {
                    if let Some(validator) = head
                        .headers()
                        .get("etag")
                        .or_else(|| head.headers().get("last-modified"))
                    {
                        header_map.insert("if-range", validator.clone());
                    }
                    let count = workers.min((len / (512 * 1024)) as usize);
                    let size = len.div_ceil(count as u64);
                    expanded = (0..count)
                        .map(|i| {
                            let name = format!("{}.crate-range-{i}", jobs[0].1);
                            parts.push(name.clone());
                            (
                                jobs[0].0.clone(),
                                name,
                                Some((i as u64 * size, ((i as u64 + 1) * size).min(len) - 1)),
                            )
                        })
                        .collect();
                }
            }
        }
        let result: Result<Vec<u64>, String> = stream::iter(
            expanded
                .iter()
                .map(|j| one(client, &header_map, j, retries)),
        )
        .buffer_unordered(workers)
        .try_collect()
        .await;
        if !parts.is_empty() {
            if result.is_ok() {
                let joined = format!("{}.crate-join", jobs[0].1);
                let _cleanup = PartialFile(joined.clone());
                let assembly = async {
                    let mut dest = tokio::fs::File::create(&joined).await?;
                    for part in &parts {
                        let mut file = tokio::fs::File::open(part).await?;
                        tokio::io::copy(&mut file, &mut dest).await?;
                    }
                    dest.flush().await?;
                    drop(dest);
                    tokio::fs::rename(&joined, &jobs[0].1).await
                }
                .await;
                for part in &parts {
                    let _ = tokio::fs::remove_file(part).await;
                }
                assembly.map_err(|e: std::io::Error| e.to_string())?;
            } else {
                for part in &parts {
                    let _ = tokio::fs::remove_file(part).await;
                    let _ = tokio::fs::remove_file(format!("{part}.crate-transfer")).await;
                }
                // Some servers advertise ranges but ignore them; restart as one validated stream.
                return one(client, &header_map, &jobs[0], retries).await;
            }
        }
        result.map(|n| n.iter().sum())
    })
}
