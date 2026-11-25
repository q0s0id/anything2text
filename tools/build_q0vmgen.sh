#!/usr/bin/env bash
# Build the q0vmgen bridge (QVM/QIR sample writer + checker) against ../q0-ref and copy it to bin/.
# Regenerate samples: Q0VMGEN_MOVIE=tests/samples/q0/<x>.q0s bin/q0vmgen gen tests/samples/qvm
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
cd "$here/bridges/q0vmgen" && cargo build --release
mkdir -p "$here/bin" && cp target/release/q0vmgen "$here/bin/"
