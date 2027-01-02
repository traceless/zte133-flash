/* SPDX-License-Identifier: GPL-2.0-only */
#include "platform.h"
extern unsigned char __bss_start[],__bss_end[];
/* Lives in .data (a non-zero initialiser keeps it out of BSS), so the wipe
 * below cannot clear the value captured on the first instructions. */
uintptr_t bw_entry_x18 = 1;
/* Also in .data for the same reason. bootm's state machine calls the OS boot
 * function once per requested state: BOOTM_STATE_OS_PREP, then
 * BOOTM_STATE_OS_FAKE_GO (compiled only with CONFIG_TRACE), then
 * BOOTM_STATE_OS_GO. Every other boot function (do_bootm_linux etc.) starts
 * with `if (flag != BOOTM_STATE_OS_GO) return 0;`, but do_bootm_standalone()
 * in v2021.01 ignores flag and calls the entry unconditionally. Measured on
 * this board: two entries per `bootm` (PREP + GO; CONFIG_TRACE is off, else it
 * would be three). serve mode never returns, so only the Reset-gate path
 * showed the duplicate (two 3 s waits, two probe dumps).
 * 1 = image not entered yet, 2 = already entered once since it was loaded;
 * U-Boot does not reload the image between the calls, so .data persists. */
uintptr_t bw_entry_stage = 1;
/* Set by vendor_ram.c when bw_vendor_net() fails: 5 = no eth0 ABI,
 * 4 = lwIP bind failed, 3 = eth start failed. G7716 turns it into LED blinks
 * because that board may have no serial console during bring-up. */
int bw_attach_error;
void *memcpy(void *dst,const void *src,size_t n) {unsigned char *d=dst;const unsigned char *s=src;while(n--)*d++=*s++;return dst;}
void *memset(void *dst,int value,size_t n) {unsigned char *d=dst;while(n--)*d++=(unsigned char)value;return dst;}
void *memmove(void *dst,const void *src,size_t n) {
    unsigned char *d=dst;const unsigned char *s=src;size_t i;
    if((uintptr_t)d<(uintptr_t)s)for(i=0;i<n;i++)d[i]=s[i];else while(n){n--;d[n]=s[n];}return dst;
}
int memcmp(const void *a,const void *b,size_t n) {
    const unsigned char *x=a,*y=b;size_t i;for(i=0;i<n;i++)if(x[i]!=y[i])return x[i]-y[i];return 0;
}
size_t strlen(const char *s) {size_t n=0;while(s[n])n++;return n;}
int strcmp(const char *a,const char *b) {while(*a&&*a==*b){a++;b++;}return (unsigned char)*a-(unsigned char)*b;}
int strncmp(const char *a,const char *b,size_t n) {while(n&&*a&&*a==*b){a++;b++;n--;}return n?(unsigned char)*a-(unsigned char)*b:0;}
int atoi(const char *s) {
    int sign=1;uint32_t v=0;
    while(*s==' '||*s=='\t'||*s=='\r'||*s=='\n')s++;
    if(*s=='-'||*s=='+'){if(*s=='-')sign=-1;s++;}
    while(*s>='0'&&*s<='9'){uint32_t d=(uint32_t)(*s++-'0');if(v>(2147483647u-d)/10)return sign>0?2147483647:-2147483647;v=v*10+d;}
    return sign*(int)v;
}
/* ---- V3 Reset entry gate ----------------------------------------------
 * Sample the physical Reset button before any U-Boot ABI / lwIP work.
 * Not pressed (or released before 3 s) → return to U-Boot immediately.
 * Held >= 3 s → proceed to bw_vendor_attach.
 *
 * Pin map, F7005MV3 (bench-measured 2026-11-18):
 *   Reset = gpio0 line4 = pinctrl pin3 (gpio-ranges: line 1..14 -> pin 0..13)
 *   pin3 mux   = 0x10e20000 bits[11:9], GPIO function = 11
 *   data       = 0x10d10014 bit4, active-low (1 released, 0 pressed)
 *   Measured by scanning gpiotest gvalue 0..69 with the key released and
 *   held: only line 4 changes.
 *
 * The F7005 pin already reads as GPIO (11) in the vendor U-Boot, and the RMW
 * is a no-op there. The original value is always restored after sampling.
 * Iron law: never touch GPIO DIR/output registers (read-only input). */
