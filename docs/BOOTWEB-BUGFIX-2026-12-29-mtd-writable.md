# bootweb bootstrap：whole flash 可写性误判与机型误报

- 日期：2026-12-29
- 影响范围：`flash-script/bootweb_menu.py`、`flash-script/bootweb_mtdrw.py`、`flash-script/boards.py`
- 现象：F7005MV3 原厂双槽固件执行 `uv run bootweb_menu.py` → 自检时提示
  `whole flash: /dev/mtd0 可写=NO` 与 `!! whole flash 不可写，无法从 Linux 写 bootweb/env；请走 U-Boot 控制台`，
  同时误报 `!! /proc/mtd 更像 SG350H，当前选择 F7005MV3`。

## 根因

1. **可写性误判（阻塞安装）**
   - 设备 `/sys/class/mtd/mtd0/flags = 0x400`（`MTD_WRITEABLE`），整片 flash 实际可写。
   - `mtd_writable()` 只解析 `/tmp/mtdrw info <dev>` 的 `flags=`，没有 sysfs 回退；读不到就返回 `False`。
   - `Device.__init__` 对 `write_mode == "whole"` 的机型，在设备自带 `mtd_debug`（本机 `/sbin/mtd_debug`）时跳过 `ensure_mtdrw()`，导致 `/tmp/mtdrw` 根本没上传。
   - 结果：`sh: /tmp/mtdrw: not found` 被当成「分区只读」。此外后续 env 读写、bootweb 写入本身都依赖 `/tmp/mtdrw`，跳过上传即使自检放行，第 3/4 步也会失败。

2. **机型误报（警告，不阻塞）**
   - `boards.detect()` 先匹配 `{"kernel1", "others"} <= have` 判为 SG350H。
   - F7005MV3 的原厂双槽固件 `/proc/mtd` 同样有 `kernel1/kernel2` 和 `others`，但还有 `u-boot` 与 `whole flash`（U-Boot `V2.0.0P1N19`、指纹 `becab8d8…` 为 F7005MV3 N19 白名单），因此被误判成 SG350H。

## 修复

| 文件 | 改动 |
| --- | --- |
| `flash-script/bootweb_mtdrw.py` | `mtd_writable()` 复用 `mtd_flags()`，优先读 `/sys/class/mtd/<name>/flags`，再回退 `/tmp/mtdrw info` |
| `flash-script/bootweb_menu.py` | `Device.__init__` 每次会话都调用 `ensure_mtdrw()`，不再因 `mtd_debug` 存在而跳过 |
| `flash-script/boards.py` | `detect()` 先识别 `{"u-boot", "others"}` / `whole flash` 为 F7005MV3，再按 `kernel1+others` 判 SG350H |

## 验证（实机只读）

修复后重新执行第 1 步自检，关键输出：

```text
[ok] mtdrw 就绪
机型确认: F7005MV3
whole flash: /dev/mtd0  可写=yes
others     : /dev/mtd2
bootweb 区: 全 0xFF
U-Boot 指纹 0x0..0x20000: becab8d8baae720bfd80600863f9272bf2431632aa5245935bc27df861539ae0
bootweb 已知指纹: becab8d8..., 8b8a9c40...  OK
```

设备端 `/tmp/mtdrw info /dev/mtd0` 亦确认 `flags=0x400`。诊断与验证过程未写 flash，仅向 `/tmp`（tmpfs）上传 `mtdrw`。

## 备注

- 该机型原先提示「请走 U-Boot 控制台」属于误报，实际可直接按菜单 2 → 3 → 4 → 5 安装，无需 TTL 串口。
- U-Boot env 位于 `0x280000`，单副本 128 KiB；改 `bootcmd` 前仍需备份 env 与校准分区（`wlan`、`usercfg`、`parameter tags`），写坏只能 TTL 救砖。
