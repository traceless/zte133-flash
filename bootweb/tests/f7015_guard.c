/* SPDX-License-Identifier: GPL-2.0-only */
#include "../adapter/f7015_write.h"
#define CHECK(x) do { if (!(x)) return __LINE__; } while (0)
int main(void) {
    const uint64_t base=0x9f6a7000, read=0x9f6f4ca4, bad=0x9f6f423c;
    /* Synthetic write addresses only. No callback is invoked. */
    CHECK(bw_f7015_callbacks(base,0,read,bad,base+4,base+8));
    CHECK(!bw_f7015_callbacks(base,1,read,bad,base+4,base+8));
    CHECK(!bw_f7015_callbacks(base,0,read+4,bad,base+4,base+8));
    CHECK(!bw_f7015_callbacks(base,0,read,bad,0,base+8));
    CHECK(!bw_f7015_callbacks(base,0,read,bad,base+4,base+4));
    CHECK(!bw_f7015_callbacks(base,0,read,bad,base+4,base+9));
    CHECK(!bw_f7015_callbacks(base,0,read,bad,read,base+8));
    CHECK(!bw_f7015_callbacks(base,0,read,bad,base+4,base+0x200000));
    for (uint32_t i=0;i<0x10000000;i+=2048) {
        int expected=i>=0x1700000 && i<0xff00000;
        CHECK(bw_f7015_window(i,2048)==expected);
        if (!(i%131072)) CHECK(bw_f7015_window(i,131072)==expected);
    }
    CHECK(!bw_f7015_window(0x26fffff,2));
    CHECK(!bw_f7015_window(0x1700000,0));
    CHECK(!bw_f7015_window(UINT32_MAX-4,8));
    return 0;
}
