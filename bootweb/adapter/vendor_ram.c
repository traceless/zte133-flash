/* SPDX-License-Identifier: GPL-2.0-only
 * Gate-locked vendor attach for the F7005MV3 RAM-only path.
 *
 * DEFAULT IS OFF. The default build still links adapter/vendor_unverified.c,
 * which returns -1 unconditionally. This file is compiled only when the
 * build passes --vendor-ram (BW_VENDOR_RAM_ENABLE=1). With that alone every
 * mutating callback stays a hard -1:
 *   erase / write_page / verify_boot / reboot  -> -1
 *   capabilities                               -> 0 (no RAM/ECC/backup gate)
 *   watchdog                                   -> untouched (U-Boot keeps it)
 *
 * --vendor-write additionally defines BW_VENDOR_WRITE_ENABLE=1 and installs
 * the self-discovered erase/page-write/reset entries for kernel+root:
 *   erase      -> mtd->_erase(mtd, erase_info{addr=block,len=0x20000})
 *   write_page -> mtd->_write_oob(mtd, offset, ops{len=0x800,...})
 *   reboot     -> PSCI SYSTEM_RESET
 * Everything below the kernel (u-boot, env, others/bootweb, parameter tags)
 * stays locked; the adapter window check is the backstop.
 *
 * The vendor image is secure-boot encrypted with no recoverable symbols, so
 * NAND and Ethernet structures are located at runtime by scanning DRAM. The
 * measured F7005 U-Boot 2021.01 (2024-05-16) reports relocaddr=0x9F6A7000
 * with reloc off=0x1D6A7000, i.e. link base 0x82000000.
 * Only RAM-resident state is touched. Never implement any of this through
 * run_command("nand ...") or scripts. */
#include "platform.h"
#include "net_bridge.h"

#ifndef BW_VENDOR_RAM_ENABLE
#define BW_VENDOR_RAM_ENABLE 0
#endif
#ifndef BW_VENDOR_WRITE_ENABLE
#define BW_VENDOR_WRITE_ENABLE 0
#endif
/* F7005 single-block write self-test: enables the self-discovered erase and
 * _write_oob path for one erased block in the stock parameter-tags span. Only
 * ever compiled together with the F7005 RAM build. */
#ifndef BW_F7005_WRITE_TEST
#define BW_F7005_WRITE_TEST 0
#endif
/* Verbose bring-up trace: per-frame RX dumps, recv()/hook addresses, the
 * eth init state and the raw MTD field dump. Kept for validating a new U-Boot
 * build; off so a normal boot stays quiet. Set to 1 to re-enable. */
#ifndef BW_VENDOR_DEBUG
#define BW_VENDOR_DEBUG 0
#endif
#if BW_F7005_WRITE_TEST && !BW_VENDOR_RAM_ENABLE
#error "BW_F7005_WRITE_TEST requires BW_VENDOR_RAM_ENABLE"
#endif
#if BW_VENDOR_WRITE_ENABLE && !BW_VENDOR_RAM_ENABLE
#error "BW_VENDOR_WRITE_ENABLE requires BW_VENDOR_RAM_ENABLE"
#endif

#if BW_VENDOR_RAM_ENABLE
/* ZTE variant UART, same map as zx133-build/scripts/p3-marker/marker.S:
 * DR = 0x04, FR = 0x14 (NOT the standard PL011 0x00/0x18). */
#define BW_UART_BASE 0x10d0d000u
#define BW_UART_DR   0x04u

#ifdef BW_G7716
/* G7716V6 U-Boot V3.0.6P1N13 is an encrypted vendor image with no recovered
 * link address (docs/G7716V6-可行性评审.md). Do not guess one: derive the base
 * from gd's own relocaddr/reloc_off and keep the result inside the 1 GiB DRAM
 * window declared by mem=1024M and patch=0xbff70000. Only the bootweb slot is
 * writable; the firmware window below is deliberately empty, so this build can
 * never touch the stock 14-partition table. */
#define BW_LAYOUT_ID      BW_LAYOUT_G7716
#define BW_UB_DERIVE_BASE 1
#define BW_DRAM_START     0x80000000ull
#define BW_DRAM_END       0xC0000000ull
/* Self-update slots are 256 KiB and firmware flashing is disabled on this
 * layout, so 1 MiB is ample. The 120 MiB buffer pushed __bss_end to
 * 0x9A90F65C, into the vendor U-Boot stack: the entry BSS wipe then destroyed
 * the return frame and the board hung after the gate. */
#define BW_UPLOAD_BYTES   (1u * 1024u * 1024u)
#define BW_WRITE_CAPS     (BW_REQUIRED | BW_CAP_NATIVE_LAYOUT)
#elif defined(BW_SG350H)
/* SG350H U-Boot 2021.01 reports relocaddr=0x9FF41000 with reloc off=0x17F41000,
 * i.e. link base 0x88000000; MTD is "nand0" with 64-byte OOB. */
#define BW_LAYOUT_ID      BW_LAYOUT_SG350H
#define BW_UB_LINK_BASE   0x88000000ull
#define BW_UPLOAD_BYTES   (32u * 1024u * 1024u)
#define BW_WRITE_CAPS     (BW_REQUIRED | BW_CAP_KERNEL_WRITE | BW_CAP_NATIVE_LAYOUT)
#else
/* The F7005 vendor U-Boot 2021.01 (2024-05-16) reports relocaddr=0x9F6A7000
 * with reloc off=0x1D6A7000, i.e. link base 0x82000000. */
#define BW_LAYOUT_ID      BW_LAYOUT_F7005
#define BW_UB_LINK_BASE   0x82000000ull
/* The buffer holds the uploaded package for validation; bw_execute() streams
 * the generated rootfs.ubi PEB by PEB from it, so it is not a second image.
 * 100 MiB covers the largest packages seen (~36 MB) with ample headroom. */
#define BW_UPLOAD_BYTES   (100u * 1024u * 1024u)
#define BW_WRITE_CAPS     (BW_REQUIRED | BW_CAP_ROOT_WRITE | BW_CAP_KERNEL_WRITE | BW_CAP_NATIVE_LAYOUT)
#endif
/* recv() loads the vendor RX hook from a fixed image-relative slot. Measured
 * 2026-11-17 on 2021.01 (2024-05-16): two RX paths do
 *   adrp x0,<page>; ldr x3,[x0,#0xe0]; cbnz x3; ...; blr x3
 * with the slot at recv_runtime + 0x9F30C (0x9f76b0e0 when recv=0x9f6cbdd4). */
#define BW_ETH_HOOK_FROM_RECV 0x9F30Cu
/* gd field offsets, cross-checked against bdinfo on the same boot. */
#define BW_GD_RELOCADDR 0x70u
#define BW_GD_RELOC_OFF 0x98u

/* F7005 and SG350H keep a fixed U-Boot link base and relocate the vendor
 * image near the top of DRAM. A 512 MiB board lands in the 32 MiB below
 * 0xA0000000; a 1 GiB board lands in the same top-of-DRAM window below
 * 0xC0000000. Select the window from the live gd pointer so the gd/relocaddr
 * checks, the MTD/ethernet scan and the function-pointer checks all cover the
 * same region. */
#define BW_UB_WIN512_START 0x9E000000ull
#define BW_UB_WIN512_END   0xA0000000ull
#define BW_UB_WIN1G_START  0xBE000000ull
#define BW_UB_WIN1G_END    0xC0000000ull
#ifndef BW_UB_DERIVE_BASE
static int bw_ub_win_for(uintptr_t p, uintptr_t *lo, uintptr_t *hi) {
    if (p >= BW_UB_WIN512_START && p < BW_UB_WIN512_END) {
        *lo = BW_UB_WIN512_START;
        *hi = BW_UB_WIN512_END;
        return 1;
    }
    if (p >= BW_UB_WIN1G_START && p < BW_UB_WIN1G_END) {
        *lo = BW_UB_WIN1G_START;
        *hi = BW_UB_WIN1G_END;
        return 1;
    }
    return 0;
}
#endif
/* Defaults match the previous fixed 0x9E000000-0xA0000000 checks, so the
 * derived-base G7716 build is unaffected. */
static uintptr_t bw_ub_win_start = BW_UB_WIN512_START;
static uintptr_t bw_ub_win_end = BW_UB_WIN512_END;