#ifdef BW_G7716
/* Measured on a G7716V6 (2026-12-23): holding Reset pulls bank1 line9 low
 * (0x10d10054 bit9 -> 0) and releasing restores 1. The ZTE G76xx/G7715 family
 * (G7606V6, G7615AV5, G7615V2) uses the same pin; G7715V5's DTS simply omits
 * its key. gpio1 line9 = GPIO25 -> pinctrl pin 66 = p5-0 (gpio-ranges:
 * gpio1 lines 9..12 -> pins 66..69), whose 2-bit mux field is bank5
 * (0x10e20014) bits[1:0], GPIO value 3 (the vendor Linux already leaves it at
 * 3). */
#define BW_RESET_PINMUX   0x10e20014u
#define BW_RESET_MUX_MASK 0x00000003u  /* bits[1:0] = p4-6 */
#define BW_RESET_MUX_GPIO 0x00000003u  /* GPIO function for p4-6 = 3 */
#define BW_RESET_DATA     0x10d10054u
#define BW_RESET_BIT      0x0200u      /* mask for gpio1 line 9 */
#elif defined(BW_SG350H)
/* SG350H: Reset = gpio0 line0.  gpio-ranges maps line0 to pinctrl pin p0-14,
 * not p0-0.  p0-14 mux is 0x10e20000 bits[30:29], GPIO value 1; the vendor
 * U-Boot leaves it in function 0, so the data bit floats low until the mux
 * is switched.  With the mux set, released reads bit0 = 1 and pressed reads
 * 0 (active-low, measured on the board). */
#define BW_RESET_PINMUX   0x10e20000u
#define BW_RESET_MUX_MASK 0x60000000u  /* bits[30:29] = p0-14 */
#define BW_RESET_MUX_GPIO 0x20000000u  /* GPIO function for p0-14 = 1 */
#define BW_RESET_DATA     0x10d10014u
#define BW_RESET_BIT      0x0001u
#else
#define BW_RESET_PINMUX   0x10e20000u
#define BW_RESET_MUX_MASK 0x00000e00u  /* bits[11:9] */
#define BW_RESET_MUX_GPIO 0x00000600u  /* bits[11:9] = 11 */
#define BW_RESET_DATA     0x10d10014u
#define BW_RESET_BIT      0x10u        /* mask for line 4, not the bit number */
#endif
/* How long to wait for a press before falling back to a normal boot. Measured
 * cold-boot timing (F7005MV3, 2026-11-18): vendor key check ~3.4 s after
 * power-on, this entry ~3.7 s, so without a wait the usable press window is
 * only ~0.3 s. 3 s widens it to ~3.3 s. */
#define BW_GATE_WAIT_MS   3000u

/* Polled UART output for the Reset gate. Same ZTE variant map as
 * vendor_ram.c (DR=0x04) and no FR access: its bit layout on this UART
 * variant is unverified.
 * A fixed nop gap is NOT a safe throttle. 200k nops is ~0.2 ms while one
 * 115200 character needs 87 us, so bytes enter the TX FIFO ~4x faster than
 * the wire drains it. Measured on G7716V6 (2026-12-23): the FIFO wedges, the
 * gate's own lines come out truncated, and U-Boot blocks forever in its first
 * printf after the image returns, so the board never reaches the stock boot.
 * Pace every byte on the generic timer instead, one character time plus
 * margin. */
#define BW_GATE_UART_BASE 0x10d0d000u
#define BW_GATE_UART_DR   0x04u
#define BW_GATE_CHAR_US   110u
static void bw_gate_putc(char c) {
    volatile uint32_t *dr = (volatile uint32_t *)(BW_GATE_UART_BASE + BW_GATE_UART_DR);
    uint64_t frq, t0, wait;
    *dr = (uint32_t)(unsigned char)c;
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(frq));
    if (frq < 1000000u) {       /* no usable counter: keep the old long gap */
        uint32_t gap = 400000u;
        while (gap--) __asm__ volatile("nop");
        return;
    }
    wait = (frq / 1000000u) * BW_GATE_CHAR_US;
    __asm__ volatile("mrs %0, cntvct_el0" : "=r"(t0));
    for (;;) {
        uint64_t now;
        __asm__ volatile("mrs %0, cntvct_el0" : "=r"(now));
        if (now - t0 >= wait) break;
    }
}
static void bw_gate_puts(const char *s) { while (*s) bw_gate_putc(*s++); }

