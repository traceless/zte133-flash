/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef BW_INTERNAL_H
#define BW_INTERNAL_H
#include "bootweb.h"
struct bw_hash { uint32_t h[8]; uint64_t bytes; uint8_t block[64]; size_t used; };
void bw_hash_init(struct bw_hash *);
void bw_hash_add(struct bw_hash *, const void *, size_t);
void bw_hash_end(struct bw_hash *, char out[65]);
void bw_zero(void *, size_t);
void bw_copy(void *, const void *, size_t);
int bw_equal(const void *, const void *, size_t);
int bw_string(const char *, const char *);
int bw_fail(char *, const char *);
uint32_t bw_be32(const uint8_t *);
uint32_t bw_le32(const uint8_t *);
uint32_t bw_crc32_linux(const void *, size_t);
uint32_t bw_crc32_ubi(const void *, size_t);
/* Build a complete PEB-aligned UBI stream from a raw squashfs root:
 * layout volume (rootfs static + empty rootfs_data dynamic) + rootfs PEBs.
 * The caller writes the stream through the ordinary bad-block-skipping path. */
size_t bw_ubi_length(size_t, uint32_t);
int bw_ubi_build(const void *, size_t, uint32_t, void *, size_t, size_t *,
                 char error[BW_ERROR_SIZE]);
/* Streaming variant: plan once, then emit one 128 KiB PEB at a time so the
 * device never needs a second copy of the whole UBI image in RAM. */
#define BW_UBI_VTBL_SIZE (128u * 172u)
struct bw_ubi_plan {
    const uint8_t *root;
    size_t root_len;
    uint32_t image_seq, rootfs_pebs, data_pebs;
    uint8_t vtbl[BW_UBI_VTBL_SIZE];
};
int bw_ubi_plan_init(struct bw_ubi_plan *, const void *, size_t, uint32_t,
                     size_t *, char error[BW_ERROR_SIZE]);
void bw_ubi_plan_peb(const struct bw_ubi_plan *, uint32_t, void *);
int bw_hex64(const char *);
/* True when base is in the known whitelist for this layout. F7005 accepts the
 * field U-Boot builds N19 and N22; other layouts keep the single build base. */
int bw_base_known(uint32_t layout, const char *base);
/* Package validation without the U-Boot fingerprint gate; runtime uses this
 * after the entry gate has already classified the installed base. */
int bw_validate_runtime(const void *, size_t, uint32_t, struct bw_result *,
                        char error[BW_ERROR_SIZE]);
int bw_decimal(const uint8_t *, size_t, uint64_t *);
/* Single native instance only. Keeps Ethernet/watchdog serviced during large
 * CRC/hash operations; callback MUST NOT reenter the validator/writer. */
void bw_set_poll(void (*)(void *), void *);
void bw_poll(void);
int bw_json_metadata(const uint8_t *, size_t, uint32_t layout, char *);
int bw_fdt_layout(const uint8_t *, size_t, uint32_t, char *);
/* Container gate for a FIT (.itb) kernel member; verifies structure only. */
int bw_fit_check(const uint8_t *, size_t, char *);
int bw_fit_dtb(const uint8_t *, size_t, const uint8_t **, size_t *, char *);
/* Maps a partition DTB to its layout id; fails closed unless it validates
 * against a table compiled into this build (F7005MV3 or F7015MV3). */
int bw_fdt_detect(const uint8_t *, size_t, uint32_t *);
#endif
