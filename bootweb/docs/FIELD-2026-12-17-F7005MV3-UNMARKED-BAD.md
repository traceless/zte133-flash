# 实测记录：F7005MV3 未标记坏块导致擦除中断（2026-12-17）

## 结论

现场有一台 F7005MV3（移动版，U-Boot 2021.01，2024-07-02 编译，指纹
`a4dc53d5…96635`）闪存存在出厂坏块，但厂商 U-Boot 的 `mtd_block_isbad()`
对这些块始终返回“好块”。旧版 bootweb 以及 `3c9f3a8`（“修复坏块导致的刷写中断”）
都依赖擦除失败后二次查询坏块表，因此仍会以
`NAND erase failed; block is not marked bad` 中止，且 UBI 区已擦到一半，
原厂系统无法再启动，只剩 bootweb 可用。

本分支增加编译选项 `--skip-unmarked-bad`（`BW_SKIP_UNMARKED_BAD`）：擦除失败且
驱动复查仍报好块时，把该块记入本次 `bad[]` 并跳过；写入/回读都跳过它，后续
PEB 顺延写到下一个好块（UBI 按 VID 头扫描，不依赖物理位置）；好块容量不足时
仍以 `new bad blocks leave insufficient good NAND capacity` 中止。

实测设备上 5 个坏块全部被跳过，QWRT（OpenWrt 25.12.3）刷写成功，UBI 正确
识别 5 个坏 PEB 并挂载 overlay。

## 设备与故障现场

- 机型：ZTE ZXHN F7005MV3（移动版），Linux 5.4.196 #6 2024-07-02，SOFTVER
  `V2.3.0P1N11`，PRODUCTDATE 2024-07-27
- SN / LAN MAC：`ZTEG********` / `xx:xx:xx:xx:xx:xx`（已脱敏）
- U-Boot：`U-Boot 2021.01 (Jul 02 2024 - 22:17:33 +0800)`，
  `0x0..0x20000` SHA256 =
  `a4dc53d59956a3884ab7c793576155ad6d6e5d9ed9120efd8ad2a94d67096635`
  （不在当时预置的 N19 `becab8d8…` / N22 `8b8a9c40…` 白名单内，bootweb 放行并显示 warn）
- 写入前已用 `mtdrw read` 拉回整片 256 MiB 备份并核对指纹。
- 旧预编译 bootweb（`flash-script/f7005/bootweb-f7005-ubi.img`，页面版本
  `2026.12.01`，136,384 B）上传 QWRT 包（`rootfs.ubi 37,093,376 B`、
  `kernel 7,686,512 B`）后，擦除阶段两次都停在同一位置：

```text
state=failed  phase=erase  done=122159104 / total=244318208 (50.0%)
error: NAND erase failed; no automatic retry/success
```

`done=122159104` 换算：UBI 区从 `0x1700000` 起、容量 `0xE900000`，失败擦除块为
**`0x8B80000`**（UBI 区第 932/1864 块，正好在中点）。

## 坏块证据

在写入任何数据前拉回的原厂全片备份里，有 5 个擦除块整块读出为 `0x00`：

```text
0x8B80000  0xD680000  0xF460000  0xF860000  0xF960000
```

同一批次的另一台 F7005MV3（SN `ZTEG********`，指纹 `becab8d8…`）在相同偏移
是正常 UBI 数据，没有全 0 块；因此判断这 5 块是该机闪存坏块（ECC 不可纠正 /
出厂坏块，`mtdrw` 读回全 0）。数量 5 远小于 bootweb 为 UBI 预留的 42 PEB。

## 为什么 3c9f3a8 没有覆盖

`3c9f3a8` 的擦除循环在 `p->erase()` 失败后会再调用 `live_bad()`（即
`mtd_block_isbad`）；只有驱动此时把该块报成坏块才会跳过。该机 U-Boot
（2024-07-02 构建）的坏块表没有标出这些块，二次查询仍返回 0，于是走到
`bw_fail(error, "NAND erase failed; block is not marked bad")` 并中止。
另外，仓库里现成的 `bootweb-f7005-ubi.img` 仍是 `2026.12.01` 构建，尚未包含
`3c9f3a8` 的改动，现场用旧镜像同样会报旧文案
`NAND erase failed; no automatic retry/success`。

## 改动

- `bootweb/src/flash.c`：新增 `BW_SKIP_UNMARKED_BAD` 编译分支；擦除失败且
  `live_bad()` 仍返回 0 时置 `bad[off/BW_ERASE_SIZE]=1` 并继续，随后的
  `enough_good_blocks()` 容量检查保持生效；写入循环用
  `if(b || bad[off/BW_ERASE_SIZE])` 跳过本次退役的块；回读循环原本就按 `bad[]` 跳过。
- `bootweb/include/bootweb.h`、`bootweb/src/flash.c`：新增导出函数
  `bw_skip_unmarked_bad()`，供主机测试识别当前测试库是否带该选项。
- `bootweb/tools/build.py`：新增 `--skip-unmarked-bad`，同时传给主机库、
  测试库和 AArch64 构建。
- `bootweb/tests/test_bootweb.py`：默认构建行为不变；带选项构建时覆盖
  “未标记坏块被跳过且 UBI/kernel 顺延写到好块”“坏块耗尽容量仍中止”，
  并调整原有的擦除故障注入用例。