static uint64_t bw_gate_milliseconds(void *context) {
    uint64_t frq, v;
    (void)context;
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(frq));
    __asm__ volatile("mrs %0, cntvct_el0" : "=r"(v));
    uint64_t per_ms = frq / 1000u;
    if (!per_ms) per_ms = 1;
    return v / per_ms;
}
static void bw_gate_poll(void *context) {
    volatile uint32_t spin = 20000u;
    (void)context;
    while (spin--) __asm__ volatile("nop");
}
static int bw_reset_pressed(void *context) {
    volatile uint32_t *data = (volatile uint32_t *)BW_RESET_DATA;
    (void)context;
    return (*data & BW_RESET_BIT) ? 0 : 1;  /* active-low: 0 = pressed */
}

/* ---- Status LEDs -----------------------------------------------------
 * F7005MV3: the four panel LAN lamps (LAN1/2.5G .. LAN4) are gpio4 offsets
 * 2..5, active-low, muxed to the PHY/LED engine, so they need a pinctrl mux
 * switch to GPIO.
 *
 * SG350H: the three GPIO LAN lamps are gpio4 line3/line4/line5 =
 * LAN2/LAN3/LAN4 (active-low); line2 is not a panel LAN.  LAN1 is the
 * external gpy211c PHY LED0 on mdio1 (PHY 7, register 0x1b), driven
 * directly so it blinks with the GPIO lamps and stays on in serve mode.
 *
 * G7716V6: LAN1..LAN4 are gpio4 line2..line5 (active-low), all four muxed to
 * GPIO by the vendor; they are the press-window cue and stay on in serve mode.
 *
 * GPIO registers are 16-bit (the driver uses readw/writew).  A normal-boot
 * exit restores the original data and DIR; serve keeps the lamps claimed. */
#ifdef BW_G7716
/* G7716V6, measured 2026-12-23 on the panel: LAN1..LAN4 are gpio4 line2..line5
 * (pinctrl pins 62..65), active-low, same layout as F7005MV3. Driving all four
 * CLEAR bits lit every lamp at once. The vendor already leaves the four mux
 * fields at GPIO and DIR as outputs, but the mux/DIR/data are still saved and
 * restored so a normal boot leaves the lamps exactly as the bootloader had
 * them. */
#define BW_G7716_LED_BANK    0x10d10100u
#define BW_G7716_LED_SET     (BW_G7716_LED_BANK + 0x18u)
#define BW_G7716_LED_CLEAR   (BW_G7716_LED_BANK + 0x1cu)
#define BW_G7716_LED_BITS    0x003cu        /* gpio4 line2..5 = LAN1..LAN4 */
#define BW_G7716_LED_MUX     0x10e20010u
#define BW_G7716_LED_MUX_MASK 0x00000f00u   /* pinctrl pins 62..65 */
#define BW_G7716_LED_MUX_GPIO 0x00000f00u   /* GPIO function = 1 */
static uint32_t bw_g7716_led_mux_orig;
static uint16_t bw_g7716_led_dir_orig;
static uint16_t bw_g7716_led_data_orig;
static int bw_led_ready;
static void bw_led_apply(int on) {
    volatile uint16_t *set = (volatile uint16_t *)BW_G7716_LED_SET;
    volatile uint16_t *clr = (volatile uint16_t *)BW_G7716_LED_CLEAR;
    if (on) *clr = BW_G7716_LED_BITS; else *set = BW_G7716_LED_BITS;
}
static int bw_led_init(void) {
    volatile uint32_t *mux = (volatile uint32_t *)BW_G7716_LED_MUX;
    volatile uint16_t *dir = (volatile uint16_t *)BW_G7716_LED_BANK;
    uint32_t orig;
    if (bw_led_ready) return 1;
    orig = *mux;
    *mux = (orig & ~BW_G7716_LED_MUX_MASK) | BW_G7716_LED_MUX_GPIO;
    if ((*mux & BW_G7716_LED_MUX_MASK) != BW_G7716_LED_MUX_GPIO) { *mux = orig; return 0; }
    bw_g7716_led_mux_orig = orig;
    bw_g7716_led_dir_orig = *dir;
    bw_g7716_led_data_orig = *(volatile uint16_t *)(BW_G7716_LED_BANK + 0x14u);
    *(volatile uint16_t *)BW_G7716_LED_SET = BW_G7716_LED_BITS; /* unlit */
    *dir = (uint16_t)(bw_g7716_led_dir_orig | BW_G7716_LED_BITS);
    bw_led_ready = 1;
    return 1;
}
static void bw_led_restore(void) {
    if (!bw_led_ready) return;
    *(volatile uint16_t *)(BW_G7716_LED_BANK + 0x14u) = bw_g7716_led_data_orig;
    *(volatile uint16_t *)BW_G7716_LED_BANK = bw_g7716_led_dir_orig;
    *(volatile uint32_t *)BW_G7716_LED_MUX = bw_g7716_led_mux_orig;
    bw_led_ready = 0;
}
static void bw_led_phy_init(void) { }
#elif defined(BW_SG350H)
#define BW_SG_LED_BANK   0x10d10100u
#define BW_SG_LED_BITS   0x0038u       /* gpio4 line3/4/5 = LAN2/3/4 */
#define BW_SG_LED_MUX    0x10e20010u
/* gpio4 line3/4/5 = pinctrl pins 63..65 = p4-7..p4-9, whose 1-bit mux fields
 * are bits[11:9]. bit[8] belongs to p4-6 and must stay untouched. */