#define BW_ETH_DEV_STATE 0x28u
#define BW_ETH_DEV_INIT  0x30u
#define BW_ETH_DEV_SEND  0x38u
#define BW_ETH_DEV_RECV  0x40u
#define BW_ETH_DEV_HALT  0x48u
#define BW_ETH_DEV_MAC   0x14u

#define BW_MAX_FRAME 1536u

struct bw_ub_eth_dev {
    char name[16];                                    /* 0x00 */
    uint32_t reserved_10;                             /* 0x10 */
    uint8_t mac[6];                                   /* 0x14 */
    uint8_t reserved_1a[0x28 - 0x1a];                 /* 0x1a */
    int32_t state;                                    /* 0x28 */
    int32_t reserved_2c;                              /* 0x2c */
    int (*init)(void *dev, void *bd);                 /* 0x30 */
    int (*send)(void *dev, void *packet, int length); /* 0x38 */
    int (*recv)(void *dev);                           /* 0x40 */
    void (*halt)(void *dev);                          /* 0x48 */
};
_Static_assert(__builtin_offsetof(struct bw_ub_eth_dev, mac) == BW_ETH_DEV_MAC, "eth mac offset");
_Static_assert(__builtin_offsetof(struct bw_ub_eth_dev, state) == BW_ETH_DEV_STATE, "eth state offset");
_Static_assert(__builtin_offsetof(struct bw_ub_eth_dev, init) == BW_ETH_DEV_INIT, "eth init offset");
_Static_assert(__builtin_offsetof(struct bw_ub_eth_dev, send) == BW_ETH_DEV_SEND, "eth send offset");
_Static_assert(__builtin_offsetof(struct bw_ub_eth_dev, recv) == BW_ETH_DEV_RECV, "eth recv offset");
_Static_assert(__builtin_offsetof(struct bw_ub_eth_dev, halt) == BW_ETH_DEV_HALT, "eth halt offset");

struct bw_ub_mtd {
    uint32_t type;          /* 0x00 */
    uint32_t flags;         /* 0x04 */
    uint64_t size;          /* 0x08 */
    uint32_t erasesize;     /* 0x10 */
    uint32_t writesize;     /* 0x14 */
    uint32_t writebufsize;  /* 0x18 */
    uint32_t oobsize;       /* 0x1c */
    uint8_t reserved_20[0x38 - 0x20];
    char *name;             /* 0x38 */
};
_Static_assert(__builtin_offsetof(struct bw_ub_mtd, flags) == 0x04, "mtd flags offset");
_Static_assert(__builtin_offsetof(struct bw_ub_mtd, size) == 0x08, "mtd size offset");
_Static_assert(__builtin_offsetof(struct bw_ub_mtd, erasesize) == 0x10, "mtd erasesize offset");
_Static_assert(__builtin_offsetof(struct bw_ub_mtd, writesize) == 0x14, "mtd writesize offset");
_Static_assert(__builtin_offsetof(struct bw_ub_mtd, name) == 0x38, "mtd name offset");

#if BW_VENDOR_WRITE_ENABLE || BW_F7005_WRITE_TEST
struct bw_ub_erase_info {
    struct bw_ub_mtd *mtd;  /* 0x00 */
    uint64_t addr;          /* 0x08 */
    uint64_t len;           /* 0x10 */
    uint64_t fail_addr;     /* 0x18 */
    uint64_t time;          /* 0x20 */
    uint64_t retries;       /* 0x28 */
    uint32_t dev;           /* 0x30 */
    uint32_t cell;          /* 0x34 */
    void (*callback)(struct bw_ub_erase_info *); /* 0x38 */
    uint64_t priv;          /* 0x40 */
    uint8_t state;          /* 0x48 */
    uint8_t pad_49[7];
    void *next;             /* 0x50 */
    int scrub;              /* 0x58 */
    uint8_t pad_5c[4];
};
_Static_assert(__builtin_offsetof(struct bw_ub_erase_info, mtd) == 0x00, "erase_info mtd");
_Static_assert(__builtin_offsetof(struct bw_ub_erase_info, addr) == 0x08, "erase_info addr");
_Static_assert(__builtin_offsetof(struct bw_ub_erase_info, len) == 0x10, "erase_info len");
_Static_assert(__builtin_offsetof(struct bw_ub_erase_info, state) == 0x48, "erase_info state");
_Static_assert(__builtin_offsetof(struct bw_ub_erase_info, next) == 0x50, "erase_info next");
/* kernel (16 MiB @0x700000) and the whole 233 MiB ubi partition starting at
 * 0x1700000 (there is no factory partition). Everything below 0x700000 --
 * including the stock 2 MiB "others" window at 0x300000 (factory BootImageNum
 * in its first 4 KiB, bootweb in its last 256 KiB) and the stock "parameter
 * tags" window at 0x500000 -- is outside every write span. The F7005 env at
 * 0x280000 is never rewritten. */
#ifdef BW_SG350H
#define BW_WRITE_START 0x2200000u
#define BW_WRITE_END   0x4200000u
#define BW_ROOT_START  0u
#define BW_ROOT_END    0u
#elif defined(BW_G7716)
/* Installer only: no firmware span exists, so every checked write fails. */
#define BW_WRITE_START 0u
#define BW_WRITE_END   0u
#define BW_ROOT_START  0u
#define BW_ROOT_END    0u
#else
#define BW_WRITE_START 0x700000u
#define BW_WRITE_END   0x1700000u
#define BW_ROOT_START  0x1700000u
#define BW_ROOT_END    0x10000000u
#endif
/* bootweb's own slot. Self-update may rewrite ONLY this range, and only
 * while the running image is resident in RAM. */
#ifdef BW_SG350H
#define BW_SELF_OFFSET 0x47C0000u
#else
#define BW_SELF_OFFSET 0x4C0000u
#endif
#define BW_SELF_SIZE   0x40000u
#endif

static void bw_copy_bytes(void *dst, const void *src, size_t n) {
    unsigned char *d = dst;
    const unsigned char *s = src;
    while (n--) *d++ = *s++;
}
static int bw_same_text(const char *a, const char *b) {
    while (*a && *a == *b) { a++; b++; }
    return *a == *b;
}

static uintptr_t bw_ub_delta;
/* U-Boot's link base. Measured boards compile it in; an encrypted, unmeasured
 * vendor build (G7716V6) derives it from gd so no address is guessed. */
#ifdef BW_UB_LINK_BASE
static uintptr_t bw_ub_base = BW_UB_LINK_BASE;
#else
static uintptr_t bw_ub_base;
#endif
static struct bw_ub_mtd *bw_mtd;
static struct bw_ub_eth_dev *bw_eth;
static uint8_t bw_mac[6];
static struct {
    void (*receive)(void *, const void *, size_t);
    void *context;
} bw_rx;
static struct bw_ethernet bw_eth_ops;
static uint32_t bw_random_state = 0x840d1f00u;

/* This zig 0.14.1 build silently ignores -ffixed-x18, so our own code may use
 * x18 as a scratch register, while every resident U-Boot function dereferences
 * x18 as gd. x18 is therefore restored inside an assembly trampoline as the
 * last action before entering U-Boot, and saved/restored across callbacks that
 * U-Boot makes into this image. Measured: eth_init at 0x88067E08 does
 * "ldr x1, [x18]" to fetch gd->bd before calling dev->init. */
static uintptr_t bw_gd_ptr;

__asm__(
".text\n"
".balign 4\n"
".global bw_ub_call\n"
".type bw_ub_call, %function\n"
"bw_ub_call:\n"
"    stp x29, x30, [sp, #-0x30]!\n"
"    mov x29, sp\n"
"    stp x19, x20, [sp, #0x10]\n"
"    stp x21, x22, [sp, #0x20]\n"
"    mov x19, x7\n"
"    mov x20, x0\n"
"    mov x0, x1\n"
"    mov x1, x2\n"
"    mov x2, x3\n"
"    mov x3, x4\n"
"    mov x4, x5\n"
"    mov x5, x6\n"
"    ldr x18, [x19]\n"
"    blr x20\n"
"    ldp x19, x20, [sp, #0x10]\n"
"    ldp x21, x22, [sp, #0x20]\n"
"    ldp x29, x30, [sp], #0x30\n"
"    ret\n"
".size bw_ub_call, . - bw_ub_call\n");
int bw_ub_call(uintptr_t fn, uintptr_t a0, uintptr_t a1, uintptr_t a2,
               uintptr_t a3, uintptr_t a4, uintptr_t a5, uintptr_t *gd);

