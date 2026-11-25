#!/usr/bin/env bash
# Build the q0dump bridge against a q0idmation checkout and copy it to bin/.
# Usage: tools/build_q0dump.sh [path-to-q0idmation-checkout]   (default ../q0-ref)
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
repo="${1:-$here/../q0-ref}"
if [ ! -d "$repo/q0s-format" ]; then
  echo "q0idmation checkout not found at $repo; cloning release v0.1.0-beta.7" >&2
  git clone --depth 1 --branch v0.1.0-beta.7 https://github.com/q0s0id/q0idmation "$repo"
fi
repo="$(cd "$repo" && pwd)"
cd "$here/bridges/q0dump"
sed -i "s#^q0s-format = { path = \"[^\"]*\"#q0s-format = { path = \"$repo/q0s-format\"#" Cargo.toml
cargo build --release --bins
mkdir -p "$here/bin"
cp target/release/q0dump target/release/q0samplegen target/release/q0vsamplegen target/release/q0vcheck "$here/bin/"
echo "built $here/bin/q0dump"