#define BW_SG_LED_MUX_MASK 0x00000e00u
#define BW_SG_LED_MUX_GPIO 0x00000e00u
static uint16_t bw_sg_led_dir, bw_sg_led_data;
static uint32_t bw_sg_led_mux;
/* mdio1 external bus: PHY 7 register 0x1b, LED0 manual control. */
#define BW_SG_MDIO_BASE 0x14f02000u
#define BW_SG_MDIO_PHY  7
#define BW_SG_MDIO_LED  0x1bu
static uint16_t bw_sg_phy_orig, bw_sg_phy_base;
static int bw_sg_phy_valid;
static int bw_led_ready;
static uint32_t bw_sg_mdio_rd(uint32_t off) {
    return *(volatile uint32_t *)(uintptr_t)(BW_SG_MDIO_BASE + off);
}
static void bw_sg_mdio_wr(uint32_t off, uint32_t value) {
    *(volatile uint32_t *)(uintptr_t)(BW_SG_MDIO_BASE + off) = value;
}
static int bw_sg_mdio_xfer(uint32_t control) {
    uint32_t i;
    bw_sg_mdio_wr(0x10u, 0);
    bw_sg_mdio_wr(0x14u, control | (1u << 14));
    for (i = 0; i < 100000u; i++) {
        if (bw_sg_mdio_rd(0x10u) & 1u) {
            bw_sg_mdio_wr(0x10u, 0);
            bw_sg_mdio_wr(0x14u, control);
            return 0;
        }
    }
    bw_sg_mdio_wr(0x10u, 0);
    bw_sg_mdio_wr(0x14u, control);
    return -1;
}
static int bw_sg_mdio_write(int phy, int reg, uint16_t value) {
    uint32_t control = (1u << 12) | ((uint32_t)phy << 5) |
                       (uint32_t)reg | (1u << 10);
    bw_sg_mdio_wr(0x04u, value);
    return bw_sg_mdio_xfer(control);
}
static int bw_sg_mdio_read(int phy, int reg, uint16_t *value) {
    uint32_t control = (1u << 12) | ((uint32_t)phy << 5) |
                       (uint32_t)reg | (2u << 10);
    if (bw_sg_mdio_xfer(control)) return -1;
    *value = (uint16_t)(bw_sg_mdio_rd(0x08u) & 0xffffu);
    return 0;
}
static void bw_sg_phy_led_init(void) {
    uint16_t v;
    if (bw_sg_mdio_read(BW_SG_MDIO_PHY, BW_SG_MDIO_LED, &v)) return;
    bw_sg_phy_orig = v;
    /* manual mode, active-low polarity, LED0 off for the blink phase */
    bw_sg_phy_base = (uint16_t)((v & ~0x0100u) | 0x1000u);
    if (bw_sg_mdio_write(BW_SG_MDIO_PHY, BW_SG_MDIO_LED, bw_sg_phy_base) == 0)
        bw_sg_phy_valid = 1;
}
static void bw_sg_phy_led_set(int on) {
    if (!bw_sg_phy_valid) return;
    bw_sg_mdio_write(BW_SG_MDIO_PHY, BW_SG_MDIO_LED,
                     (uint16_t)(bw_sg_phy_base | (on ? 1u : 0u)));
}
static void bw_led_apply(int on) {
    volatile uint16_t *set = (volatile uint16_t *)(BW_SG_LED_BANK + 0x18u);
    volatile uint16_t *clr = (volatile uint16_t *)(BW_SG_LED_BANK + 0x1cu);
    if (on) *clr = BW_SG_LED_BITS; else *set = BW_SG_LED_BITS;
    bw_sg_phy_led_set(on);
}
static int bw_led_init(void) {
    volatile uint32_t *mux = (volatile uint32_t *)BW_SG_LED_MUX;
    volatile uint16_t *dir = (volatile uint16_t *)BW_SG_LED_BANK;
    volatile uint16_t *data = (volatile uint16_t *)(BW_SG_LED_BANK + 0x14u);
    volatile uint16_t *set = (volatile uint16_t *)(BW_SG_LED_BANK + 0x18u);
    uint32_t m;
    if (bw_led_ready) return 1;
    m = *mux;
    *mux = (m & ~BW_SG_LED_MUX_MASK) | BW_SG_LED_MUX_GPIO;
    if ((*mux & BW_SG_LED_MUX_MASK) != BW_SG_LED_MUX_GPIO) { *mux = m; return 0; }
    bw_sg_led_mux = m;
    bw_sg_led_dir = *dir; bw_sg_led_data = *data;
    *set = BW_SG_LED_BITS; /* preset unlit */
    *dir = (uint16_t)(bw_sg_led_dir | BW_SG_LED_BITS);
    bw_led_ready = 1;
    return 1;
}
/* The LAN1 lamp is the external GPY211C LED0 on mdio1. Touching that PHY
 * resets its register 0x1b on every power-on, so it is claimed only after the
 * Reset gate has actually entered serve mode; a normal boot must leave the
 * PHY alone and rely on the three GPIO lamps for the press-window cue. */
