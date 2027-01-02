/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef BOOTWEB_H
#define BOOTWEB_H
#include <stddef.h>
#include <stdint.h>

#ifdef _WIN32
#define BW_API __declspec(dllexport)
#else
#define BW_API __attribute__((visibility("default")))
#endif

/* F7005MV3, F7015MV3, SG350H and the G7716V6 installer share this tree. New
 * models must add a layout id, a table entry in layout.c, an FDT validator and
 * their own adapter constants; nothing below assumes a board's offsets outside
 * the table. G7716V6 keeps every stock partition read-only and only maintains
 * the bootweb slot in "others", so its update mode is SELF_ONLY. */
#define BW_BOARD_F7015MV3 "zte_f7015mv3"
#define BW_FDT_F7015MV3 "zte,f7015mv3"
/* F7015MV3 vid=2, V2.0.0P1N19. First 128 KiB, distinct from F7005 N19. */
#ifdef BW_TEST_BASE_F7015MV3
#define BW_BASE_F7015MV3 BW_TEST_BASE_F7015MV3
#else
#define BW_BASE_F7015MV3 "44f51dc8b56efcce92a5c336bf302fd967be74a15186f88a26d51aa35f08cef6"
#endif
#define BW_BOARD_F7005 "zte_f7005mv3"
#define BW_BOARD_SG350H "star_sg350h"
#define BW_BOARD_G7716 "zte_g7716v6"
/* Displayed on the recovery page and /api/state; bump for every test build. */
#define BW_VERSION "2026.12.24-7"
#define BW_FDT_F7005 "zte,f7005mv3"
#define BW_FDT_SG350H "star,sg350h"
#define BW_FDT_G7716 "zte,g7716v6"
/* Test builds define BW_TEST_BASE so bw_test_build() refuses to load them as
 * production; the value itself is unused. */
/* F7005 fingerprint window is the read-only first erase block (0x0..0x20000).
 * Empty by default: an unmeasured build fails closed instead of accepting any
 * board. Supply -DBW_BASE_F7005="..." from tools/build.py. */
#ifndef BW_BASE_F7005
#ifdef BW_TEST_BASE_F7005
#define BW_BASE_F7005 BW_TEST_BASE_F7005
#else
#define BW_BASE_F7005 ""
#endif
#endif
/* SG350H zxboot fingerprint window: first erase block of the boot partition.
 * Empty until measured on hardware; test builds may override. */
#ifndef BW_BASE_SG350H
#ifdef BW_TEST_BASE_SG350H
#define BW_BASE_SG350H BW_TEST_BASE_SG350H
#else
#define BW_BASE_SG350H ""
#endif
#endif
/* G7716V6 fingerprint window is the first erase block of u-boot, measured on
 * hardware: sha256(0x0..0x20000). Empty by default so an unmeasured build
 * fails closed instead of accepting any board. */
#ifndef BW_BASE_G7716
#ifdef BW_TEST_BASE_G7716
#define BW_BASE_G7716 BW_TEST_BASE_G7716
#else
#define BW_BASE_G7716 ""
#endif
#endif
/* F7005 boards in the field use at least these two U-Boot builds. Keep one
 * bootweb image usable on both; a base outside the whitelist still starts the
 * service, but the page shows a warning and the user decides whether to flash. */
#define BW_BASE_F7005_N19 "becab8d8baae720bfd80600863f9272bf2431632aa5245935bc27df861539ae0"
#define BW_BASE_F7005_N22 "8b8a9c40d6a3834b01900cb551d4c5194e27b226f6a9fb6ed9dee474ae7b4940"
#define BW_FLASH_SIZE 0x10000000u
#define BW_ERASE_SIZE 0x20000u
#define BW_PAGE_SIZE 0x800u
#define BW_MAX_UPLOAD 0x0fa10000u
#define BW_ERROR_SIZE 192u
/* RAM boot staging: bootweb receives an initramfs FIT here, validates only the
 * FIT header, then returns 0 so the U-Boot boot command runs `bootm <addr>`.
 * 0x88000000..0x8E000000 is free on all three boards while bootweb itself runs
 * at 0x93000000, so nothing is ever written to NAND for a RAM trial. */
#define BW_RAMBOOT_ADDR 0x88000000u
#define BW_RAMBOOT_MAX  0x06000000u
#define BW_FIT_MAGIC    0xd00dfeedu

/* Counts below are DT nodes, not just writable partitions: F7005 has 5 usable
 * partitions plus the optional "whole flash" aggregate node. SG350H has 7.
 * New models append an enum value and a matching table entry. */
enum bw_layout { BW_LAYOUT_F7005 = 0, BW_LAYOUT_SG350H = 1, BW_LAYOUT_G7716 = 2,
                 BW_LAYOUT_F7015MV3 = 3, BW_LAYOUT_COUNT = 4 };
/* SELF_ONLY installs nothing but bootweb's own slot: package validation and
 * /api/upload reject every firmware image while the page keeps working. */