- `bootweb/README.md`：构建说明补充该选项和本实测记录链接。

## 构建与离线验证

```bash
cd bootweb
python3 tools/build.py --vendor-ram --vendor-write --skip-unmarked-bad \
    --f7005-base a4dc53d59956a3884ab7c793576155ad6d6e5d9ed9120efd8ad2a94d67096635
python3 tools/mk_f7005_img.py
```

产物（本次实测所用）：

- `bootweb-f7005-badskip.img`：134,280 B，md5 `0a8f2e94fafd003249f32855b82b7bed`，
  sha256 `9fca069a261b6701bae0913fca9b5660c7052a00c3c1681e7067a1bb7d523ad9`，
  uImage load/entry `0x93000000`，data CRC `0xf3e27ebb`，whole CRC `0x06cc7e82`
- 用 0xFF 补齐到 `0x40000` 的写入版：262,144 B，md5 `1933d8de6c464706bdc821c0dc02ed51`，
  whole CRC32 `0x4ca61331`

离线测试：

- 默认构建（不带选项）：`python -m unittest discover -s tests` → 68 项通过，4 项跳过
- 带选项构建：`tools/build.py --host-only --test-core --skip-unmarked-bad` 后运行 → 68 项通过，2 项跳过
- 新增用例覆盖：`0x1700000/0x1720000/0x700000` 擦除失败后分别跳过、UBI 布局 PEB
  顺延到 `0x1740000/0x1760000/0x1780000`、kernel 顺延到好块、回读哈希一致；
  1860 个块失败时报 `insufficient good NAND capacity`

## 实机结果

通过 TTL 串口在 U-Boot 控制台写入（写入前已备份整片与 env）：

```text
tftpboot 0x88000000 bootweb.img          # 262144 bytes (0x40000)
nand erase 0x4c0000 0x40000
nand write 0x88000000 0x4c0000 0x40000   # 262144 bytes written: OK
nand read 0x93000000 0x4c0000 0x40000
crc32 0x93000000 0x40000                 # ==> 4ca61331
nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000 serve
```

新 bootweb `/api/state`：`version: 2026.12.04`、`fingerprint_known: true`、
`notice: ""`、`state: idle`、`upload_capacity: 125829120`。

上传 `QWRT-R26.12.15-zte-zx279133-zte_f7005mv3-squashfs-sysupgrade.bin`
（43,254,571 B，sha256 `452191f8226e08044b15942837a0c20a08c55a73810002868cdbeca8df1d72cd`），
确认后约 52 秒完成：

- `erase` 阶段扫过 233 MiB，`0x8B80000`、`0xD680000`、`0xF460000`、`0xF860000`、
  `0xF960000` 五个块擦除失败后被记坏跳过，进度继续到 100%；
- `rootfs.ubi`（37,093,376 B）写入并回读校验通过；
- `kernel`（7,686,512 B）写入并回读校验通过；
- `state: success`，`done: 2/2`；`/api/reboot` 后约 60 秒进入系统。

重启后验收：

```text
Linux QWRT 7.3.9 #0 SMP PREEMPT Tue Dec 15 04:01:23 2026 aarch64 GNU/Linux
mtd0 00300000 "u-boot"   mtd1 00200000 "others"   mtd2 00200000 "parameter tags"
mtd3 01000000 "kernel"   mtd4 0e900000 "ubi"
OpenWrt 25.12.3 / R26.12.15 / zte/zx279133
ubi0: 1859 LEB, Count of bad physical eraseblocks: 5, reserved: 35
rootfs: 281 LEBs (34.0 MiB) State: OK
/dev/ubi0_1 170.2M (164.4M available) on /overlay
```

同批另一台无全 0 块的 F7005MV3（SN `ZTEG********`，指纹同为 `a4dc53d5…`）
直接写入同一镜像后也能正常刷入 QWRT，UBI 无坏块。

## 其他现场观察（2024-07-02 U-Boot）

以下现象发生在指纹 `a4dc53d5…` 的 2024-07-02 U-Boot 上，与坏块无关，但会影响 TTL 操作：

1. 自动启动执行过 bootweb normal 模式（`bootm 0x93000000` 返回）之后，再在
   U-Boot 命令行执行 `ping`/`tftpboot` 会触发 `Synchronous Abort`
   （`esr 0x96000004`，`elr 0x9f7135b8`，链接地址 `0x8206c5b8`）并复位。
   规避：上电时在 `Hit any key to stop autoboot` 处打断自动启动，在 bootweb
   未运行过的干净状态下执行 `tftpboot`/`bootm ... serve`；`serve` 启动后的
   网络和刷机不受影响。
2. 网线插 LAN1（2.5G，RTL8226，mac 4）时，U-Boot `ping` 也会在上述地址崩溃；
   用千兆口（如 LAN2，mac 2，`1000M full-duplex`）即可。
3. 仓库 `flash-script/f7005/bootweb-f7005-ubi.img` 仍是 `2026.12.01` 的
   136,384 B 构建，不含 `3c9f3a8` 的坏块修复，也未编入 `a4dc53d5…` 指纹；
   建议维护者用当前源码重新生成预编译镜像（是否默认带 `--skip-unmarked-bad`
   由维护者决定）。