static void bw_led_phy_init(void) {
    if (bw_led_ready) bw_sg_phy_led_init();
}
static void bw_led_restore(void) {
    volatile uint32_t *mux = (volatile uint32_t *)BW_SG_LED_MUX;
    volatile uint16_t *dir = (volatile uint16_t *)BW_SG_LED_BANK;
    volatile uint16_t *set = (volatile uint16_t *)(BW_SG_LED_BANK + 0x18u);
    volatile uint16_t *clr = (volatile uint16_t *)(BW_SG_LED_BANK + 0x1cu);
    if (!bw_led_ready) return;
    if (bw_sg_led_data & BW_SG_LED_BITS) *set = BW_SG_LED_BITS;
    else *clr = BW_SG_LED_BITS;
    *dir = bw_sg_led_dir;
    *mux = bw_sg_led_mux;
    if (bw_sg_phy_valid) {
        bw_sg_mdio_write(BW_SG_MDIO_PHY, BW_SG_MDIO_LED, bw_sg_phy_orig);
        bw_sg_phy_valid = 0;
    }
    bw_led_ready = 0;
}
#else
#define BW_LED_BANK      0x10d10100u
#define BW_LED_SET       (BW_LED_BANK + 0x18u)
#define BW_LED_CLEAR     (BW_LED_BANK + 0x1cu)
#define BW_LED_BITS      0x003cu       /* gpio4 offsets 2..5 = LAN1..LAN4 */
#define BW_LED_MUX_REG   0x10e20010u
#define BW_LED_MUX_MASK  0x00000f00u   /* bits[8..11] = pinctrl pins 62..65 */
#define BW_LED_MUX_GPIO  0x00000f00u   /* GPIO function = 1 */
static uint32_t bw_led_mux_orig;
static uint16_t bw_led_dir_orig;
static uint16_t bw_led_data_orig;
static int bw_led_ready;
static void bw_led_apply(int on) {
    volatile uint16_t *set = (volatile uint16_t *)BW_LED_SET;
    volatile uint16_t *clr = (volatile uint16_t *)BW_LED_CLEAR;
    if (on) *clr = BW_LED_BITS; else *set = BW_LED_BITS; /* active-low: 0 = lit */
}
static int bw_led_init(void) {
    volatile uint32_t *mux = (volatile uint32_t *)BW_LED_MUX_REG;
    volatile uint16_t *dir = (volatile uint16_t *)BW_LED_BANK;
    uint32_t orig;
    if (bw_led_ready) return 1;
    orig = *mux;
    *mux = (orig & ~BW_LED_MUX_MASK) | BW_LED_MUX_GPIO;
    if ((*mux & BW_LED_MUX_MASK) != BW_LED_MUX_GPIO) { *mux = orig; return 0; }
    bw_led_mux_orig = orig;
    bw_led_dir_orig = *dir;
    bw_led_data_orig = *(volatile uint16_t *)(BW_LED_BANK + 0x14u);
    *(volatile uint16_t *)BW_LED_SET = BW_LED_BITS; /* preset high = unlit */
    *dir = (uint16_t)(bw_led_dir_orig | BW_LED_BITS);
    bw_led_ready = 1;
    return 1;
}
static void bw_led_restore(void) {
    if (!bw_led_ready) return;
    *(volatile uint16_t *)(BW_LED_BANK + 0x14u) = bw_led_data_orig;
    *(volatile uint16_t *)BW_LED_BANK = bw_led_dir_orig;
    *(volatile uint32_t *)BW_LED_MUX_REG = bw_led_mux_orig;
    bw_led_ready = 0;
}
static void bw_led_phy_init(void) { }
#endif
static void bw_led_cb(void *context, int on) {
    (void)context;
    if (bw_led_ready) bw_led_apply(on);
}
static void bw_led_off(void) { if (bw_led_ready) bw_led_apply(0); }
/* Platform reboot hook (vendor_ram.c) calls this before PSCI SYSTEM_RESET:
 * stop blinking and hand every claimed GPIO/mux/PHY register back. */
