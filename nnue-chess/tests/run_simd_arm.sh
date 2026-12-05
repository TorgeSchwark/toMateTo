#!/usr/bin/env bash
# Prueft die NEON-Kerne aus include/nnue/simd.hpp gegen den Skalar-Code.
#
#   bash tests/run_simd_arm.sh
#
# Auf dem PC mit den ARM-Werkzeugen (Paketquellen: g++-aarch64-linux-gnu,
# qemu-user) wird fuer den Pi 4 (ohne SDOT) und den Pi 5 (mit SDOT) gebaut und
# unter qemu ausgefuehrt. Auf einem 64-bit-ARM-Rechner (Pi) laeuft der Test
# direkt, mit -march=native. qemu prueft nur die Ergebnisse, nicht das Tempo.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT

build() {  # Name Compiler "Flags"
    local name=$1 cxx=$2 flags=$3
    $cxx -std=gnu++20 -O3 $flags -c "$HERE/simd_scalar.cpp" -o "$OUT/$name.scalar.o"
    $cxx -std=gnu++20 -O3 $flags -static "$HERE/test_simd.cpp" "$HERE/simd_fast.cpp" "$OUT/$name.scalar.o" \
        -o "$OUT/$name"
}

if [[ "$(uname -m)" == "aarch64" ]]; then
    build native "${CXX:-g++}" "-march=native"
    echo -n "ARM (dieser Rechner): "
    "$OUT/native"
    exit 0
fi

command -v aarch64-linux-gnu-g++ >/dev/null && command -v qemu-aarch64 >/dev/null || {
    echo "Es fehlen die ARM-Werkzeuge: sudo apt-get install g++-aarch64-linux-gnu qemu-user" >&2
    exit 1
}
for cpu in cortex-a72 cortex-a76; do   # Pi 4 und Pi 5
    build "$cpu" aarch64-linux-gnu-g++ "-mcpu=$cpu"
    echo -n "ARM $cpu unter qemu: "
    qemu-aarch64 -cpu "$cpu" "$OUT/$cpu"
done