/* F7005 reset: PSCI SYSTEM_RESET (0x84000009) through the EL3 monitor.  The
 * ZX279133 DTS declares `psci { method = "smc" }`, and the F7005 vendor image
 * is secure-boot encrypted with no recoverable symbol for do_reset, so the
 * old guessed link address silently returned.  x18 carries U-Boot's gd and is
 * saved because zig ignores -ffixed-x18. */
__asm__(
".text\n"
".balign 4\n"
".global bw_psci_system_reset\n"
".type bw_psci_system_reset, %function\n"
"bw_psci_system_reset:\n"
"    stp x29, x30, [sp, #-0x20]!\n"
"    mov x29, sp\n"
"    str x18, [sp, #0x10]\n"
"    movz x0, #0x0009\n"
"    movk x0, #0x8400, lsl #16\n"
/* .inst, not the mnemonic: the freestanding target's assembler rejects `smc`
 * unless an EL3 subtarget feature is set.  0xd4000003 is `smc #0`. */
"    .inst 0xd4000003\n"
"    ldr x18, [sp, #0x10]\n"
"    ldp x29, x30, [sp], #0x20\n"
"    ret\n"
".size bw_psci_system_reset, . - bw_psci_system_reset\n");
void bw_psci_system_reset(void);

__asm__(
".text\n"
".balign 4\n"
".global bw_rx_hook_entry\n"
".type bw_rx_hook_entry, %function\n"
"bw_rx_hook_entry:\n"
"    stp x29, x30, [sp, #-0x20]!\n"
"    mov x29, sp\n"
"    str x18, [sp, #0x10]\n"
"    bl bw_rx_hook_c\n"
"    ldr x18, [sp, #0x10]\n"
"    ldp x29, x30, [sp], #0x20\n"
"    ret\n"
".size bw_rx_hook_entry, . - bw_rx_hook_entry\n");
void bw_rx_hook_entry(void *address, int length);
void bw_rx_hook_c(void *address, int length);

/* Large enough for the SG350H 512 KiB U-Boot env block; F7005 only uses the
 * first 128 KiB for its env and one erase block for page work. */
static unsigned char bw_scratch[BW_ENV_MAX_SIZE] __attribute__((aligned(64)));
static unsigned char bw_upload[BW_UPLOAD_BYTES] __attribute__((aligned(64)));

static void bw_uart_putc(char c) {
    volatile uint32_t *dr = (volatile uint32_t *)(BW_UART_BASE + BW_UART_DR);
    uint32_t gap = 200000u; /* ~0.3 ms: 16-deep FIFO never fills */
    *dr = (uint32_t)(unsigned char)c;
    while (gap--) __asm__ volatile("nop");
}
static void bw_log_text(const char *s) { while (*s) bw_uart_putc(*s++); }
static void bw_log_hex(uint64_t v, unsigned digits) {
    char buf[17];
    unsigned i;
    if (digits > 16) digits = 16;
    for (i = 0; i < digits; i++) buf[i] = "0123456789abcdef"[(v >> (4u * (digits - 1u - i))) & 15u];
    buf[digits] = 0;
    bw_log_text(buf);
}

static uint64_t bw_counter_frequency(void) {
    static uint64_t cached;
    if (!cached) {
        uint64_t v;
        __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(v));
        if (!v) v = 1;
        cached = v;
    }
    return cached;
}
static uint64_t bw_cntvct(void) {
    uint64_t v;
    __asm__ volatile("mrs %0, cntvct_el0" : "=r"(v));
    return v;
}
static uint64_t bw_milliseconds(void *context) {
    uint64_t per_ms;
    (void)context;
    /* Divide first: cntvct_el0 * 1000 would overflow a 64-bit counter. */
    per_ms = bw_counter_frequency() / 1000u;
    if (!per_ms) per_ms = 1;
    return bw_cntvct() / per_ms;
}

/* ---- resident U-Boot ABI: validate before using any measured address ---- */
/* Captured by bootweb_entry (adapter/entry.c) before any compiled body in this
 * image could repurpose x18. */
extern uintptr_t bw_entry_x18;
static int bw_ptr_in_uboot(uintptr_t p) {
    uintptr_t start = bw_ub_base + bw_ub_delta;
    return p >= start && p < start + 0x400000u;
}
static int bw_ub_init(void) {
    uintptr_t gd;
    uint64_t off, addr, magic = 0;
    /* Captured by bootweb_entry before any compiled body could reuse x18. */
    gd = bw_entry_x18;
    bw_log_text("[bootweb] uboot gd=0x");
    bw_log_hex(gd, 16);
    bw_log_text("\r\n");
#ifdef BW_UB_DERIVE_BASE
    if (gd < BW_DRAM_START || gd >= BW_DRAM_END) return -1;
#else
    {
        uintptr_t lo, hi;
        if (!bw_ub_win_for(gd, &lo, &hi)) return -1;
        bw_ub_win_start = lo;
        bw_ub_win_end = hi;
    }
#endif
    off = *(volatile uint64_t *)(gd + BW_GD_RELOC_OFF);
    addr = *(volatile uint64_t *)(gd + BW_GD_RELOCADDR);
    bw_log_text("[bootweb] uboot reloc off=0x");
    bw_log_hex(off, 16);
    bw_log_text(" relocaddr=0x");
    bw_log_hex(addr, 16);
    bw_log_text("\r\n");
    if (off == 0 || (off & 0xFFFu)) return -1;
#ifdef BW_UB_DERIVE_BASE
    /* One consistent pair, both inside this board's DRAM. relocaddr is the
     * relocated image base, so link_base = relocaddr - reloc_off; requiring a
     * 2 MiB-aligned link base keeps a bogus gd from passing as a U-Boot image. */
    if (addr < BW_DRAM_START || addr >= BW_DRAM_END || addr <= off) return -1;
    if ((addr - off) & 0x1FFFFFu) return -1;
    bw_ub_base = (uintptr_t)(addr - off);
    bw_log_text("[bootweb] uboot link base=0x");
    bw_log_hex(bw_ub_base, 16);
    bw_log_text("\r\n");
#else
    if (addr != BW_UB_LINK_BASE + off) return -1;
    {
        uintptr_t lo, hi;
        if (!bw_ub_win_for((uintptr_t)addr, &lo, &hi) ||
            lo != bw_ub_win_start || hi != bw_ub_win_end)
            return -1;
    }
#endif
    bw_log_text("[bootweb] uboot word@relocaddr=0x");
    bw_log_hex(*(volatile uint64_t *)addr, 16);
    bw_log_text("\r\n");
    magic = *(volatile uint64_t *)(bw_ub_base + off);
    /* The vendor image is a secure-boot build with no recovered magic, so only
     * require a live code stream (not an erased/zero page). The gd/off/addr
     * consistency checks above remain the real gate. */
    if (magic == 0 || magic == 0xffffffffffffffffull) {
        bw_log_text("[bootweb] uboot image magic=0x");
        bw_log_hex(magic, 16);
        bw_log_text("\r\n");
        return -1;
    }
    bw_ub_delta = (uintptr_t)off;
    bw_gd_ptr = gd;
    return 0;
}

/* ---- runtime discovery for the F7005 vendor U-Boot ----
 * No symbol table or link addresses can be recovered offline (the flashed
 * image is secure-boot encrypted), so locate
 * the live struct mtd_info that nand_init() left in DRAM. Two independent
 * read-only probes: (a) find the "spi-nand0" string, then the qwords that
 * point at it (the mtd_info name field); (b) fingerprint size/erasesize/
 * writesize/oobsize. Nothing here calls into U-Boot; it only dumps. */
#ifdef BW_G7716
/* 1 GiB DRAM window; narrowed to ±64 MiB around the relocated image at
 * discovery time, because U-Boot globals live inside its own loaded image. */
#define BW_SCAN_START   0x80000000ull
#define BW_SCAN_END     0xC0000000ull
#define BW_MTD_NAME     "spi-nand0"
#define BW_MTD_NAME_LEN 10u
#define BW_MTD_OOB_SIZE 0x80u
#elif defined(BW_SG350H)
#define BW_SCAN_START   0x9E000000ull
#define BW_SCAN_END     0xA0000000ull
#define BW_MTD_NAME     "nand0"
#define BW_MTD_NAME_LEN 5u
#define BW_MTD_OOB_SIZE 0x40u
#else
#define BW_SCAN_START   0x9E000000ull
#define BW_SCAN_END     0xA0000000ull
#define BW_MTD_NAME     "spi-nand0"
#define BW_MTD_NAME_LEN 10u
#define BW_MTD_OOB_SIZE 0x80u
#endif
#define BW_DUMP_BYTES   0x100u
#define BW_DISCOVER_MAX 4u
/* Measured boards scan their fixed window; the derived build shrinks it to the
 * relocated image neighbourhood before the first probe. */