void bw_led_shutdown(void) { bw_led_off(); bw_led_restore(); }
static void bw_led_delay_ms(unsigned ms) {
    uint64_t t0 = bw_gate_milliseconds(0);
    while (bw_gate_milliseconds(0) - t0 < ms) { }
}
/* G7716 bring-up aid: repeat N blinks with a 1.2 s gap until power-off, so a
 * board without a serial console can report which attach stage failed. */
#ifdef BW_G7716
static void bw_led_code(int n) {
    int i;
    if (!bw_led_ready || n <= 0) return;
    for (;;) {
        for (i = 0; i < n; i++) {
            bw_led_apply(1); bw_led_delay_ms(150);
            bw_led_apply(0); bw_led_delay_ms(150);
        }
        bw_led_delay_ms(1200);
    }
}
#endif
/* Three short blinks, then steady on: unambiguous "service is up". The delay
 * reads cntfrq/cntvct directly, so it works on the `serve` path too, where the
 * Reset gate never ran. */
static void bw_led_service_ready(void) {
    int i;
    if (!bw_led_ready) return;
    for (i = 0; i < 3; i++) {
        bw_led_apply(1); bw_led_delay_ms(80);
        bw_led_apply(0); bw_led_delay_ms(80);
    }
    bw_led_apply(1);
}

static int bw_reset_gate(void) {
    volatile uint32_t *pinmux = (volatile uint32_t *)BW_RESET_PINMUX;
    uint32_t orig = *pinmux;
    struct bw_entry_io io;
    int rc;
    *pinmux = (orig & ~BW_RESET_MUX_MASK) | BW_RESET_MUX_GPIO;
    if ((*pinmux & BW_RESET_MUX_MASK) != BW_RESET_MUX_GPIO) {
        *pinmux = orig;         /* verify failed: restore, fail-safe normal boot */
        return 0;
    }
    /* Claim the lamps for the whole gate. The 3 s wait window is itself the
     * cue to press Reset, so the four LAN lamps blink at 250 ms throughout the
     * window and keep the same rhythm while the key is held; only entering the
     * service switches to the 3-blink ready pattern. A normal boot pays the
     * same 3 s and then restores mux/DIR below. */
    bw_led_init();
    io.context = 0;
#ifdef BW_SG350H
    /* gpio0 line0 = p0-14; released 1, pressed 0, measured on the board. */
    io.gpio_verified = 1;
#else
    /* Both pins have been bench-measured for press/release and polarity. */
    io.gpio_verified = 1;
#endif
    io.pressed = bw_reset_pressed;
    io.milliseconds = bw_gate_milliseconds;
    io.poll = bw_gate_poll;
    io.led = bw_led_cb;
    /* Press window. The F7005 vendor U-Boot samples the same key right after
     * its network init and, if held, takes the TFTP upgrade branch; this entry
     * runs only ~0.3 s later, so the operator has almost no usable window.
     * Wait up to BW_GATE_WAIT_MS for a press before starting the 3 s hold; a
     * key that is already down costs no extra time. A boot without the button
     * pays the full wait, which is why the value stays small. */
    {
        uint64_t start = bw_gate_milliseconds(0);
        uint64_t elapsed;
        int led = -1;
        /* One line only: every extra byte is a chance to overrun the shallow
         * vendor TX FIFO before the gate has even sampled the key. The lamps
         * carry the window cue, the console does not need progress dots. */
        bw_gate_puts("\r\n[bootweb] hold Reset for 3s to enter service\r\n");
        while (!bw_reset_pressed(0)) {
            elapsed = bw_gate_milliseconds(0) - start;
            if (elapsed >= BW_GATE_WAIT_MS) break;
            /* Window cue: 250 ms on / 250 ms off, the same rhythm the held-key
             * heartbeat uses, so nothing changes when the key goes down. */
            if (bw_led_ready) {
                int on = ((elapsed / 250u) & 1u) == 0;
                if (on != led) { led = on; bw_led_apply(on); }
            }
            bw_gate_poll(0);
        }
        if (bw_reset_pressed(0))
            bw_gate_puts("\r\n[bootweb] Reset down: keep holding 3s ...\r\n");
        else
            bw_gate_puts("\r\n[bootweb] no Reset press: normal boot\r\n");
    }
    rc = bw_reset_entry(&io);
    bw_gate_puts(rc == 1 ? "[bootweb] gate: service mode\r\n"
                         : "[bootweb] gate: normal boot\r\n");
    if (rc != 1) {              /* normal boot: leave the lamps as we found them */
        bw_gate_puts("[bootweb] restoring lamps\r\n");
        bw_led_off();
        bw_led_restore();
        bw_gate_puts("[bootweb] lamps restored\r\n");
    }
    *pinmux = orig;             /* restore the Reset pin mux after sampling */
    bw_gate_puts("[bootweb] reset mux restored\r\n");
    return rc == 1 ? 1 : 0;     /* 1 = held 3s, else normal boot */
}

