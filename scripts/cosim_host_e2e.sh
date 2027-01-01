#!/usr/bin/env bash
# SPDX-License-Identifier: MIT OR Apache-2.0
# cosim_host_e2e.sh — real host software against the real SoC top, no board (#54)
#
# Usage:
#   bash scripts/cosim_host_e2e.sh                         # exact-value checker only
#   SILICON_BRIDGE_DIR=../silicon-bridge bash scripts/cosim_host_e2e.sh
#                                                          # also the real crate's smoke
#   COSIM_JSON=evidence.json bash scripts/cosim_host_e2e.sh  # keep the session record
#
# Linux only (PTY). Run from anywhere; the $readmemh paths need the repo root and
# this script cd's there. Relative SILICON_BRIDGE_DIR, COSIM_JSON and
# COSIM_OBJ_DIR are resolved from the HDL repo root. See Runbook A.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# SW15 high plus a pattern no idle line produces; SW14 must stay low (STDP).
SW="${COSIM_SW:-0xAA5A}"
OBJ_DIR="${COSIM_OBJ_DIR:-obj_dir/cosim}"
JSON="${COSIM_JSON:-}"

mkdir -p "$OBJ_DIR"
verilator --cc --exe --build -j 0 -O3 \
  -Wno-WIDTHEXPAND -Wno-DECLFILENAME -Wno-TIMESCALEMOD \
  -CFLAGS -O2 \
  --Mdir "$OBJ_DIR" \
  --top-module spikenaut_soc_basys3_top \
  -o cosim_uart_pty \
  -Ispikenaut-core-sv/rtl -Ispikenaut-bridge-sv/rtl \
  spikenaut-bridge-sv/rtl/UartRx.sv \
  spikenaut-bridge-sv/rtl/UartTx.sv \
  spikenaut-bridge-sv/rtl/SiliconBridge.sv \
  spikenaut-core-sv/rtl/LifNeuron.sv \
  spikenaut-core-sv/rtl/LifNeuronArray.sv \
  spikenaut-core-sv/rtl/WeightRam.sv \
  spikenaut-core-sv/rtl/NeuronParamRam.sv \
  spikenaut-core-sv/rtl/StdpController.sv \
  spikenaut-core-sv/rtl/StdpWriteback.sv \
  spikenaut-core-sv/rtl/OutputLayer.sv \
  synapse-link-hdl/src/AerRouteTable.sv \
  spikenaut-soc-sv/rtl/SocProtocolFsm.sv \
  spikenaut-soc-sv/rtl/SocStatusLeds.sv \
  spikenaut-soc-sv/rtl/Basys3_Top.sv \
  "$ROOT/spikenaut-soc-sv/tb/cosim_uart_pty.cpp" \
  > "$OBJ_DIR/build.log" 2>&1 || { cat "$OBJ_DIR/build.log" >&2; exit 2; }

WORK="$(mktemp -d "${TMPDIR:-/tmp}/cosim-host-e2e.XXXXXX")"
SIM_PID=""
BRIDGE_PID=""
cleanup() {
  if [[ -n "$BRIDGE_PID" ]]; then
    # The optional bridge and Cargo children share a dedicated process group.
    kill -TERM -- "-$BRIDGE_PID" 2>/dev/null || kill -TERM "$BRIDGE_PID" 2>/dev/null || true
    wait "$BRIDGE_PID" 2>/dev/null || true
  fi
  if [[ -n "$SIM_PID" ]] && kill -0 "$SIM_PID" 2>/dev/null; then
    kill "$SIM_PID" 2>/dev/null || true
    wait "$SIM_PID" 2>/dev/null || true
  fi
  rm -rf "$WORK"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

"$OBJ_DIR/cosim_uart_pty" --sw "$SW" --port-file "$WORK/port" --tick-file "$WORK/ticks" &
SIM_PID=$!

for _ in $(seq 100); do
  [[ -s "$WORK/port" ]] && break
  kill -0 "$SIM_PID" 2>/dev/null || { echo "cosim exited before publishing a port" >&2; exit 2; }
  sleep 0.1
done
[[ -s "$WORK/port" ]] || { echo "cosim did not publish a port" >&2; exit 2; }
PORT="$(cat "$WORK/port")"

status=0

check_args=(--target cosim --port "$PORT" --expect-sw "$SW" --tick-file "$WORK/ticks")
[[ -n "$JSON" ]] && check_args+=(--json "$JSON")
python3 scripts/host_e2e_check.py "${check_args[@]}" || status=1

if [[ -n "${SILICON_BRIDGE_DIR:-}" ]]; then
  echo "==> real silicon-bridge crate: $(git -C "$SILICON_BRIDGE_DIR" rev-parse HEAD)"
  # The crate's I/O timeout is sized for a 100 MHz board. The co-sim is slower
  # than real time. A timeout can indicate slow simulation or a missing reply.
  (cd "$SILICON_BRIDGE_DIR" && exec setsid cargo run --quiet --features uart \
      --example uart_host_smoke -- "$PORT") &
  BRIDGE_PID=$!
  wait "$BRIDGE_PID" || status=1
  BRIDGE_PID=""
fi

kill "$SIM_PID"
# The harness exits non-zero on any UART framing error.
wait "$SIM_PID" || status=1
SIM_PID=""

exit "$status"