static uintptr_t bw_scan_start = BW_SCAN_START;
static uintptr_t bw_scan_end = BW_SCAN_END;

static uintptr_t bw_find_text(uintptr_t start, uintptr_t end) {
    uintptr_t p;
    for (p = start; p + BW_MTD_NAME_LEN < end; p++) {
        if (*(volatile unsigned char *)p != (unsigned char)'s') continue;
        if (bw_same_text((const char *)p, BW_MTD_NAME)) return p;
    }
    return 0;
}
#if BW_VENDOR_DEBUG
static char *bw_hex_put(char *o, uint64_t v, unsigned digits) {
    unsigned i;
    for (i = 0; i < digits; i++) *o++ = "0123456789abcdef"[(v >> (4u * (digits - 1u - i))) & 15u];
    return o;
}
#endif
/* Sixteen 0x20-byte segments per candidate, each printed twice. Short lines
 * survive the lossy console capture; the segment index makes gaps obvious. */
static void bw_dump_fields(uintptr_t p) {
#if BW_VENDOR_DEBUG
    static char line[128];
    unsigned seg, rep, i;
    for (seg = 0; seg < 0x100u; seg += 0x20u) {
        for (rep = 0; rep < 2; rep++) {
            char *o = line;
            *o++ = 'c';
            o = bw_hex_put(o, p, 8);
            *o++ = ':';
            o = bw_hex_put(o, seg, 2);
            *o++ = '=';
            for (i = 0; i < 0x20u; i += 8) {
                o = bw_hex_put(o, *(volatile uint64_t *)(p + seg + i), 16);
                *o++ = ',';
            }
            *o++ = '\n'; *o++ = '\r'; *o = 0;
            bw_log_text("[bootweb] ");
            bw_log_text(line);
        }
    }
#else
    (void)p;
#endif
}
static unsigned bw_find_refs(uintptr_t start, uintptr_t end, uintptr_t target) {
    uintptr_t p;
    unsigned found = 0;
    for (p = start; p + 8 <= end; p += 8) {
        uintptr_t q = *(volatile uint64_t *)p;
        if (q != target) continue;
        bw_log_text("[bootweb] ref=0x");
        bw_log_hex(p, 16);
        bw_log_text("\r\n");
        if (++found >= BW_DISCOVER_MAX) break;
    }
    return found;
}
/* struct mtd_oob_ops (64-bit): mode, pad, then five size_t, ooboffs, datbuf,
 * oobbuf. Offsets match include/linux/mtd/mtd.h of U-Boot 2021.01. */
struct bw_oob_ops {
    uint32_t mode;
    uint32_t pad_04;
    uint64_t len;
    uint64_t retlen;
    uint64_t ooblen;
    uint64_t oobretlen;
    uint32_t ooboffs;
    uint32_t pad_2c;
    uint8_t *datbuf;
    uint8_t *oobbuf;
};
/* mtd_info offsets confirmed by the two DRAM instances dumped above:
 * 0x38 name, 0x40 index, 0x48 ooblayout, 0x70 _erase, 0x80 _read (NULL),
 * 0x98 _read_oob, 0xa0 _write_oob, 0xf8 _block_isreserved. */
#define BW_MTD_INDEX      0x40u
#define BW_MTD_READ_OOB   0x98u
#define BW_MTD_BLOCK_BAD  0x100u
/* U-Boot function pointers are inside the window selected in bw_ub_init(). */
typedef int (*bw_read_oob_fn)(void *mtd, uint64_t from, struct bw_oob_ops *ops);

/* Page-aligned reads through the discovered mtd_info. spinand_mtd_read also
 * accepts unaligned runs, but the bootweb port only ever asks for whole pages,
 * so keeping the loop page-sized avoids depending on that behaviour. */
static int bw_f7005_read(void *context, uint32_t offset, void *dst, size_t len) {
    static uint8_t tail[BW_PAGE_SIZE] __attribute__((aligned(64)));
    uint8_t *out = dst;
    uint64_t fn;
    size_t done = 0;
    (void)context;
    if (!bw_mtd || (offset & (BW_PAGE_SIZE - 1u))) return -1;
    fn = *(volatile uint64_t *)((uintptr_t)bw_mtd + BW_MTD_READ_OOB);
    if (fn < bw_ub_win_start || fn >= bw_ub_win_end) return -1;
    while (done < len) {
        struct bw_oob_ops ops;
        size_t chunk = len - done;
        int partial = chunk < BW_PAGE_SIZE;
        int rc;
        ops.mode = 0;           /* MTD_OPS_PLACE_OOB, mtd_read default */
        ops.pad_04 = 0;
        ops.len = BW_PAGE_SIZE; /* the driver always reads whole ECC pages */
        ops.retlen = 0;
        ops.ooblen = 0;
        ops.oobretlen = 0;
        ops.ooboffs = 0;
        ops.pad_2c = 0;
        ops.datbuf = partial ? tail : out + done;
        ops.oobbuf = 0;
        rc = (int)bw_ub_call((uintptr_t)fn, (uintptr_t)bw_mtd,
                             (uint64_t)(offset + done), (uintptr_t)&ops,
                             0, 0, 0, &bw_gd_ptr);
        if ((rc < 0 && rc != -117) || ops.retlen != BW_PAGE_SIZE) return -1;
        if (partial) {
            size_t i;
            for (i = 0; i < chunk; i++) out[done + i] = tail[i];
            done = len;
        } else {
            done += BW_PAGE_SIZE;
        }
    }
    return 0;
}
/* `offset` is a byte offset, matching flash.c and the erase/write callbacks.
 * U-Boot's mtd_block_isbad(struct mtd_info *, loff_t ofs) also takes a byte
 * offset, so it is forwarded unchanged. The old code multiplied by the erase
 * size, which made every SG350H block above block 0 look bad during preflight. */
static int bw_f7005_is_bad(void *context, uint32_t offset) {
    uint64_t fn;
    int rc;
    (void)context;
    if (!bw_mtd || offset >= BW_FLASH_SIZE || (offset & (BW_ERASE_SIZE - 1u)))
        return -1;
    fn = *(volatile uint64_t *)((uintptr_t)bw_mtd + BW_MTD_BLOCK_BAD);
    if (fn < bw_ub_win_start || fn >= bw_ub_win_end) return -1;
    rc = (int)bw_ub_call((uintptr_t)fn, (uintptr_t)bw_mtd,
                         (uint64_t)offset, 0, 0, 0, 0, &bw_gd_ptr);
    return rc < 0 ? -1 : (rc ? 1 : 0);
}
#if BW_VENDOR_WRITE_ENABLE
/* /api/reboot on the F7005.  The read-only attach keeps bw_no_reboot; only the
 * write build (the one that can actually change flash) unlocks a real reset. */
static int bw_f7005_reboot(void *context) {
    (void)context;
    /* The external GPY211C has no hard reset line. Leaving it in an active
     * SGMII/2500BASE-X state across a hot PSCI reset can wedge the link, so
     * halt the vendor MAC and hand the LED/PHY registers back first. */
    if (bw_eth && bw_eth->state) {
        uint64_t fn = (uint64_t)(uintptr_t)bw_eth->halt;
        if (fn >= bw_ub_win_start && fn < bw_ub_win_end)
            bw_ub_call((uintptr_t)fn, (uintptr_t)bw_eth, 0, 0, 0, 0, 0,
                       &bw_gd_ptr);
        bw_eth->state = 0;
    }
    bw_led_shutdown();
    bw_log_text("[bootweb] resetting via PSCI SYSTEM_RESET\r\n");
    __asm__ volatile("dsb sy; isb" ::: "memory");
    bw_psci_system_reset();
    bw_log_text("[bootweb] PSCI reset returned\r\n");
    return -1;
}
#endif
#if BW_F7005_WRITE_TEST || BW_VENDOR_WRITE_ENABLE
/* Write entries from the same DRAM dump: _erase@0x70, _write_oob@0xa0.
 * _read/_write (0x80/0x88) are NULL for SPI NAND, so every page goes through
 * the oob path and the controller generates ECC. */
