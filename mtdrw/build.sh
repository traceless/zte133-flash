#!/bin/sh
# Cross-build mtdrw for the board (aarch64, statically linked musl).
#
#   ./build.sh [output]
#
# Uses the OpenWrt toolchain that lives in this tree.  Override with
# TOOLCHAIN=/path/to/bin or CROSS=<gcc-prefix>.
set -e

here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
out=${1:-$here/mtdrw}

TOOLCHAIN=${TOOLCHAIN:-$root/src/openwrt/staging_dir/toolchain-aarch64_cortex-a53_gcc-14.3.0_musl/bin}
CROSS=${CROSS:-aarch64-openwrt-linux-musl-gcc}

# The OpenWrt gcc wrapper expects STAGING_DIR; set it so the build is quiet.
export STAGING_DIR=${STAGING_DIR:-$root/src/openwrt/staging_dir}

"$TOOLCHAIN/$CROSS" -static -O2 -Wall -o "$out" "$here/mtdrw.c"
echo "built $out"