/* The vendor boot flow ends in the `zxboot` command, which performs a final
 * register handoff immediately before starting Linux. bootweb is started with
 * `bootm <bootweb>` and returns into U-Boot, which then runs `bootm <kernel>`;
 * that path never reaches zxboot, so the handoff is replayed here. Values
 * measured from the vendor do_zxboot at 0x624ec..0x62520. The USB block is
 * only written when TOPCRM already gates it on (0x10e1003c & 0x70). */
static void bw_ramboot_clear(void) {
    /* A warm reboot keeps DRAM contents. Clearing the FIT magic here makes the
     * boot command's `bootm 0x88000000` fail so the stock boot path runs. */
    *(volatile uint32_t *)(uintptr_t)BW_RAMBOOT_ADDR = 0;
}
#if defined(BW_G7716) || defined(BW_F7015MV3)
/* The zxboot register handoff was measured on F7005MV3 only. G7716V6 runs
 * `... ; zxboot` as its fallback, so bootweb never needs to replay it; doing
 * nothing is safer than copying registers that may differ on this unit. */
static void bw_boot_handoff(void) { }
#else
static void bw_boot_handoff(void) {
    *(volatile uint32_t *)0x10e00078u = 0x00200020u;
    *(volatile uint32_t *)0x10e0007cu = 0x00200020u;
    if (*(volatile uint32_t *)0x10e1003cu & 0x70u) {
        *(volatile uint32_t *)0x1500001cu = 0x20022002u;
        *(volatile uint32_t *)0x15000020u = 0x20022002u;
    }
}
#endif

static int bw_entry_body(int argc,char *const argv[]);
int bootweb_entry(int argc,char *const argv[]) {
    int rc;
    /* Only the first entry of a bootm captures the caller's x18: the second
     * entry (BOOTM_STATE_OS_GO) arrives after U-Boot's own code has already
     * run, and on G7716V6 that value is no longer gd. */
    if (bw_entry_stage == 1)
        __asm__ volatile("str x18, %0" :: "m"(bw_entry_x18) : "memory");
    rc = bw_entry_body(argc,argv);
    /* U-Boot keeps gd in x18 and is built with -ffixed-x18. Measured on a
     * G7716V6 (2026-12-23): an interrupt taken while the Reset gate holds the
     * CPU for up to 3 s lands in code that does not honour that reservation
     * and clobbers x18. U-Boot then dereferences the garbage as gd and hangs
     * with a dead console and no network, i.e. the board never reaches the
     * stock boot. Hand the captured value back on every return. */
    __asm__ volatile("ldr x18, %0" :: "m"(bw_entry_x18) : "memory");
    return rc;
}