#define BW_MTD_ERASE      0x70u
#define BW_MTD_WRITE_OOB  0xa0u
typedef int (*bw_write_oob_fn)(void *mtd, uint64_t to, struct bw_oob_ops *ops);

static int bw_f7005_erase_block(uint32_t block) {
    struct bw_ub_erase_info instr = {0};
    uint64_t fn = *(volatile uint64_t *)((uintptr_t)bw_mtd + BW_MTD_ERASE);
    if (fn < bw_ub_win_start || fn >= bw_ub_win_end) return -1;
    instr.mtd = bw_mtd;
    instr.addr = block;
    instr.len = BW_ERASE_SIZE;
    return (int)bw_ub_call((uintptr_t)fn, (uintptr_t)bw_mtd, (uintptr_t)&instr,
                           0, 0, 0, 0, &bw_gd_ptr) == 0 ? 0 : -1;
}
static int bw_f7005_write_page(uint32_t offset, const void *page) {
    struct bw_oob_ops ops = {0};
    uint64_t fn = *(volatile uint64_t *)((uintptr_t)bw_mtd + BW_MTD_WRITE_OOB);
    int rc;
    if (fn < bw_ub_win_start || fn >= bw_ub_win_end) return -1;
    ops.mode = 0; /* MTD_OPS_PLACE_OOB, data page with generated ECC */
    ops.len = BW_PAGE_SIZE;
    ops.datbuf = (uint8_t *)page;
    rc = (int)bw_ub_call((uintptr_t)fn, (uintptr_t)bw_mtd, (uint64_t)offset,
                         (uintptr_t)&ops, 0, 0, 0, &bw_gd_ptr);
    return rc == 0 && ops.retlen == BW_PAGE_SIZE ? 0 : -1;
}
#if BW_F7005_WRITE_TEST
/* The single-block test only touches a block that is already erased, so losing
 * power mid-test cannot destroy data. */
#define BW_WTEST_START    0xb00000u  /* kernel window; only an erased block is chosen */
#define BW_WTEST_END      0xf00000u
static int bw_all_ff(const uint8_t *p, size_t n) {    while (n--) if (*p++ != 0xff) return 0;
    return 1;
}
static int bw_same_bytes(const uint8_t *a, const uint8_t *b, size_t n) {
    while (n--) if (*a++ != *b++) return 0;
    return 1;
}
static int bw_f7005_write_test(void) {
    static uint8_t page[BW_PAGE_SIZE] __attribute__((aligned(64)));
    uint32_t blk, chosen = 0, crc;
    unsigned pg, i;
    int rc = 0;
    bw_log_text("[bootweb] wtest: flags=0x");
    bw_log_hex(*(volatile uint32_t *)((uintptr_t)bw_mtd + 4u), 8);
    bw_log_text(" erase=0x");
    bw_log_hex(*(volatile uint64_t *)((uintptr_t)bw_mtd + BW_MTD_ERASE), 16);
    bw_log_text(" w_oob=0x");
    bw_log_hex(*(volatile uint64_t *)((uintptr_t)bw_mtd + BW_MTD_WRITE_OOB), 16);
    bw_log_text("\r\n");
    for (blk = BW_WTEST_START; blk < BW_WTEST_END; blk += BW_ERASE_SIZE) {
        if (bw_f7005_is_bad(0, blk) != 0) continue;
        if (bw_f7005_read(0, blk, bw_scratch, BW_ERASE_SIZE)) continue;
        if (!bw_all_ff(bw_scratch, BW_ERASE_SIZE)) continue;
        chosen = blk;
        break;
    }
    if (!chosen) {
        bw_log_text("[bootweb] wtest: no erased block in 0xb00000..0xf00000\r\n");
        return -1;
    }
    bw_log_text("[bootweb] wtest: block=0x");
    bw_log_hex(chosen, 8);
    bw_log_text("\r\n");
    if (bw_f7005_erase_block(chosen)) {
        bw_log_text("[bootweb] wtest: erase FAILED\r\n");
        return -1;
    }
    if (bw_f7005_read(0, chosen, bw_scratch, BW_ERASE_SIZE) ||
        !bw_all_ff(bw_scratch, BW_ERASE_SIZE)) {
        bw_log_text("[bootweb] wtest: erase verify FAILED\r\n");
        return -1;
    }
    bw_log_text("[bootweb] wtest: erase ok (all-ff)\r\n");
    for (pg = 0; pg < BW_ERASE_SIZE / BW_PAGE_SIZE; pg++)
        for (i = 0; i < BW_PAGE_SIZE; i++)
            bw_scratch[pg * BW_PAGE_SIZE + i] = (uint8_t)(0x5a ^ (uint8_t)i ^ (uint8_t)(pg * 7));
    crc = bw_crc32(bw_scratch, BW_ERASE_SIZE);
    for (pg = 0; pg < BW_ERASE_SIZE / BW_PAGE_SIZE; pg++) {
        if (bw_f7005_write_page(chosen + pg * BW_PAGE_SIZE, bw_scratch + pg * BW_PAGE_SIZE)) {
            bw_log_text("[bootweb] wtest: write FAILED at page ");
            bw_log_hex(pg, 2);
            bw_log_text("\r\n");
            rc = -1;
            break;
        }
    }
    if (rc == 0) {
        for (pg = 0; pg < BW_ERASE_SIZE / BW_PAGE_SIZE; pg++) {
            if (bw_f7005_read(0, chosen + pg * BW_PAGE_SIZE, page, BW_PAGE_SIZE) ||
                !bw_same_bytes(page, bw_scratch + pg * BW_PAGE_SIZE, BW_PAGE_SIZE)) {
                bw_log_text("[bootweb] wtest: verify FAILED at page ");
                bw_log_hex(pg, 2);
                bw_log_text("\r\n");
                rc = -1;
                break;
            }
        }
    }
    if (rc == 0) {
        bw_log_text("[bootweb] wtest: write+verify ok crc=0x");
        bw_log_hex(crc, 8);
        bw_log_text("\r\n");
    }
    if (bw_f7005_erase_block(chosen) ||
        bw_f7005_read(0, chosen, bw_scratch, BW_ERASE_SIZE) ||
        !bw_all_ff(bw_scratch, BW_ERASE_SIZE)) {
        bw_log_text("[bootweb] wtest: cleanup FAILED\r\n");
        return -1;
    }
    bw_log_text("[bootweb] wtest: cleanup ok, block erased again\r\n");
    return rc;
}
#endif /* BW_F7005_WRITE_TEST */
#endif /* WRITE_TEST || VENDOR_WRITE */
static int bw_f7005_read_test(void) {
    uint64_t fn = *(volatile uint64_t *)((uintptr_t)bw_mtd + BW_MTD_READ_OOB);
    uint64_t bad = *(volatile uint64_t *)((uintptr_t)bw_mtd + BW_MTD_BLOCK_BAD);
    int rc;
    bw_log_text("[bootweb] idx=");
    bw_log_hex(*(volatile uint32_t *)((uintptr_t)bw_mtd + BW_MTD_INDEX), 2);
    bw_log_text(" read_oob=0x"); bw_log_hex(fn, 16);
    bw_log_text(" isbad=0x"); bw_log_hex(bad, 16);
    bw_log_text("\r\n");
    rc = bw_f7005_read(0, 0, bw_scratch, BW_PAGE_SIZE);
    bw_log_text("[bootweb] rd rc=");
    bw_log_hex((uint32_t)rc, 8);
    bw_log_text(" bad0=");
    bw_log_hex((uint32_t)bw_f7005_is_bad(0, 0), 2);
    bw_log_text(" crc=");
    bw_log_hex(bw_crc32(bw_scratch, BW_PAGE_SIZE), 8);
    bw_log_text(" b0=");
    bw_log_hex(*(volatile uint64_t *)bw_scratch, 16);
    bw_log_text("\r\n");
    return rc;
}
static int bw_mtd_candidate(uintptr_t p) {
    const struct bw_ub_mtd *m = (const struct bw_ub_mtd *)p;
    if (p & 7u) return 0;
    return m->size == BW_FLASH_SIZE && m->erasesize == BW_ERASE_SIZE &&
           m->writesize == BW_PAGE_SIZE && m->oobsize == BW_MTD_OOB_SIZE;
}
static int bw_discover_mtd(void) {
    uintptr_t p, str;
    unsigned found = 0, refs = 0;
#ifdef BW_UB_DERIVE_BASE
    /* U-Boot globals (including struct mtd_info) live inside the relocated
     * image, so probe ±64 MiB around it instead of sweeping all 1 GiB. */
    {
        uintptr_t center = bw_ub_base + bw_ub_delta;
        bw_scan_start = center > 0x4000000u ? center - 0x4000000u : BW_DRAM_START;
        bw_scan_end = center + 0x4000000u < BW_DRAM_END ? center + 0x4000000u : BW_DRAM_END;
    }
#else
    bw_scan_start = bw_ub_win_start;
    bw_scan_end = bw_ub_win_end;
#endif
    bw_log_text("[bootweb] scan 0x");
    bw_log_hex(bw_scan_start, 8);
    bw_log_text("-0x");
    bw_log_hex(bw_scan_end, 8);
    bw_log_text("\r\n");
    str = bw_find_text(bw_scan_start, bw_scan_end);
    bw_log_text("[bootweb] name-str=0x");
    bw_log_hex(str, 16);
    bw_log_text("\r\n");
    if (str) refs = bw_find_refs(bw_scan_start, bw_scan_end, str);
    bw_log_text("[bootweb] refs=");
    bw_log_hex(refs, 2);
    bw_log_text("\r\n");
    for (p = bw_scan_start; p + BW_DUMP_BYTES < bw_scan_end; p += 8) {
        if (!bw_mtd_candidate(p)) continue;
        /* Prefer index 0: that is the instance behind nand_info[0]. */
        if (!bw_mtd || *(volatile uint32_t *)(p + BW_MTD_INDEX) == 0)
            bw_mtd = (struct bw_ub_mtd *)p;
        bw_dump_fields(p);
        if (++found >= BW_DISCOVER_MAX) break;
    }
    bw_log_text("[bootweb] mtd candidates=");
    bw_log_hex(found, 2);
    bw_log_text("\r\n");
    if (bw_mtd) bw_f7005_read_test();
    return (found || refs) ? 0 : -1;
}

