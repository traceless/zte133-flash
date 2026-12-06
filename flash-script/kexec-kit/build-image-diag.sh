#!/bin/sh
# 重新构建 F7005 5 分区安装用诊断内核 Image-diag（仅安装流程使用，禁止发布）。
# 前提：zte133-openwrt 已完成一次 7.3.6 构建，且 PATH 里有 bc。
set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$HERE/../.." && pwd)
BUILD_DIR=${BUILD_DIR:-$ROOT/zte133-openwrt/build_dir/target-aarch64_cortex-a53_musl/linux-zte_zx279133/linux-7.3.6}
OUT=${OUT:-$HERE/Image-diag}
TC=${CROSS_COMPILE:-$ROOT/zte133-openwrt/staging_dir/toolchain-aarch64_cortex-a53_gcc-14.3.0_musl/bin/aarch64-openwrt-linux-musl-}
PATCH="$HERE/patches/0001-f7005-mtd-rw-diag.patch"

[ -d "$BUILD_DIR" ] || { echo "缺少内核构建目录: $BUILD_DIR" >&2; exit 1; }

patch -p1 -d "$BUILD_DIR" < "$PATCH"
trap 'patch -R -p1 -d "$BUILD_DIR" < "$PATCH" >/dev/null 2>&1 || true' EXIT

make -C "$BUILD_DIR" ARCH=arm64 CROSS_COMPILE="$TC" Image -j"${JOBS:-8}"
cp "$BUILD_DIR/arch/arm64/boot/Image" "$OUT"
echo "已生成 $OUT"
