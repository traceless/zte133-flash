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
static const char *const f7015mv3_devices[] = {
    BW_FDT_F7015MV3, "zte,zxhn-f7015mv3", 0
};
static const char *const f7005_devices[] = {"zte,f7005mv3", 0};
/* SG350H kernel1 is 32 MiB with 4 erase blocks reserved for bad-block growth;
 * bootweb writes only this slot, the 211 MiB UBI is left to initramfs. */
static const char *const sg350h_devices[] = {
    "star,sg350h", "zte,sg351-sg350-v1.1", "zte,zxslc-sg351-sg350-v1_1", 0
};
/* G7716V6 keeps the stock 14-partition table untouched. wlan (QCN9224
 * caldata), usercfg and parameter tags carry per-unit calibration, so the
 * installer never writes firmware at all: write_floor stays at kernel1 and
 * both root and kernel capacities are 0, which makes every package target
 * invalid. bootweb lives in the empty tail of "others" exactly as on F7005. */
static const char *const g7716_devices[] = {"zte,g7716v6", 0};
static const struct bw_layout_info table[BW_LAYOUT_COUNT] = {
    {BW_LAYOUT_F7005, 0x0u, 0x20000u, BW_BASE_F7005,
     0u, 0x700000u, 0x1700000u, 0xe900000u, 0, 0,
     BW_BOARD_F7005, "F7005MV3", BW_FDT_F7005, "rootfs.ubi",
     f7005_devices,
     0x700000u, 0x1000000u, 0x1000000u,
     BW_UPDATE_FULL, BW_PKG_SYSUPGRADE_UBI,
     0x280000u, 0x20000u, 0u,
     0x93000000u, 0x93000000u, BW_MAX_UPLOAD},
    {BW_LAYOUT_SG350H, 0x0u, 0x20000u, BW_BASE_SG350H,
     0u, 0x2200000u, 0u, 0u, 0, 0,
     BW_BOARD_SG350H, "SG350H", BW_FDT_SG350H, "kernel1",
     sg350h_devices,
     0x2200000u, 0x2000000u, 0x1F80000u,
     BW_UPDATE_INITRAMFS_STAGE, BW_PKG_INITRAMFS_SLOT,
     0x180000u, 0x80000u, 0u,
     0x92FFFFC0u, 0x93000000u, 32u * 1024u * 1024u},
    {BW_LAYOUT_G7716, 0x0u, 0x20000u, BW_BASE_G7716,
     0u, 0x1700000u, 0u, 0u, 0, 0,
     BW_BOARD_G7716, "G7716V6", BW_FDT_G7716, "",
     g7716_devices,
     0u, 0u, 0u,
     BW_UPDATE_SELF_ONLY, BW_PKG_SYSUPGRADE_UBI,
     0x280000u, 0x20000u, 0u,
     0x93000000u, 0x93000000u, BW_MAX_UPLOAD},
    /* ZWRT zte_f7015mv3: keep 23 MiB OEM data and the final MiB for BBT. */
    {BW_LAYOUT_F7015MV3, 0u, 0x20000u, BW_BASE_F7015MV3,
     0u, 0x1700000u, 0x2700000u, 0xd800000u, 0, 0,
     BW_BOARD_F7015MV3, "F7015MV3", BW_FDT_F7015MV3, "rootfs.ubi",
     f7015mv3_devices,
     0x1700000u, 0x1000000u, 0x1000000u,
     BW_UPDATE_FULL, BW_PKG_SYSUPGRADE_UBI,
     0x280000u, 0x20000u, 0u,
     0x93000000u, 0x93000000u, BW_MAX_UPLOAD},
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
    {
        const struct bw_layout_info *li = bw_layout_info(layout);
        return li && li->base_sha256[0] && bw_string(base, li->base_sha256);
    }
}
