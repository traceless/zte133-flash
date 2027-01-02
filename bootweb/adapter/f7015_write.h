/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef BW_F7015_WRITE_H
#define BW_F7015_WRITE_H
#include <stdint.h>

/* Independent of the package layout: never allow a single driver operation
 * to straddle the kernel/UBI boundary or reach OEM/BBT data. */
static inline int bw_f7015_window(uint32_t off, uint32_t bytes) {
    uint64_t end = (uint64_t)off + bytes;
    return bytes && ((off >= 0x1700000u && end <= 0x2700000u) ||
                     (off >= 0x2700000u && end <= 0xff00000u));
}

/* N19 read callbacks observed on the test board. Pointer plausibility does
 * not prove erase/write ABI compatibility. Keep this build opt-in. */
static inline int bw_f7015_callbacks(uint64_t base, uint32_t index, uint64_t read,
                                     uint64_t bad, uint64_t erase, uint64_t write) {
    return base == 0x9f6a7000ull && index == 0 &&
           read == base + 0x4dca4 && bad == base + 0x4d23c &&
           erase >= base && erase < base + 0x200000 &&
           write >= base && write < base + 0x200000 &&
           !((erase | write) & 3) && erase != write && erase != read &&
           erase != bad && write != read && write != bad;
}
#endif