#if BW_VENDOR_WRITE_ENABLE
/* ---- measured write/reset callbacks (kernel+root spans) ---- */
static int bw_write_in_window(uint32_t offset, uint32_t length) {
    uint64_t end = (uint64_t)offset + length;
    if (offset >= BW_WRITE_START && end <= BW_WRITE_END) return 1;
    if (offset >= BW_ROOT_START && end <= BW_ROOT_END) return 1;
    return 0;
}
/* F7005 has no linked write symbols: these wrap the self-discovered erase and
 * _write_oob entries, still bounded by the same window checks. */
static int bw_f7005_erase_checked(void *context, uint32_t block) {
    (void)context;
    if (!bw_mtd || (block & (BW_ERASE_SIZE - 1u)) || block >= BW_FLASH_SIZE) return -1;
    if (!bw_write_in_window(block, BW_ERASE_SIZE)) return -1;
    return bw_f7005_erase_block(block);
}
static int bw_f7005_write_checked(void *context, uint32_t offset, const void *page) {
    (void)context;
    if (!bw_mtd || (offset & (BW_PAGE_SIZE - 1u))) return -1;
    if (!bw_write_in_window(offset, BW_PAGE_SIZE)) return -1;
    return bw_f7005_write_page(offset, page);
}
/* Self-update callbacks: the exact bootweb slot, nothing else. */
static int bw_self_range(uint32_t offset, uint32_t length) {
    uint64_t end = (uint64_t)offset + length;
    return offset >= BW_SELF_OFFSET && end <= BW_SELF_OFFSET + BW_SELF_SIZE;
}
static int bw_self_erase_checked(void *context, uint32_t block) {
    (void)context;
    if (!bw_mtd || (block & (BW_ERASE_SIZE - 1u)) || !bw_self_range(block, BW_ERASE_SIZE)) return -1;
    return bw_f7005_erase_block(block);
}
static int bw_self_write_checked(void *context, uint32_t offset, const void *page) {
    (void)context;
    if (!bw_mtd || (offset & (BW_PAGE_SIZE - 1u)) || !bw_self_range(offset, BW_PAGE_SIZE)) return -1;
    return bw_f7005_write_page(offset, page);
}
#endif

/* ---- Ethernet: measured driver callbacks, RAM-only RX hook for one recv ---- */
/* Entered only through bw_rx_hook_entry, which preserves U-Boot's x18. */
void bw_rx_hook_c(void *address, int length) {
#if BW_VENDOR_DEBUG
    static int rxlog;
#endif
    uint8_t copy[BW_MAX_FRAME];
    if (length < 14 || (unsigned)length > BW_MAX_FRAME) return;
#if BW_VENDOR_DEBUG
    if (rxlog < 6) {
        const uint8_t *p = (const uint8_t *)address;
        rxlog++;
        bw_log_text("[bootweb] rxframe len=0x");
        bw_log_hex((uint64_t)(unsigned)length, 4);
        bw_log_text(" src=");
        bw_log_hex(p[6], 2); bw_log_text(":"); bw_log_hex(p[7], 2); bw_log_text(":");
        bw_log_hex(p[8], 2); bw_log_text(":"); bw_log_hex(p[9], 2); bw_log_text(":");
        bw_log_hex(p[10], 2); bw_log_text(":"); bw_log_hex(p[11], 2);
        bw_log_text(" sink=");
        bw_log_hex(bw_rx.receive ? 1u : 0u, 1);
        bw_log_text("\r\n");
    }
#endif
    bw_copy_bytes(copy, address, (size_t)length); /* copy before DMA buffer reuse */
    if (bw_rx.receive) bw_rx.receive(bw_rx.context, copy, (size_t)length);
}
/* The vendor recv() hands each received frame to an optional callback that is
 * loaded from a page-relative 8-byte slot, with a compiled-in default:
 *   adrp Xn, page
 *   ldr  Xt, [Xn, #imm]    ; the hook, NULL on a cold boot
 *   cbnz Xt, 1f
 *   ...  bl <default handler>
 *   b    2f
 * 1: ldr  Xt, [Xn, #imm]
 *   ...  blr Xt             ; X0 = frame, W1 = length & 0x3ff
 * 2:
 *
 * Disassembled on this F7005MV3 U-Boot (2026-11-26, recv=0x9f6cadb4): the real
 * slot is page 0x9f76a000 + 0xa60 = 0x9f76aa60. An earlier version matched the
 * first `ldr Xt,[Xn,#0xe0]` in the same function, which is an unrelated pointer
 * read, so the patch never reached the RX path: every frame went to the default
 * handler, rxframe never fired and poll returned 0 forever.
 *
 * Locate the slot structurally, not by a fixed offset: the ldr must be followed
 * by `cbnz Xt` and, within the next 16 instructions, by `blr Xt`; then resolve
 * the matching adrp and use the ldr's own immediate. */
static uintptr_t bw_eth_scan_hook_slot(void) {
    const uint32_t *p = (const uint32_t *)(uintptr_t)bw_eth->recv;
    uintptr_t base = (uintptr_t)bw_eth->recv;
    int i, j, k;
    for (i = 0; i + 20 < (int)(0x8000u / 4u); i++) {
        uint32_t ins = p[i];
        unsigned rn, rt;
        int blr = 0;
        if ((ins & 0xFFC00000u) != 0xF9400000u) continue; /* ldr Xt,[Xn,#imm12] */
        rn = (ins >> 5) & 0x1Fu;
        rt = ins & 0x1Fu;
        if ((p[i + 1] & 0xFF000000u) != 0xB5000000u) continue; /* cbnz Xt */
        if ((p[i + 1] & 0x1Fu) != rt) continue;
        for (k = 2; k <= 16; k++)
            if ((p[i + k] & 0xFFFFFC1Fu) == 0xD63F0000u &&
                ((p[i + k] >> 5) & 0x1Fu) == rt) { blr = 1; break; }
        if (!blr) continue;
        for (j = 1; j <= 8 && i - j >= 0; j++) {
            uint32_t a = p[i - j];
            int64_t imm, off;
            uintptr_t apc, page;
            if ((a & 0x9F000000u) != 0x90000000u) continue; /* adrp Xd,page */
            if ((a & 0x1Fu) != rn) continue;
            imm = ((int64_t)((a >> 5) & 0x7FFFFu) << 2) | ((a >> 29) & 3u);
            if (imm & (1 << 20)) imm -= (1 << 21);
            off = imm << 12;
            apc = base + (uintptr_t)(i - j) * 4u;
            page = (apc & ~0xFFFull) + (uintptr_t)off;
            return page + (uintptr_t)(((ins >> 10) & 0xFFFu) * 8u);
        }
    }
    return (uintptr_t)bw_eth->recv + BW_ETH_HOOK_FROM_RECV;
}
#ifdef BW_G7716
/* G7716 U-Boot 2021.01 (2025-11-06) loads the RX handler from a global at
 * [x25,#0x5f0]; x25 is set by an adrp in recv's prologue. Derive the slot from
 * the live recv address instead of using a fixed image offset. Verified on
 * hardware: recv=0xbf6db9e0 -> slot=0xbf76b5f0, value 0 before install. */