static int bw_entry_body(int argc,char *const argv[]) {
    struct bw_platform p;unsigned char *b;int gate,force,i;
    /* U-Boot enters here with x18 = gd; bootweb_entry has already captured it
     * before any compiled body (including the BSS wipe) can reuse the register;
     * vendor_ram.c restores it around every call back into the resident U-Boot
     * code. */
    /* Called by a VERIFIED command ABI, retaining the caller's SP/x18.
     * 0x93000000 is the measured F7005 DRAM placement. */
    for(b=__bss_start;b<__bss_end;b++)*b=0;memset(&p,0,sizeof(p));
    /* Second entry of the same bootm (BOOTM_STATE_OS_GO after FAKE_GO):
     * everything already ran on the first entry, so just return and let the
     * boot command continue. Only reachable when the first entry returned,
     * i.e. the Reset gate did not enter service mode. */
    if(bw_entry_stage==2) {
        bw_gate_puts("[bootweb] duplicate entry in same bootm: skipped\r\n");
        return 0;
    }
    bw_entry_stage=2;
    /* Manual override (2026-11-09): `bootm 0x93000000 serve` passes "serve"
     * as a standalone-image argument, forcing service mode without the
     * Reset-button 3 s hold and without touching the pinmux. U-Boot's
     * standalone boot calls entry(argc - 1, &argv[1]), so the flag lands in
     * argv[0]; scan the whole vector. No argument keeps the original gate. */
    force=0;
    if(argc>0&&argv)for(i=0;i<argc;i++)if(argv[i]&&!strcmp(argv[i],"serve"))force=1;
    if(force)bw_led_init();   /* no key to press: claim lamps for the ready blink */
    /* F7005MV3 Reset gate: held 3 s -> service. A normal boot still probes
     * read-only to publish the NAND path, then returns without starting the
     * network stack; the F7005 env at 0x280000 is parsed by the service only. */
    gate=force?1:bw_reset_gate();
    if(gate){
        bw_led_phy_init();            /* LAN1 is only claimed once in service */
        bw_led_service_ready();       /* 3 short blinks, then steady on */
    }
#if defined(BW_G7716) || defined(BW_F7015MV3)
    /* F7015MV3 also returns directly for stock zxboot fallback.
     * G7716V6: The Reset key and the LAN4 window lamp are measured; only the zxboot
     * register handoff is not. A boot without the key returns to U-Boot
     * before touching NAND, the network stack or any board register. */
    if(!gate) { bw_ramboot_clear(); bw_gate_puts("[bootweb] normal boot: returning\r\n"); return 0; }
#endif
    if(bw_vendor_probe(&p)) {
#ifdef BW_G7716
        if(gate) bw_led_code(10);     /* U-Boot RAM/NAND structures not found */
#endif
        if(!gate) { bw_ramboot_clear(); bw_led_off(); bw_led_restore(); bw_boot_handoff(); }
        return gate?1:0;
    }
    if(!gate) {
        bw_ramboot_clear();
        bw_led_off(); bw_led_restore();
        bw_boot_handoff();
        return 0;
    }
#ifdef BW_G7716
    /* Only steady-on means "service ready". A failure keeps blinking its stage
     * code instead of pretending the page is reachable. */
    if(bw_vendor_net(&p)) {
        bw_led_code(bw_attach_error ? bw_attach_error : 9);
        return 1;
    }
    /* No ready blink here: the gate above already showed it. */
    { int r=bw_serve(&p); bw_led_shutdown(); return r; }
#else
    if(bw_vendor_net(&p))return 1;
    /* serve only returns when a RAM FIT or a self-update is about to run.
     * Hand the lamps back first: otherwise the kernel inherits four GPIOs
     * driven low by bootweb and the panel lamps stay lit forever. */
    { int r=bw_serve(&p); bw_led_shutdown(); return r; }
#endif
}
/* uImage entry point. `bootm` starts a standalone image with the two-argument
 * application ABI (argc in w0, argv in x1) and the linker places this section
 * at the link address, so forward them unchanged. A four-argument cmd_tbl
 * trampoline here instead would read argc/argv from w2/x3 and silently drop
 * the `serve` flag. */
__attribute__((section(".text.entry")))
int bootweb_standalone(int argc,char *const argv[]) {
    return bootweb_entry(argc,argv);
}
/* Kept for a future RAM-only command registration: cmd_tbl uses the
 * FOUR-argument ABI (cmd, flags, argc, argv). Not an image entry point. */
int bootweb_command(void *command,int flags,int argc,char *const argv[]) {
    (void)command;(void)flags;return bootweb_entry(argc,argv);
}
