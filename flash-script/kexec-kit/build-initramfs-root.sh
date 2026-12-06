#!/bin/sh
# 重新编译 5 分区 initramfs 的静态 init。
# 依赖 OpenWrt aarch64 musl 工具链；mtdrw 由 ../../mtdrw/build.sh 生成。
set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$HERE/../.." && pwd)
SRC=${SRC:-$HERE/initramfs-5p-root}
TC=${CROSS_COMPILE:-$ROOT/zte133-openwrt/staging_dir/toolchain-aarch64_cortex-a53_gcc-14.3.0_musl/bin/aarch64-openwrt-linux-musl-}

"${TC}gcc" -static -O2 -Wall -o "$SRC/init" "$SRC/init.c"
echo "已生成 $SRC/init"