static uintptr_t bw_eth_g7716_hook(uintptr_t recv) {
    const uint32_t *p = (const uint32_t *)recv;
    unsigned i;
    for (i = 0; i < 0x20; i++) {
        uint32_t insn = p[i];
        if ((insn & 0x9F000000u) == 0x90000000u && (insn & 0x1Fu) == 25u) {
            uint64_t immlo = (insn >> 29) & 3u;
            uint64_t immhi = (insn >> 5) & 0x7FFFFu;
            uint64_t imm = (immhi << 2) | immlo;
            uintptr_t page = ((recv + (uintptr_t)i * 4u) & ~(uintptr_t)0xFFFu) +
                             (uintptr_t)(imm << 12);
            return page + 0x5F0u;
        }
    }
    return 0;
}
#endif
static uintptr_t bw_eth_hook_slot(void) {
#ifdef BW_G7716
    uintptr_t slot = bw_eth_g7716_hook((uintptr_t)bw_eth->recv);
    if (slot) return slot;
#endif
    return bw_eth_scan_hook_slot();
}
static int bw_eth_init(void) {
    /* The vendor image exposes no eth_current symbol, so locate the unique
     * eth0 eth_device by name and require all four driver callbacks to point
     * into the relocated U-Boot. Measured 2026-11-17: state=1 (halted by the
     * preceding tftpboot), mac@0x14=00:29:47:00:00:32 (matches env ethaddr). */
    uintptr_t p;
    struct bw_ub_eth_dev *dev = 0;
    for (p = bw_scan_start; p + 0x60u < bw_scan_end; p += 8) {
        struct bw_ub_eth_dev *d = (struct bw_ub_eth_dev *)p;
        if (d->name[0] != 'e' || d->name[1] != 't' || d->name[2] != 'h' ||
            d->name[3] != '0' || d->name[4] != 0) continue;
        if (!bw_ptr_in_uboot((uintptr_t)d->init) || !bw_ptr_in_uboot((uintptr_t)d->send) ||
            !bw_ptr_in_uboot((uintptr_t)d->recv) || !bw_ptr_in_uboot((uintptr_t)d->halt))
            continue;
        dev = d;
        break;
    }
    if (!dev) return -1;
    bw_eth = dev;
    bw_copy_bytes(bw_mac, dev->mac, sizeof(bw_mac));
    return 0;
}
static int bw_eth_start(void *context) {
    (void)context;
    if (!bw_eth) return -1;
    void *bd;
    int rc;
#if BW_VENDOR_DEBUG
    bw_log_text("[bootweb] ethstate=0x");
    bw_log_hex((uint64_t)(uint32_t)bw_eth->state, 8);
    bw_log_text(" dev=0x");
    bw_log_hex((uint64_t)(uintptr_t)bw_eth, 16);
    bw_log_text("\r\n");
#endif
    /* tftpboot ends with eth_halt(), so the MAC is passive (state 1) even
     * though the device is fully initialised. Re-enter init() exactly as
     * U-Boot does for a second network command after that halt: the driver's
     * one-shot board-init flag is still set, so it only re-enables each
     * MAC/port (verified on this board with ping). Then mark the device
     * ACTIVE (state 2) so later calls skip the redundant init. */
    if (bw_eth->state == 2) return 0;
    bd = *(void **)bw_gd_ptr; /* gd->bd, the slot eth_init() passes */
    rc = bw_ub_call((uintptr_t)bw_eth->init, (uintptr_t)bw_eth, (uintptr_t)bd,
                    0, 0, 0, 0, &bw_gd_ptr);
#if BW_VENDOR_DEBUG
    bw_log_text("[bootweb] ethinit rc=0x");
    bw_log_hex((uint64_t)(uint32_t)rc, 8);
    bw_log_text("\r\n");
#endif
    if (rc < 0) {
        bw_log_text("[bootweb] eth-start init failed\r\n");
        return -1;
    }
    bw_eth->state = 2;
    return 0;
}
static int bw_eth_send_frame(void *context, const void *frame, size_t length) {
    (void)context;
    if (!bw_eth || length < 14 || length > BW_MAX_FRAME) return -1;
    return bw_ub_call((uintptr_t)bw_eth->send, (uintptr_t)bw_eth, (uintptr_t)frame,
                      (uintptr_t)length, 0, 0, 0, &bw_gd_ptr) < 0 ? -1 : 0;
}
static int bw_eth_poll_frames(void *context, void (*receive)(void *, const void *, size_t), void *rx_context) {
#if BW_VENDOR_DEBUG
    static int rxhook_logged;
    static int poll_logged;
#endif
    uintptr_t *hook;
    uintptr_t saved;
    int rc;
    (void)context;
    if (!bw_eth || !receive) return -1;
    hook = (uintptr_t *)bw_eth_hook_slot();
    saved = *hook;
#if BW_VENDOR_DEBUG
    if (!rxhook_logged) {
        rxhook_logged = 1;
        bw_log_text("[bootweb] rxhook recv=0x");
        bw_log_hex((uint64_t)(uintptr_t)bw_eth->recv, 16);
        bw_log_text(" slot=0x");
        bw_log_hex((uint64_t)(uintptr_t)hook, 16);
        bw_log_text(" val=0x");
        bw_log_hex((uint64_t)saved, 16);
        bw_log_text("\r\n");
    }
#endif
    if (saved) return -1; /* another owner is installed: never clobber it */
    bw_rx.receive = receive;
    bw_rx.context = rx_context;
    *hook = (uintptr_t)bw_rx_hook_entry;
    rc = bw_ub_call((uintptr_t)bw_eth->recv, (uintptr_t)bw_eth, 0, 0, 0, 0, 0,
                    &bw_gd_ptr);
    *hook = saved; /* restore immediately, even if recv failed */
#if BW_VENDOR_DEBUG
    if (poll_logged < 8) {
        poll_logged++;
        bw_log_text("[bootweb] poll rc=0x");
        bw_log_hex((uint64_t)(uint32_t)rc, 8);
        bw_log_text("\r\n");
    }
#endif
    return rc < 0 ? -1 : 0;
}
static uint32_t bw_random32(void *context) {
    uint64_t now;
    uint32_t x;
    (void)context;
    now = bw_cntvct();
    x = bw_random_state ^ (uint32_t)now ^ (uint32_t)(now >> 32) ^ 0x9e3779b9u;
    x ^= x << 13; x ^= x >> 17; x ^= x << 5;
    bw_random_state = x;
    return x;
}

/* D4 per-boot random token: this board has no measured hardware RNG yet, so the
 * value mixes CNTVCT samples, the MAC and the reloc offset and is deliberately
 * labelled non-cryptographic (lab strength only, never for production). It is
 * regenerated on every boot and is never persisted to flash/env. */
static void bw_make_token(char out[65]) {
    uint8_t seed[64];
    uint32_t i;
    for (i = 0; i < 5; i++) {
        uint32_t spin;
        uint64_t v = bw_cntvct();
        for (spin = 0; spin < (i + 1u) * 97u; spin++) __asm__ volatile("nop");
        v ^= bw_cntvct() << 7;
        seed[i * 8 + 0] = (uint8_t)(v >> 0);
        seed[i * 8 + 1] = (uint8_t)(v >> 8);
        seed[i * 8 + 2] = (uint8_t)(v >> 16);
        seed[i * 8 + 3] = (uint8_t)(v >> 24);
        seed[i * 8 + 4] = (uint8_t)(v >> 32);
        seed[i * 8 + 5] = (uint8_t)(v >> 40);
        seed[i * 8 + 6] = (uint8_t)(v >> 48);
        seed[i * 8 + 7] = (uint8_t)(v >> 56);
    }
    bw_copy_bytes(seed + 40, bw_mac, sizeof(bw_mac));
    seed[46] = (uint8_t)(bw_ub_delta >> 8);
    seed[47] = (uint8_t)bw_ub_delta;
    bw_sha256(seed, sizeof(seed), out);
}

