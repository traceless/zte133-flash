/* SPDX-License-Identifier: GPL-2.0-only */
#include "internal.h"
/* One table today. New models append an enum value (bootweb.h), a matching
 * entry here, an FDT validator and their own adapter constants.
 *
 * BW_LAYOUT_F7005:
 *   u-boot 3M@0x0 (env at 0x280000), others 2M@0x300000 (stock BootImageNum;
 *   bootweb lives in its last 256 KiB at 0x4C0000), parameter tags 2M@0x500000
 *   (stock optical-port data, never written), kernel 16M@0x700000,
 *   ubi 233M@0x1700000. This matches the third-party 5-partition table.
 * No factory partition: reset runs in userspace, so factory_size 0 makes the
 * service advertise can_factory_restore=false and the page hide those forms.
 * Secure boot validates 0x0..0x280000, so the fingerprint window is the first
 * read-only erase block and nothing may be written below the kernel. */
static const char *const f7005_devices[] = {"zte,f7005mv3", 0};
/* SG350H kernel1 is 32 MiB with 4 erase blocks reserved for bad-block growth;
 * bootweb writes only this slot, the 211 MiB UBI is left to initramfs. */
static const char *const sg350h_devices[] = {
    "star,sg350h", "zte,sg351-sg350-v1.1", "zte,zxslc-sg351-sg350-v1_1", 0
};
/* Skyworth SK-D840L ZWRT layout (DTS declaration order is /dev/mtdN):
 *   u-boot 2M@0x0 (env at 0x180000), parameter tags 3M@0x1d00000,
 *   kernel 22M@0x200000, others 1M@0x1800000 (bootweb in its last 256 KiB at
 *   0x18C0000; first 1 KiB and 0x80000 region hold stock data), wlan 4M@0x1900000,
 *   ubi 224M@0x2000000. Stock sysupgrade.bin carries a raw squashfs root. */
static const char *const d840l_devices[] = {"skyworth,sk-d840l", 0};
static const struct bw_layout_info table[BW_LAYOUT_COUNT] = {
    {BW_LAYOUT_F7005, 0x0u, 0x20000u, BW_BASE_F7005,
     0u, 0x700000u, 0x1700000u, 0xe900000u, 0, 0,
     BW_BOARD_F7005, "F7005MV3", BW_FDT_F7005, "rootfs.ubi",
     f7005_devices,
     0x700000u, 0x1000000u, 0x1000000u,
     BW_UPDATE_FULL, BW_PKG_SYSUPGRADE_UBI,
     0x280000u, 0x20000u, 0u,
     0x93000000u, 0x93000000u, BW_MAX_UPLOAD,
     0x4C0000u, 0x40000u},
    {BW_LAYOUT_SG350H, 0x0u, 0x20000u, BW_BASE_SG350H,
     0u, 0x2200000u, 0u, 0u, 0, 0,
     BW_BOARD_SG350H, "SG350H", BW_FDT_SG350H, "kernel1",
     sg350h_devices,
     0x2200000u, 0x2000000u, 0x1F80000u,
     BW_UPDATE_INITRAMFS_STAGE, BW_PKG_INITRAMFS_SLOT,
     0x180000u, 0x80000u, 0u,
     0x92FFFFC0u, 0x93000000u, 32u * 1024u * 1024u,
     0x47C0000u, 0x40000u},
    {BW_LAYOUT_D840L, 0x0u, 0x20000u, BW_BASE_D840L,
     0u, 0x200000u, 0x2000000u, 0xe000000u, 0, 0,
     BW_BOARD_D840L, "SK-D840L", BW_FDT_D840L, "rootfs.ubi",
     d840l_devices,
     0x200000u, 0x1600000u, 0x1600000u,
     BW_UPDATE_FULL, BW_PKG_SYSUPGRADE_UBI,
     0x180000u, 0x20000u, 0u,
     0x93000000u, 0x93000000u, 64u * 1024u * 1024u,
     0x18C0000u, 0x40000u},
};
const struct bw_layout_info *bw_layout_info(uint32_t layout) {
    return layout < BW_LAYOUT_COUNT ? &table[layout] : 0;
}
const char *bw_layout_base(uint32_t layout) {
    return layout < BW_LAYOUT_COUNT ? table[layout].base_sha256 : 0;
}
/* One F7005 image covers the two U-Boot builds seen in the field. The compiled
 * BW_BASE_F7005 is included as well so test builds and future per-board builds
 * keep working without a second table. */
static const char *const f7005_known_bases[] = {
    BW_BASE_F7005_N19, BW_BASE_F7005_N22, BW_BASE_F7005, 0
};
static const char *const sg350h_known_bases[] = {BW_BASE_SG350H, 0};
static const char *const d840l_known_bases[] = {BW_BASE_D840L, 0};
int bw_base_known(uint32_t layout, const char *base) {
    unsigned i;
    if (!base || !bw_hex64(base)) return 0;
    if (layout == BW_LAYOUT_F7005) {
        for (i = 0; f7005_known_bases[i]; i++)
            if (f7005_known_bases[i][0] && bw_string(base, f7005_known_bases[i]))
                return 1;
        return 0;
    }
    if (layout == BW_LAYOUT_SG350H) {
        for (i = 0; sg350h_known_bases[i]; i++)
            if (sg350h_known_bases[i][0] && bw_string(base, sg350h_known_bases[i]))
                return 1;
        return 0;
    }
    if (layout == BW_LAYOUT_D840L) {
        for (i = 0; d840l_known_bases[i]; i++)
            if (d840l_known_bases[i][0] && bw_string(base, d840l_known_bases[i]))
                return 1;
        return 0;
    }
    {
        const struct bw_layout_info *li = bw_layout_info(layout);
        return li && li->base_sha256[0] && bw_string(base, li->base_sha256);
    }
}
