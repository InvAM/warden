#!/usr/bin/env bash
# Rebuilds the native fixtures with zig's bundled clang (pip install ziglang==0.13.0 into any venv):
#   ZIG="python -m ziglang" bash generate.sh
set -euo pipefail
cd "$(dirname "$0")"
ZIG=${ZIG:-"python -m ziglang"}
$ZIG cc -target x86_64-linux-gnu -g -O0 -Wl,--build-id=sha1 -o crash.elf crash.c
$ZIG cc -target aarch64-macos -g -O0 -o crash.macho crash.c
$ZIG cc -target aarch64-macos -g -O0 -c -o crash.macho.o crash.c
