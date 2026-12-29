#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
uv sync --locked
cargo fmt --manifest-path native/Cargo.toml -- --check
cargo clippy --locked --manifest-path native/Cargo.toml --lib -- -D warnings
uv run --locked pytest -q
swift test --package-path swift