enum bw_update_mode { BW_UPDATE_FULL = 0, BW_UPDATE_INITRAMFS_STAGE = 1,
                      BW_UPDATE_SELF_ONLY = 2 };
enum bw_pkg_mode { BW_PKG_SYSUPGRADE_UBI = 0, BW_PKG_INITRAMFS_SLOT = 1 };
/* Per-layout platform constants. The installed-code fingerprint is the first
 * read-only erase block; the partition DTB is validated from the package, not
 * read from flash. */
struct bw_layout_info {
    uint32_t layout;
    uint32_t base_offset, base_size; /* installed-code fingerprint window */
    const char *base_sha256;
    uint32_t dtb_offset;             /* where the installed partition DTB is */
    uint32_t write_floor;            /* no write span may start below this */
    uint32_t root_offset, root_capacity;
    uint32_t factory_offset, factory_size; /* 0 = layout has no factory part */
    const char *board;               /* CONTROL/package directory board id */
    const char *model;               /* human-readable model shown by the page */
    const char *fdt_board;           /* required root compatible */
    const char *root_name;           /* filesystem/target span name */
    const char *const *devices;      /* required metadata supported_devices,
                                      * each must appear exactly once */
    /* Board/update fields. F7005 keeps FULL + SYSUPGRADE_UBI; SG350H uses
     * INITRAMFS_STAGE + INITRAMFS_SLOT and writes only kernel1. */
    uint32_t kernel_offset, kernel_capacity, kernel_max;
    uint32_t update_mode, pkg_mode;
    uint32_t env_offset, env_size, env_require_envver;
    uint32_t bootm_addr, payload_addr, upload_bytes;
};
BW_API const struct bw_layout_info *bw_layout_info(uint32_t layout);
BW_API const char *bw_layout_base(uint32_t layout);
enum bw_kind { BW_SYSTEM = 1, BW_UBOOT = 2 };
enum bw_state { BW_IDLE, BW_RECEIVING, BW_VALIDATING, BW_READY, BW_QUEUED,
                BW_WRITING, BW_SUCCESS, BW_FAILED, BW_CANCELLED };
struct bw_span {
    uint32_t offset, capacity;
    uint64_t data_offset, length;
    char name[16], sha256[65];
};
struct bw_result {
    uint32_t kind, layout, count;
    uint64_t package_bytes;
    char package_sha256[65];
    struct bw_span writes[3];
    /* A stock sysupgrade.bin carries a raw squashfs "root". When this flag is
     * set, bw_execute() streams the generated rootfs.ubi PEB by PEB while
     * writing; no second full image is held in RAM. */
    uint32_t root_generated, reserved0;
    uint64_t root_source_offset, root_source_length;
};

/* All offsets below are physical NAND byte offsets. These are NOT raw/OOB
 * operations: read/write MUST use the verified vendor ECC path. Query bad
 * blocks before touching flash. Never substitute a shell command adapter. */
enum bw_caps {
    BW_CAP_RAM_NETWORK = 1u << 0,
    BW_CAP_ECC_BADBLOCK = 1u << 1,
    BW_CAP_RAM_BACKUP = 1u << 2,
    BW_CAP_SERIAL_RESCUE = 1u << 3,
    BW_CAP_BOOT_CONTAINER = 1u << 4,
    BW_CAP_NATIVE_LAYOUT = 1u << 5,
    /* Write build: install kernel + root. Everything below the kernel (u-boot,
     * others/bootweb, parameter tags) stays read-only. */
    BW_CAP_ROOT_WRITE = 1u << 7,
    /* Initramfs-stage build: install only the kernel1 slot. */
    BW_CAP_KERNEL_WRITE = 1u << 8
};
#define BW_REQUIRED (BW_CAP_RAM_NETWORK | BW_CAP_ECC_BADBLOCK | BW_CAP_RAM_BACKUP)
struct bw_port {
    void *context;
    uint32_t capabilities;
    int (*is_bad)(void *, uint32_t block); /* 0 good, 1 bad, <0 error */
    int (*read)(void *, uint32_t offset, void *dst, size_t len);
    int (*erase)(void *, uint32_t block); /* exactly one erase block */
    int (*write_page)(void *, uint32_t offset, const void *page);
    /* Mandatory for U-Boot tasks: target-specific BTL/container integrity,
     * loading length and executable layout check, not merely a SHA check. */
    int (*verify_boot)(void *, const void *stage2, size_t length);
    void (*watchdog)(void *);
    void (*progress)(void *, const char *phase, uint32_t done, uint32_t total);
};

BW_API void bw_sha256(const void *, size_t, char out[65]);
BW_API const char *bw_base_hash(void);
BW_API int bw_test_build(void);
BW_API uint32_t bw_crc32(const void *, size_t);
BW_API int bw_validate(const void *package, size_t length, const char *base_hash,
                       uint32_t layout, struct bw_result *, char error[BW_ERROR_SIZE]);