/* Locked placeholders until the measured read path is installed below. */
static int bw_no_bad(void *context, uint32_t block) { (void)context; (void)block; return -1; }
static int bw_no_read(void *context, uint32_t offset, void *dst, size_t length) {
    (void)context; (void)offset; (void)dst; (void)length; return -1;
}
/* Mutating callbacks: ALWAYS -1, no profile or argument can unlock them. */
static int bw_no_erase(void *context, uint32_t block) { (void)context; (void)block; return -1; }
static int bw_no_write_page(void *context, uint32_t offset, const void *page) {
    (void)context; (void)offset; (void)page; return -1;
}
static int bw_no_verify_boot(void *context, const void *stage2, size_t length) {
    (void)context; (void)stage2; (void)length; return -1;
}
static void bw_progress(void *context, const char *phase, uint32_t done, uint32_t total) {
    (void)context; (void)done; (void)total;
    bw_log_text("[bootweb] "); bw_log_text(phase ? phase : "?"); bw_log_text("\r\n");
}

static int bw_no_listen(void *context, uint32_t ipv4, uint16_t port) {
    (void)context; (void)ipv4; (void)port; return -1;
}
static int bw_no_accept(void *context) { (void)context; return -1; }
static int bw_no_recv(void *context, int stream, void *dst, size_t length, uint32_t timeout_ms) {
    (void)context; (void)stream; (void)dst; (void)length; (void)timeout_ms; return -1;
}
static int bw_no_send(void *context, int stream, const void *src, size_t length) {
    (void)context; (void)stream; (void)src; (void)length; return -1;
}
static void bw_no_close(void *context, int stream) { (void)context; (void)stream; }
static void bw_no_poll(void *context) { (void)context; }
static int bw_no_reboot(void *context) { (void)context; return -1; }
static int bw_no_stop(void *context) { (void)context; return 0; }
#endif

/* Read-only bring-up: relocates U-Boot symbols, opens the NAND read path and
 * publishes the installed stage2 hash. Safe to run on a normal boot so the
 * entry gate can inspect the env block without starting the network stack. */
int bw_vendor_probe(struct bw_platform *p) {
#if !BW_VENDOR_RAM_ENABLE
    (void)p;
    return -1; /* hard stop: default build never starts the service */
#else
    if (!p) return -1;
    /* Keep every mutating and unverified path locked until reads are proven. */
    p->nand.context = p;
    p->nand.capabilities = 0; /* every write/backup gate stays locked */
    p->nand.is_bad = bw_no_bad;
    p->nand.read = bw_no_read;
    p->nand.erase = bw_no_erase;
    p->nand.write_page = bw_no_write_page;
    p->nand.verify_boot = bw_no_verify_boot;
    p->nand.watchdog = 0; /* leave U-Boot's watchdog configuration alone */
    p->nand.progress = bw_progress;
    p->context = p;
    p->upload = 0;
    p->upload_capacity = 0;
    p->scratch = bw_scratch;
    p->scratch_capacity = sizeof(bw_scratch);
    p->token[0] = 0;
    p->layout = BW_LAYOUT_ID;
    p->listen = bw_no_listen;
    p->accept = bw_no_accept;
    p->recv = bw_no_recv;
    p->send = bw_no_send;
    p->close = bw_no_close;
    p->poll = bw_no_poll;
    p->milliseconds = bw_milliseconds;
    p->reboot = bw_no_reboot;
    p->stop_requested = bw_no_stop;
#if BW_VENDOR_WRITE_ENABLE
    bw_progress(p, "attach-gate-open (kernel+root writes need token+confirm)", 0, 0);
#else
    bw_progress(p, "attach-gate-open (write/erase/reset locked)", 0, 0);
#endif

    if (bw_ub_init()) {
        bw_progress(p, "attach-rejected: U-Boot reloc ABI mismatch", 0, 0);
        return -1;
    }
    bw_log_text("[bootweb] uboot reloc off=0x");
    bw_log_hex(bw_ub_delta, 8);
    bw_log_text(" addr=0x");
    bw_log_hex(bw_ub_base + bw_ub_delta, 8);
    bw_log_text("\r\n");

    /* Self-discovery route: the vendor image yields no symbol addresses, so
     * locate struct mtd_info by geometry and use its own read_oob/isbad
     * callbacks. Writes stay locked (capabilities=0, erase/write_page are the
     * bw_no_* stubs), and the 120 MiB upload buffer serves the DTB probe and
     * the in-RAM package task. */
    if (bw_discover_mtd()) {
        bw_progress(p, "discover-rejected: mtd_info not found in DRAM", 0, 0);
        return -1;
    }
#if BW_F7005_WRITE_TEST
    (void)bw_f7005_write_test();
#endif
    p->nand.read = bw_f7005_read;
    p->nand.is_bad = bw_f7005_is_bad;
    p->upload = bw_upload;
    p->upload_capacity = sizeof(bw_upload);
    /* RAM trials: U-Boot `bootm 0x88000000` boots the uploaded FIT. The window
     * is below this image and above the kernel's usual load address, so a
     * normal boot can clear it and then load the stock kernel as usual. */
    p->ramboot = (void *)(uintptr_t)BW_RAMBOOT_ADDR;
    p->ramboot_capacity = BW_RAMBOOT_MAX;
    bw_log_text("[bootweb] ramboot staging 0x88000000-0x8e000000\r\n");
#if BW_VENDOR_WRITE_ENABLE
    p->nand.capabilities = BW_WRITE_CAPS;
    p->nand.erase = bw_f7005_erase_checked;
    p->nand.write_page = bw_f7005_write_checked;
    p->self_offset = BW_SELF_OFFSET;
    p->self_size = BW_SELF_SIZE;
    p->self_erase = bw_self_erase_checked;
    p->self_write = bw_self_write_checked;
    p->reboot = bw_f7005_reboot;
    bw_progress(p, "attach-readwrite: kernel+root install unlocked", 0, 0);
#else
    bw_progress(p, "attach-readonly: mtd discovered, writes locked", 0, 0);
#endif
    return 0;
#endif
}

int bw_vendor_net(struct bw_platform *p) {
#if !BW_VENDOR_RAM_ENABLE
    (void)p;
    return -1;
#else
    uint32_t i;
    extern int bw_attach_error;
    if (!p) return -1;
    bw_attach_error = 0;
    if (bw_eth_init()) {
        bw_attach_error = 5;
        bw_progress(p, "attach-rejected: eth0 ABI unavailable", 0, 0);
        return -1;
    }
    bw_log_text("[bootweb] eth0 mac=");
    for (i = 0; i < sizeof(bw_mac); i++) {
        bw_log_hex(bw_mac[i], 2);
        if (i + 1u < sizeof(bw_mac)) bw_uart_putc(':');
    }
    bw_log_text("\r\n");

    bw_eth_ops.context = 0;
    bw_copy_bytes(bw_eth_ops.mac, bw_mac, sizeof(bw_mac));
    bw_eth_ops.start = bw_eth_start;
    bw_eth_ops.send_frame = bw_eth_send_frame;
    bw_eth_ops.poll_frames = bw_eth_poll_frames;
    bw_eth_ops.milliseconds = bw_milliseconds;
    bw_eth_ops.random32 = bw_random32;
    bw_eth_ops.watchdog = 0;
    if (bw_lwip_bind(p, &bw_eth_ops)) {
        bw_attach_error = 4;
        bw_progress(p, "attach-rejected: lwIP bind failed", 0, 0);
        return -1;
    }
    if (bw_eth_start(0)) {
        bw_attach_error = 3;
        bw_progress(p, "attach-rejected: eth start failed", 0, 0);
        return -1;
    }
    bw_make_token(p->token);
    bw_log_text("[bootweb] token=");
    bw_log_text(p->token);
    bw_log_text("\r\n");
#if BW_VENDOR_WRITE_ENABLE
    bw_progress(p, "attach-write-net-ready (root+kernel+dtb+env)", 0, 0);
#else
    bw_progress(p, "attach-readonly-net-ready", 0, 0);
#endif
    return 0;
#endif
}

int bw_vendor_attach(struct bw_platform *p, int argc, char *const argv[]) {
    (void)argc;
    (void)argv;
    if (p) p->token[0] = 0;
    if (bw_vendor_probe(p)) return -1;
    return bw_vendor_net(p);
}