/* Revalidates the package, rereads the installed base, preflights ALL targets
 * before the first erase, and hashes readback. scratch >= BW_ERASE_SIZE.
 * ubi_work is only used when validation found a raw squashfs root; it must be
 * large enough for the generated layout+rootfs PEBs (about root size + 9%).
 * The generated stream is written through the same bad-block-skipping path. */
BW_API int bw_execute(const void *, size_t, const char *base_hash, uint32_t layout,
                      const struct bw_port *, void *scratch, size_t scratch_bytes,
                      void *ubi_work, size_t ubi_work_bytes,
                      char error[BW_ERROR_SIZE]);

/* F7005 env block at 0x280000 (128 KiB): standard little-endian CRC over
 * bytes[4..], no envver marker. The check is read-only; the env is never
 * rewritten here. New models supply their own offset, size and marker policy. */
#define BW_ENV_F7005_OFFSET 0x280000u
#define BW_ENV_F7005_SIZE 0x20000u
#define BW_ENV_MAX_SIZE 0x80000u
struct bw_env_status {
    uint32_t crc_ok, version_ok, needs_repair;
    uint32_t crc_stored, crc_calc;
    char ethaddr[18];
};
/* bw_env_check() checks BW_ENV_F7005_OFFSET without requiring envver. */
BW_API int bw_env_check(const struct bw_port *, void *scratch, size_t scratch_bytes,
                        struct bw_env_status *, char error[BW_ERROR_SIZE]);
BW_API int bw_env_check_at(const struct bw_port *, uint32_t offset, uint32_t size,
                           void *scratch, size_t scratch_bytes,
                           struct bw_env_status *, int require_envver,
                           char error[BW_ERROR_SIZE]);

/* One upload and task per bootweb instance; the caller serializes HTTP events.
 * The frozen upload buffer remains owned by the task through success/failure.
 * token is supplied by the transport (at least 128 random bits in the HTTP port).
 * A retry of the SAME confirm is idempotent, not a second flash operation. */
struct bw_task {
    uint32_t state, layout;
    uint64_t id;
    size_t expected, received, capacity;
    uint8_t *buffer;
    char token[65], base[65], error[BW_ERROR_SIZE];
    struct bw_result result;
};
BW_API int bw_task_init(struct bw_task *, void *buffer, size_t capacity,
                        const char *base, uint32_t layout, const char *token);
BW_API int bw_task_begin(struct bw_task *, size_t length, uint64_t id);
BW_API int bw_task_feed(struct bw_task *, const void *, size_t);
BW_API int bw_task_finish(struct bw_task *);
BW_API int bw_task_confirm(struct bw_task *, uint64_t id, const char *digest,
                           const char *token);
BW_API int bw_task_cancel(struct bw_task *, const char *token);
BW_API int bw_task_run(struct bw_task *, const struct bw_port *, void *, size_t);

/* Bootweb updates its own NAND slot while the running copy stays in RAM.
 * The image must be a legacy uImage linked for 0x93000000, fit the slot, and
 * carry the board's bootweb name. Blocks are never skipped: a bootable image
 * has to stay contiguous, so a bad block aborts before the first erase. */
struct bw_self_port {
    void *context;
    uint32_t offset, size;                 /* bootweb slot; size is erase-aligned */
    int (*is_bad)(void *, uint32_t block);
    int (*read)(void *, uint32_t offset, void *dst, size_t len);
    int (*erase)(void *, uint32_t block);
    int (*write_page)(void *, uint32_t offset, const void *page);
    void (*poll)(void *);                  /* optional watchdog/ethernet keepalive */
};
BW_API int bw_self_check(const struct bw_self_port *, const void *image, size_t length,
                         const char *name_prefix, char name[33],
                         char error[BW_ERROR_SIZE]);
BW_API int bw_self_apply(const struct bw_self_port *, const void *image, size_t length,
                         void *scratch, size_t scratch_bytes, char error[BW_ERROR_SIZE]);

/* Header-only HTTP parser. Body bytes are fed separately, never interpreted as
 * headers. No chunked bodies, multipart, pipelining or keep-alive are accepted. */
struct bw_request {
    char method[8], path[32], token[65];
    char host[64], origin[96];
    uint64_t length;
};
BW_API int bw_http_parse(const void *header, size_t length, struct bw_request *,
                         char error[BW_ERROR_SIZE]);
struct bw_entry_io {
    void *context;
    int gpio_verified; /* only after physical press/release/polarity measurements */
    int (*pressed)(void *); /* normalized 0/1, negative means read failure */
    uint64_t (*milliseconds)(void *);
    void (*poll)(void *);
    /* Optional status indicator: 1 = on, 0 = off. NULL means none. Lets the
     * gate heartbeat while the key is held without this platform-neutral file
     * knowing which pin drives the lamp. */
    void (*led)(void *, int on);
};
/* 1 = continuously held for 3 seconds; 0 = normal boot; -1 = unverified/error.
 * No GPIO number or MMIO register is guessed or modified by this function. */
BW_API int bw_reset_entry(const struct bw_entry_io *);
#endif
