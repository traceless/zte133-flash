# SG350H bootweb 适配计划

- 日期：2026-12-04
- 状态：P0 通过；P1–P4 已完成并实机验证；Stage 1（raw `initramfs.itb` 写入 kernel1 并启动）已实机通过
- 适用机型：STAR SG350H / SG351 / SG350 v1.1（profile `star_sg350h`）
- 关联文档：`docs/SG350H-可行性评审.md`
- bootweb 基线：`377bac0 refactor(bootweb): 固化 F7005MV3 并删除 D840N 分支`

## 1. 目标与边界

### 1.1 目标

SG350H 采用两阶段刷机：

1. **bootweb** 只负责把构建产出的 `initramfs-slot.bin` 写入 `kernel1`，校验后重启。
2. **initramfs** 启动后由用户手动上传标准 `sysupgrade.bin`，用 OpenWrt 原生 `sysupgrade` 完成 kernel1 + 211 MiB UBI 的更新。

这样 bootweb 不需要实现 UBI 生成、双段 PEB 映射、squashfs 解析和 sysupgrade tar 解析，写入范围从 211 MiB 降到 32 MiB。

### 1.2 本期范围

- bootweb 机型化：拆分 layout 与 board，支持 F7005 全量模式和 SG350H initramfs 模式。
- SG350H `initramfs-slot.bin` 包校验与 kernel1 单目标写入。
- SG350H adapter 只读探测、写入、重启、UI 文案。
- 真机探测清单与可行性判定标准。

### 1.3 不在本期范围

- bootweb 直接写 SG350H 的 211 MiB 双段 UBI。
- initramfs 自动下载 `sysupgrade.bin`。
- 修改 F7005 现有全量刷机行为。
- 修改 `zte133-openwrt` 的固件布局或 `platform.sh` 升级流程。

### 1.4 硬性前提

在 P0 探测通过前，不修改 bootweb 代码。P0 通过后再进入 P1 之后的设计实现。

### 1.5 P0 实测结论（2026-12-04）

已在 SG350H 真机（U-Boot 2021.01，`SGUV2.0.0B07 20241014120551`）完成：

| 项目 | 实测结果 |
| --- | --- |
| `bootm` | 可用，但为 XIP standalone：uImage 头必须在 `0x92FFFFC0`，payload/entry 在 `0x93000000`；命令为 `bootm 0x92FFFFC0 serve`，`argc=2`、`argv=0x9f635520` |
| `go` | 不存在，不能作为回退 |
| U-Boot 地址 | `relocaddr=0x9FF41000`，`fdtcontroladdr=0x9F635FC0` |
| env | 位于 `boot` 的 `0x180000..0x200000`（512 KiB）；默认 `saveenv` 写入；过渡固件已带 `uboot-envtools`，菜单第 4 步可选 `fw_setenv` |
| `others` 尾部 | `0x47C0000..0x4800000` 全 `0xFF`；擦除、写入、读回、`cmp` 全部通过；已恢复全 `0xFF`（CRC `b7094978`） |
| `others` 头部 | `0x0..0x1000` 为原厂 `UpModeInfo`，与尾部候选区不冲突 |
| kernel1 坏块 | 存在坏块 `0x2600000`；`nand read/write` 自动跳过，`erase.spread` 擦够 good block；2 MiB 备份/写入/恢复通过，原数据 CRC `5ab20c83` |
| 板信息 | 实际 `board_info_id=0x00080002`，名称 `SG359 V6.0`；旧文档的 `SG351 / 0x80003` 需修正 |
| 待完成 | initramfs 内 `sysupgrade -n`（Stage 2）；原厂 Linux 的 MTD 擦写权限（只影响零串口首次安装） |

### 1.6 SG350H bootweb 实机落地记录（2026-12-04）

已完成并通过真机验证：

| 项目 | 实测结果 |
| --- | --- |
| bootweb 安装 | 写入 `others` 尾部 `0x47C0000`，预留 256 KiB；U-Boot 写入和 telnet root `mtd_debug` 写入均验证通过 |
| telnet 写 flash | `su root` 后对 `/dev/mtd7` 偏移 `0x5C0000` 执行 `mtd_debug erase/write/read`，读回 MD5 与应用镜像一致 |
| 默认启动 | 不按 Reset 时 bootweb 跳过，继续执行后续启动项 |
| Reset gate | SG350H 复位键为 p0-14 / gpio0 line0，active-low；mux 切到 GPIO 后按下读 `0`、松开读 `1` |
| 网口灯 | LAN1 为外部 GPY211C PHY（mdio1，PHY 7，寄存器 `0x1b` LED0）；LAN2/3/4 为 gpio4 line3/4/5，active-low；line2 不是面板网口 |
| env | SG350H env 为 512 KiB（`0x180000..0x200000`）；bootweb 已按布局读取 512 KiB，`crc_ok=true` |
| kernel1 bootm | `nand read 0x90000000 0x2200000 0x2000000; bootm 0x900001E0` 可加载 FIT 的 kernel/ramdisk/FDT，并进入 `Starting kernel ...` |
| 坏块检测 ABI | bootweb NAND 回调统一使用**字节偏移**；`is_bad` 曾把偏移再乘 `BW_ERASE_SIZE`，导致 kernel1 除块 0 外全部误判为坏块（预检报 `not enough good NAND blocks`）。修正后按字节偏移直接调用 `mtd_block_isbad` |
| Stage 1 写入 | 上传 14,655,120 B raw `initramfs.itb`，预检通过，写入 `kernel1`（自动跳过坏块 `0x2600000`），回读 SHA256 与整包一致 |
| Stage 1 启动 | 不按 Reset 重启：bootweb 跳过后 `run bootkernel` 以 `bootm 0x90000000` 启动裸 FIT，OpenWrt initramfs 正常起来；`192.168.1.1` HTTP 200、dropbear 可登录 |
| kernel1 数据核对 | initramfs 内按坏块跳过读取 `/dev/mtd2`，SHA256 `c8bf4a46…6ed4a739` 与上传文件一致（Linux MTD 直读不跳坏块，故线性读取哈希不同属预期） |

当前 U-Boot env：

```text
bootcmd=nand read 0x92FFFFC0 0x47C0000 0x40000; bootm 0x92FFFFC0; run bootkernel; zxboot
bootkernel=nand read 0x90000000 0x2200000 0x2000000; bootm 0x90000000; bootm 0x900001E0
```

`bootm 0x90000000` 优先启动裸 `initramfs.itb`；失败后再按 `0x1e0` 启动厂商槽（正式 `sysupgrade` 写入后的 kernel1 和原厂 kernel1 都是槽格式）。

启动顺序：

1. 加载 bootweb；按住 Reset 进入服务模式。
2. 不按 Reset，bootweb 跳过，执行 `run bootkernel`。
3. 从 kernel1 读取到 `0x90000000`，先按裸 FIT 执行 `bootm 0x90000000`，再按槽偏移执行 `bootm 0x900001E0`。
4. 两次 `bootm` 都失败时才执行 `zxboot` 兜底。

说明：当前 kernel1 仍是原厂 initramfs，所以上述 bootcmd 实测会启动原厂 initramfs；写入 OpenWrt `initramfs-slot.bin` 后启动 OpenWrt initramfs。

## 2. 已确认决策

| 编号 | 决策 | 说明 |
| --- | --- | --- |
| D1 | bootweb 存放位置优先 `others` 空闲区 | 旧评审认为 `others` 无空槽，本次以实测为准；需证明候选区不被原厂固件改写 |
| D2 | 只接受构建产出的 `initramfs-slot.bin` | bootweb 只校验和写入，不现场把裸 `.itb` 包装成槽 |
| D3 | initramfs 启动后由用户手动上传 `sysupgrade.bin` | 不做自动下载，不引入 URL 配置和额外网络逻辑 |

补充约定：

- bootweb 仍通过 zxboot 的 env 或等价注入方式启动；注入方式在 P0 确认。
- F7005 继续使用 `BW_UPDATE_FULL`，行为不变。
- SG350H 第一版只写 `kernel1`，不申请 `BW_CAP_ROOT_WRITE`。

## 3. 总体流程

```text
[zxboot]
   | env / TFTP 加载 bootweb
   v
[bootweb stage2]
   | 上传 initramfs-slot.bin
   | 校验槽头、FIT、DTB、机型
   | 预检 kernel1 可用块
   | 擦除 / 写入 / 回读校验 kernel1
   v
reboot
   v
[zxboot]
   | 从 kernel1 启动 initramfs
   v
[OpenWrt initramfs]
   | 用户浏览器上传 sysupgrade.bin
   | sysupgrade -n
   | platform.sh 写 kernel1 + 211 MiB UBI
   v
reboot
   v
[正常 OpenWrt]
```

### 3.1 Stage 1：bootweb

默认上传裸 `initramfs.itb`（不封槽）；槽格式 `initramfs-slot.bin` 保留兼容。

1. 用户上传 `initramfs.itb`（或兼容的 `initramfs-slot.bin`）。
2. bootweb 校验：
   - 文件长度不超过 `0x1F80000`（31.5 MiB）。
   - 裸 FIT：`0xd00dfeed` magic，`bw_fit_check` / `bw_fit_dtb` / `bw_fdt_layout` 校验 FDT 布局，单段写入 `kernel1 + 0`，整包 SHA256。
   - 槽格式：`0x99999999` 槽头、头部 CRC、FIT 偏移/大小/CRC；`rootfs_offset = 0`、`rootfs_size = 0`。
   - FIT 内存在 `conf@00080002`，flat_dt 兼容 `star,sg350h`。
3. 预检 `kernel1`（`0x2200000`，32 MiB）的好块数量（`is_bad` 以字节偏移调用 `mtd_block_isbad`）。
4. 擦除、写入（自动跳过坏块）、回读 SHA256 校验。
5. 成功才重启；任何失败都停留在 bootweb 并报告，不自动重启。

### 3.2 Stage 2：initramfs

1. initramfs 至少一个 1G 口可用，浏览器打开 `192.168.1.1`。
2. 用户上传标准 `sysupgrade.bin`。
3. 执行 `sysupgrade -n`。
4. `platform.sh` 的 `zte_zxboot_ubi_do_upgrade()` 写 `kernel1` 和 211 MiB 拼接 UBI。
5. 重启进入正常 OpenWrt。

### 3.3 失败语义

| 阶段 | 失败 | 结果 |
| --- | --- | --- |
| Stage 1 校验 | 包不合法 | 不擦写，设备保持原状 |
| Stage 1 写入 | 擦除/写入/回读失败 | 不自动重启，报告失败；需要 TTL/TFTP 恢复 |
| Stage 1 成功 | initramfs 启动失败 | 设备失去软恢复入口，需要 TTL/TFTP |
| Stage 2 | sysupgrade 失败 | 通常仍停留在 initramfs，可重试或 TTL/TFTP |

## 4. 机型化设计

### 4.1 现状与问题

当前 bootweb 仍以 F7005 为中心：

| 文件 | 现状 | SG350H 需要 |
| --- | --- | --- |
| `include/bootweb.h` | `BW_LAYOUT_F7005 = 0`，`BW_LAYOUT_COUNT = 1` | 增加 layout 与 board 两层枚举 |
| `src/layout.c` | 单表，分区几何和机型信息混在一起 | layout 表 + board 表 |
| `src/package.c` | 硬编码 `CONTROL/kernel/dtb/rootfs.ubi` 四个成员 | 按 board 的包模式分派，SG350H 只有单个槽文件 |
| `src/flash.c` | 硬编码 `writes[0]=root`、`writes[1]=kernel`，连续 span | 按 target 表生成；SG350H 只有一个 kernel1 目标 |
| `src/service.c` | 按 layout 判断 env 和页面文案 | 按 board 取 update mode、env、文案 |
| `adapter/vendor_ram.c` | F7005 U-Boot 专用 | SG350H 独立 adapter |
| `adapter/entry.c` | F7005 Reset/LED | 板级 Reset/LED 配置 |
| `tools/build.py` | F7005 固定链接/输出 | `--board` 选择 |

### 4.2 拆分 layout 与 board

- **layout**：分区几何、写目标、保护区、写 floors。
- **board**：型号、FDT compatible、指纹、env、上传上限、更新模式、UI、adapter。

建议枚举：

```c
enum bw_layout {
    BW_LAYOUT_F7005 = 0,
    BW_LAYOUT_ZXBOOT_UBI = 1,   /* SG350H / HX5-9saLite 共用几何 */
    BW_LAYOUT_COUNT = 2
};

enum bw_board_id {
    BW_BOARD_F7005 = 0,
    BW_BOARD_SG350H = 1,
    BW_BOARD_COUNT = 2
};

enum bw_update_mode {
    BW_UPDATE_FULL,             /* F7005：kernel + root 全量写 */
    BW_UPDATE_INITRAMFS_STAGE   /* SG350H：只写 initramfs 到 kernel1 */
};

enum bw_pkg_mode {
    BW_PKG_SYSUPGRADE_UBI,      /* F7005 */
    BW_PKG_INITRAMFS_SLOT       /* SG350H：单个 .bin */
};
```

建议结构：

```c
struct bw_target {
    const char *name;       /* "kernel1" */
    uint32_t offset;
    uint32_t capacity;
    const char *member;     /* 包内成员或整包 */
    uint32_t flags;         /* required / sha256 / slot-format */
};

struct bw_region {
    uint32_t offset;
    uint32_t size;
};

struct bw_layout_info {
    uint32_t id;
    const char *name;
    uint32_t write_floor;
    const struct bw_target *targets;
    uint32_t target_count;
    const struct bw_region *protected;
    uint32_t protected_count;
};

struct bw_board_info {
    uint32_t id;
    uint32_t layout;
    const char *board;          /* star_sg350h */
    const char *model;          /* SG350H */
    const char *fdt_board;      /* star,sg350h */
    const char *const *devices;
    uint32_t update_mode;
    uint32_t pkg_mode;
    uint32_t base_offset;
    uint32_t base_size;
    const char *const *base_hashes;
    uint32_t env_offset;
    uint32_t env_require_envver;
    uint32_t bootm_addr;        /* SG350H: 0x92FFFFC0 */
    uint32_t payload_addr;      /* SG350H: 0x93000000 */
    uint32_t upload_bytes;
};
```

F7005 继续使用 `BW_UPDATE_FULL`；SG350H 使用 `BW_UPDATE_INITRAMFS_STAGE`。后续 HX5-9saLite 可复用 `BW_LAYOUT_ZXBOOT_UBI`，只增加 board 参数（FIT conf VID、PHY、指纹），避免复制 211 MiB 几何。

### 4.3 代码改造点

1. `layout.c` 改为 layout 表 + board 表；保留 `bw_layout_info()`，新增 `bw_board_info()`。
2. `package.c` 按 `pkg_mode` 分派：
   - `BW_PKG_SYSUPGRADE_UBI`：保留 F7005 逻辑。
   - `BW_PKG_INITRAMFS_SLOT`：整包校验，生成一个 `kernel1` 写目标。
3. `flash.c` 按 `targets[]` 生成 `bw_result.writes[]`，不再硬编码 root/kernel。
4. `service.c` 从 board 取 `update_mode`、`model`、`env_offset`、页面文案。
5. `adapter/` 一板一文件；`entry.c` 的 Reset/LED 改为板级函数。
6. `tools/build.py` 增加 `--board {f7005,sg350h}`；SG350H 上传缓冲 32 MiB。
7. 测试按 board/layout 参数化；F7005 现有 60 项必须继续通过。

## 5. SG350H 布局参数

### 5.1 分区

| 分区 | 偏移 | 大小 | 属性 | 本期用途 |
| --- | --- | --- | --- | --- |
| `boot` | `0x0000000` | 2 MiB | RO | 不写 |
| `ubiconcat0` | `0x0200000` | 32 MiB | 可写 | 本期不写，留给 initramfs/sysupgrade |
| `kernel1` | `0x2200000` | 32 MiB | 可写 | **bootweb 唯一写目标**；本机含坏块 `0x2600000` |
| `others` | `0x4200000` | 6 MiB | RO | 头部 `0x0` 为 `UpModeInfo`；尾部 256 KiB 为 bootweb 槽 |
| `parameter tags` | `0x4800000` | 4 MiB | RO | 不写 |
| `ubiconcat1` | `0x4c00000` | 179 MiB | 可写 | 本期不写 |
| `GN25L95_datas` | `0xff00000` | 1 MiB | RO | 不写 |

### 5.2 写目标

| 字段 | 值 |
| --- | --- |
| target | `kernel1` |
| offset | `0x2200000` |
| capacity | `0x2000000`（32 MiB） |
| 可用上限 | `0x1F80000`（31.5 MiB，预留 4 个坏块） |
| write_floor | `0x2200000` |
| 包成员 | 整包 `initramfs-slot.bin` |
| bootm 地址 | `0x92FFFFC0`（uImage 头） |
| payload/entry | `0x93000000` |
| 上传缓冲 | 32 MiB，随 payload 链接在 `0x93000000` 之后的 BSS |

### 5.3 保护区

- `0x0000000..0x200000`（boot）
- `0x4200000..0x4c00000`（others + parameter tags）
- `0xff00000..0x10000000`（GN25L95_datas）

`allowed()` 继续按保护区做防御性检查；本期不写 UBI，但仍保留完整保护区列表，便于后续扩展。

### 5.4 指纹与 env

- 指纹窗口：暂定 `0x0..0x20000`，仍需采集至少 2 台机器的 `boot` 并加入白名单。
- env：已确认位于 `boot` 的 `0x180000`，大小 512 KiB，`saveenv` 可写并持久化；无 envver 要求。
- 板信息：实际 `board_info_id=0x00080002`、名称 `SG359 V6.0`；DTS 的 `conf@00080002` 正确，文档中的 `SG351 / 0x80003` 需要修正。
- `others` 尾部：`0x47C0000..0x4800000` 已验证可擦写；`others` 头部 `0x0` 为原厂 `UpModeInfo`，不得占用。

### 5.5 双介质

DTS 同时声明并行 Denali NAND 和 SPI-NAND，偏移一致。本机实测为并行 Denali NAND（Toshiba `TC58BVG1S3HTA00`，256 MiB SLC，128 KiB 擦除，2 KiB 页，64 B OOB）。bootweb 必须按实际 strap 选择活动 MTD；SPI-NAND 变体仍需单独验证。

## 6. 包格式与校验

### 6.1 `initramfs-slot.bin`

由构建产出，格式与 `zte-onu-mkfw.py` 一致：

- 480 字节厂商头（`0x1e0`）。
- 外层 magic：`99 99 99 99 44 44 44 44 55 55 55 55 aa aa aa aa`。
- FIT 偏移 `0x1e0`，FIT 大小、CRC、总大小。
- `rootfs_offset = 0`、`rootfs_size = 0`。
- 头部 CRC：`crc32(hdr[0x14:0x110])` 写入 `0x110`。

### 6.2 校验清单

1. 文件长度 ≤ `0x1F80000`。
2. 外层 magic 完全匹配。
3. 头部 CRC 正确。
4. `fit_offset == 0x1e0`，`fit_size > 0`，`fit_offset + fit_size <= length`。
5. FIT CRC 正确。
6. `rootfs_offset == 0`、`rootfs_size == 0`。
7. FIT magic `d00dfeed`，totalsize 合法。
8. 存在 `conf@00080002` 配置。
9. flat_dt 的 compatible 包含 `star,sg350h`。
10. 拒绝裸 `.itb`、sysupgrade tar、带 rootfs 的槽。

### 6.3 构建

当前 `star_sg350h` 已能生成带 initrd 的 `initramfs.itb`；Stage 1 再包装成 kernel1 槽：

```bash
cd zte133-openwrt

python3 target/linux/zte/mkfw/zte-onu-mkfw.py \
  bin/targets/zte/zx279133/immortalwrt-zte-zx279133-star_sg350h-initramfs.itb \
  bin/targets/zte/zx279133/immortalwrt-zte-zx279133-star_sg350h-initramfs-slot.bin \
  --slot-size 0x2000000 \
  -p "STAR SG350H"
```

2026-12-04 实测产物：

| 项目 | 值 |
| --- | --- |
| FIT | 14,655,120 B |
| slot | 14,655,600 B（`0xDFA070`） |
| slot 上限 | `0x1F80000`（31.5 MiB） |
| slot SHA256 | `8c297e42398b25eabf6bc2247f2817ace4f3a8752960b55f8ec18b682d07ece0` |
| FIT CRC | `0xC5AEF60A` |
| header CRC | `0xA9AEB33F` |
| FIT 配置 | `conf@00080002` |
| DTB compatible | `star,sg350h` |

该产物只用于 bootweb Stage 1；正常固件仍使用 `sysupgrade.bin`。

### 6.5 `initramfs.itb` 与 `initramfs-slot.bin` 的兼容策略

两种格式都保留，默认使用裸 `initramfs.itb`：

| 格式 | 写入位置 | 引导方式 | 用途 |
| --- | --- | --- | --- |
| `initramfs.itb` | `kernel1 + 0` | `bootm 0x90000000` | Stage 1 默认 |
| `initramfs-slot.bin` | `kernel1 + 0` | `bootm 0x900001E0` | 兼容 zxboot / 正式槽格式 |

bootweb 按输入 magic 自动区分：

- `d00dfeed...`：裸 FIT，校验 `bw_fit_check`、DTB compatible、容量后，直接写 `kernel1 + 0`。
- `99999999...`：厂商槽，校验槽头/header CRC/FIT CRC/rootfs=0 后写 `kernel1 + 0`。

bootcmd 同时兼容两种：

```text
bootkernel=nand read 0x90000000 0x2200000 0x2000000; bootm 0x90000000; bootm 0x900001E0
```

`bootm 0x90000000` 先尝试裸 FIT；失败后再按槽偏移 `0x1e0` 启动。正式 `sysupgrade` 写入 kernel1 后是槽格式，第二条命令仍可启动。

保留槽路径的原因：

1. zxboot 兜底只认槽格式；Stage 1 写裸 FIT 时 zxboot 兜底不可用，bootweb 仍在 `others` 可作为恢复入口。
2. 正式 kernel1 是槽格式，bootcmd 必须能处理第二种偏移。
3. 槽校验代码和测试已存在，保留成本很低。

因此：Stage 1 直接上传 `initramfs.itb`，不需要再生成 `initramfs-slot.bin`；槽格式作为兼容/兜底路径保留。

### 6.4 initramfs 内容要求

Stage 2 依赖 initramfs 内已有：

- `sysupgrade`
- `platform.sh`
- `mtd`、`ubi-utils`、`nand-utils`
- 至少一个可用 1G 网口
- 对应 SG350H 的 DTB

`ZTE_ONU_COMMON_PACKAGES` 已包含 `mtd ubi-utils nand-utils`；P0 需确认 `sysupgrade` 和 `platform.sh` 也在镜像内。

## 7. bootweb 存放与注入

### 7.1 优先方案：`others` 空闲区

候选位置：`others` 尾部 256 KiB，即 `0x47C0000..0x4800000`。

- `others` 范围：`0x4200000..0x4800000`。
- ZXICVID 在 `others + 0x580000 = 0x4780000`。
- 候选区在 ZXICVID 之后，仍是 `others` 的尾部。

已实测（本机）：

1. 候选区 `0x47C0000..0x4800000` 为全 `0xFF`。
2. `nand erase` / `nand write` / `nand read` / `cmp` 全部通过，写入 256 KiB 测试图案后 CRC 为 `815c7f59`，恢复后为 `b7094978`。
3. `others` 头部 `0x0..0x1000` 为原厂 `UpModeInfo`，与尾部候选区不冲突；env 位于 `boot`，不重叠。
4. 仍需在至少 2 台机器上确认冷启动、正常启动、`sysupgrade` 前后候选区不被原厂改写。

验证通过后，bootweb 放在 `others` 尾部，跨 `sysupgrade` 保留，后续可重复使用。

### 7.2 env 定位

在 zxboot 中：

1. dump `others`、`boot`、`parameter tags`。
2. `setenv bw_probe 1; saveenv`。
3. 再 dump，diff 出变化的 128 KiB 块。
4. `setenv bw_probe; saveenv` 恢复。
5. 记录 env 偏移、大小、CRC 规则、是否可写。

如果 env 位于 `others` 尾部候选区，则候选区不可用。

### 7.3 注入命令与实际 bootcmd

确认 env 可写后，写入：

```text
setenv bootweb 'nand read 0x92FFFFC0 0x47C0000 0x40000; bootm 0x92FFFFC0 serve'
setenv bootkernel 'nand read 0x90000000 0x2200000 0x2000000; bootm 0x90000000; bootm 0x900001E0'
setenv bootcmd 'nand read 0x92FFFFC0 0x47C0000 0x40000; bootm 0x92FFFFC0; run bootkernel; zxboot'
saveenv
```

实际执行顺序：

1. 加载 bootweb；按住 Reset 进入服务模式。
2. 不按 Reset，bootweb 跳过，执行 `run bootkernel`。
3. 从 kernel1 读取到 `0x90000000`，先按裸 FIT 执行 `bootm 0x90000000`，再按槽偏移执行 `bootm 0x900001E0`。
4. 两次 `bootm` 都失败时才执行 `zxboot` 兜底。

已实测：

- SG350H 的 bootweb `bootm` 是 XIP standalone，uImage 头必须在 `0x92FFFFC0`，payload/entry 在 `0x93000000`；`go` 命令不存在。
- kernel1 槽的 FIT 位于 `kernel1 + 0x1e0`；`bootm 0x900001E0` 已验证能加载 kernel/ramdisk/FDT 并进入 `Starting kernel ...`。
- 如果不按 Reset，bootweb 会输出 `no Reset press: normal boot`，然后继续执行 `bootkernel`。

### 7.4 回退方案

| 方案 | 条件 | 代价 |
| --- | --- | --- |
| `others` 尾部 256 KiB | 候选区稳定、不与 env 重叠 | 首选 |
| kernel1 尾部 256 KiB | `others` 不可用 | 写 kernel1 会自擦除，属于一次性方案 |
| `boot` 尾部 | 前两者都不可用 | 风险高，可能破坏 zxboot |
| 每次 TFTP 加载 | env 不可写 | 仅调试/兜底，不是免拆 |

如果 env 不可写且没有其他注入点，SG350H 的 bootweb 免拆方案不成立，应停止开发并回到 TTL/TFTP。

## 8. P0 真机探测计划

### 8.1 机器准备

- SG350H 一台，确认实际 NAND 介质（并行/SPI）。
- USB-TTL 3.3V，115200 8N1。
- 网线连接到可访问 TFTP 服务器的 LAN 口。
- TFTP 服务器（IPv4），准备测试文件。
- 备份用 U 盘或主机目录。

### 8.2 探测前备份

在 Linux 或 TTL 环境下，先备份只读分区：

- `boot` 2 MiB
- `others` 6 MiB
- `parameter tags` 4 MiB
- `GN25L95_datas` 1 MiB
- `kernel1` 32 MiB（可选）
- env 区（定位后）

每个 dump 记录：

- 文件名、分区名、偏移、大小
- SHA256
- 坏块数量/位置
- 采集时间、机器序列号/主板标识

### 8.3 zxboot 探测

按实际 `help` 输出为准，重点采集：

| 项目 | 命令/方法 | 记录 |
| --- | --- | --- |
| 版本 | `version` | 完整输出 |
| 板信息 | `bdinfo` | relocaddr、DRAM、ethaddr |
| 环境 | `printenv` | 全部变量，尤其 `bootcmd`、`bootargs`、`bootweb` |
| 命令能力 | `help` | 是否有 `nand read/write/erase`、`bootm`、`go`、`tftpboot`、`saveenv` |
| strap | `md 0x10e10170 1` | `[1:0]` 值 |
| MTD | `nand info` 或等价命令 | 容量、erase、page、OOB |
| env 可写 | `setenv`/`saveenv` | 重启后是否保留 |
| standalone | `tftpboot 0x93000000 test.bin; bootm 0x93000000 serve` | 是否启动 |
| `go` 回退 | `go 0x93000000` | 是否可用 |
| 复位 | `reset` | 是否正常 |
| 串口提示 | 正常启动日志 | `search kernel0 image failed` 是否出现 |

### 8.4 Linux/initramfs 探测

启动已知可用的 SG350H initramfs 后采集：

| 项目 | 命令 | 记录 |
| --- | --- | --- |
| 分区 | `cat /proc/mtd` | 7 个分区名称/大小/erasesize |
| 内核日志 | `dmesg` | NAND/SPI/UBI/mtd-concat 信息 |
| UBI | `ubiinfo`、`mtdinfo -a` | PEB 数、坏块、卷 |
| 内存 | `free -m`、`cat /proc/iomem` | 0x93000000 窗口 |
| 网口 | `ip link`、`ethtool` | 哪些口可用 |
| 板名 | `cat /tmp/sysinfo/board_name` | `star,sg350h` |
| 升级工具 | `which sysupgrade`、`ls /lib/upgrade` | 是否存在 |
| 复位键 | `evtest` 或 gpio 工具 | gpio0 line0 |
| LED | `ls /sys/class/leds` | power/usb1/usb2 |
| 重启 | `reboot` | PSCI 是否正常 |

### 8.5 关键测试

1. **env 可写性**：按 7.2 定位并验证重启后保留。
2. **standalone 启动**：bootweb 测试镜像能否被 `bootm` 或 `go` 启动。
3. **MTD 读写**：在 `kernel1` 上做一次可回滚的擦写测试，确认 ECC/坏块路径。
4. **以太网下载**：zxboot 下 `tftpboot` 成功，记录所用网口和 PHY。
5. **initramfs 槽启动**：通过 TTL/TFTP 把 `initramfs-slot.bin` 写入 kernel1，重启，确认 initramfs 启动。
6. **Stage 2 升级**：在 initramfs 中手动执行 `sysupgrade -n`，确认能写 kernel1 + UBI 并启动正常 OpenWrt。
7. **`others` 候选区稳定性**：冷启动、正常启动、sysupgrade 前后对比 dump。
8. **双介质**：如果机器是 SPI-NAND，记录 strap 和驱动路径；有条件再测并行 NAND。

### 8.6 Go/No-Go 判定

必须全部满足才进入开发：

- [x] zxboot 能加载并启动 bootweb 测试镜像：`bootm 0x92FFFFC0 serve` 已验证。
- [x] env 可写，或存在等价的可重复注入方式：`saveenv` 已验证持久化。
- [x] `others` 尾部 256 KiB 可稳定使用：本机擦写/读回通过，仍需第二台确认。
- [x] MTD 读/擦/写/回读在 `kernel1` 上验证通过：坏块区域 2 MiB 已验证。
- [ ] zxboot 下以太网可下载。
- [ ] `initramfs-slot.bin` 能从 kernel1 启动。
- [ ] initramfs 内含 `sysupgrade`、`platform.sh`、`mtd/ubi/nand` 工具。
- [ ] Stage 2 `sysupgrade -n` 能完成并启动正常 OpenWrt。
- [ ] 原厂 Linux 的 MTD 擦写权限（仅零串口首次安装需要）。

任一关键项失败，暂停 bootweb 开发，先解决或回到 TTL/TFTP。

## 9. P0 通过后的开发阶段

### P1：机型化骨架

- 拆分 layout/board，新增 `BW_LAYOUT_ZXBOOT_UBI`、`BW_BOARD_SG350H`。
- F7005 迁移到新结构，60 项离线测试全部通过。
- 不改变 F7005 行为。

退出标准：F7005 回归通过，board/layout 表可列出 SG350H。

### P2：initramfs 模式

- `BW_UPDATE_INITRAMFS_STAGE`、`BW_PKG_INITRAMFS_SLOT`。
- 槽头/FIT/DTB 校验。
- kernel1 单目标写入、回读校验。
- 离线夹具与负例测试。

退出标准：离线测试覆盖槽格式、FIT、DTB、容量、坏块。

### P3：SG350H adapter 只读

- MTD 发现、以太网发现、HTTP 服务。
- 指纹门禁、env 只读展示（如已定位）。
- Reset/LED 板级配置。

退出标准：真机可打开页面，读取 MTD，显示 board/model/layout。

### P4：写入与 UI

- Stage 1 写入、重启。
- 页面文案区分“刷入恢复系统”和“刷入固件”。
- 失败不自动重启。

退出标准：真机完成 bootweb → initramfs。

### P5：真机回归

- 并行 NAND / SPI-NAND。
- Stage 2 `sysupgrade`。
- 断电/失败路径。
- Reset 键、LED、网口。

退出标准：完整流程可重复，失败可恢复。

## 10. 测试与回滚

### 10.1 离线

- 槽头正/负例：magic、CRC、FIT 大小、`rootfs_size != 0`、截断、超长。
- FIT/DTB 正/负例：缺 `conf@00080002`、错误 compatible、裸 `.itb`。
- kernel1 写入计划：单目标、容量上限、坏块。
- F7005 全量模式回归。

### 10.2 真机

- 只读模式：页面、MTD、eth。
- 写入模式：正常包、错误包、截断包。
- Stage 2：`sysupgrade -n` 成功/失败。
- 双介质。
- 断电模拟：擦除中断、写入中断。

### 10.3 回滚

- 保留 `boot`、`others`、`parameter tags`、`GN25L95_datas` dump。
- 保留原厂 kernel1 dump。
- 失败时通过 TTL/TFTP 恢复 initramfs 或原厂固件。
- bootweb 写入失败不自动重启，避免扩大故障。

## 11. 风险

| 风险 | 等级 | 影响 | 应对 |
| --- | --- | --- | --- |
| zxboot adapter ABI 未知 | 高 | bootweb 无法发现 MTD/eth | P0 dump + 反推；必要时只做只读 |
| env 不可写 | 高 | 无法注入 bootweb | `others` 注入点/其他方式；否则停止 |
| `others` 候选区被占用 | 高 | 无法持久存放 | kernel1 尾部一次性方案或停止 |
| kernel1 写断电 | 中 | 设备变砖 | 缩短窗口、回读校验、TTL 恢复 |
| initramfs 缺工具/网口 | 中 | Stage 2 无法升级 | P0 验证并调整包列表 |
| 双介质差异 | 中 | 只验证一种介质 | 两种 NAND 都测 |
| 指纹不匹配 | 低 | 拒绝写入 | 采集多台 base 哈希 |
| zxboot 签名校验 | 中 | initramfs 槽被拒 | P0 实测 |

## 12. 交付物

1. 本计划文档。
2. P0 探测报告：命令输出、分区 dump、哈希、坏块、env 定位、候选区稳定性。
3. `initramfs-slot.bin` 构建规则和样例。
4. bootweb 机型化与 SG350H 适配代码（P0 通过后）。
5. 离线/真机测试报告。

## 附录 A：探测命令清单

以下命令按实际 zxboot/initramfs 支持情况调整：

```text
# zxboot
version
bdinfo
printenv
help
nand info
md 0x10e10170 1

# env 定位（先备份）
setenv bw_probe 1
saveenv
reset

# standalone 测试（SG350H 为 XIP，uImage 头放 0x92FFFFC0，payload 在 0x93000000）
tftpboot 0x92FFFFC0 test.bin
bootm 0x92FFFFC0 serve
# 注意：go 命令不存在

# Linux/initramfs
cat /proc/mtd
dmesg
mtdinfo -a
ubiinfo
free -m
cat /proc/iomem
ip link
ethtool <iface>
cat /tmp/sysinfo/board_name
which sysupgrade
ls /lib/upgrade
```

## 附录 B：探测记录模板

```text
机器标识：
主板/型号：
NAND 介质：并行 / SPI
strap 0x10e10170：
zxboot 版本：
bdinfo relocaddr：
env 偏移/大小/可写：
boot 分区 SHA256：
others 分区 SHA256：
parameter tags 分区 SHA256：
GN25L95_datas 分区 SHA256：
kernel1 分区 SHA256：
坏块数量/位置：
zxboot 可用网口：
initramfs 可用网口：
initramfs 是否含 sysupgrade：
initramfs 是否含 platform.sh：
bootm standalone：通过（0x92FFFFC0 / 0x93000000）
go standalone：不存在
others 候选区 0x47C0000..0x4800000：稳定 / 被改写 / 与 env 重叠
Stage 2 sysupgrade：通过 / 失败
备注：
```

---

## 2026-12-05 定案：放弃 kexec 路线

**不是 `CONFIG_KEXEC` 没编进内核。** 打开后 legacy `kexec_load` 能加载
（`RC=0`、`kexec_loaded=1`），但 `kexec -f -e` 跳不过去：串口停在
`kexec_core: Starting new kernel`，initramfs 的 `/init` 一个字节都没写出去。
根因在 BL31 的 PSCI `CPU_OFF`（`machine_shutdown() → psci_cpu_die()`），
CPU1 热插拔也会挂死。参考 `sy1989/sg350h-bootweb` 的 2026-12-05 记录，
结论一致：**这台机器上 kexec 不通，先放弃这条路线。**

- 新内核（7.3.7 + `CONFIG_KEXEC=y`）已通过 bootweb service 写入 kernel1 并启动；
  `/proc/kallsyms` 中 `__arm64_sys_kexec_load` 为 `T`。
- `kexec_file_load`：加载成功（RC=0、`kexec_loaded=1`），执行后停在
  `kexec_core: Starting new kernel`，串口无新内核输出，设备挂死。
- legacy `kexec_load`（`kexec -c -l`）：同样加载成功，执行后同样挂死。
  => SG350H 上 kexec 跳转不可用，不能作为写 bootweb 的路径。
- `others`（mtd3）flags=`0x0`，MTD 层只读；OpenWrt 内不能直接 mtd 写 bootweb。
- kernel1 实际写入路径：bootweb service mode
  （U-Boot 下 `nand read 0x93000000 0x47C0000 0x40000; bootm 0x93000000 serve`），
  `POST /api/upload` 上传 raw FIT，`POST /api/confirm` 的 64 字符是**包 sha256**，
  不是 token。
- Stage 1 bootweb（132 KiB）仍走 U-Boot TFTP；14.7 MiB 的 kernel FIT 用 U-Boot TFTP
  会在传输中触发 Synchronous Abort，不要用 TFTP 刷 kernel。
- 菜单第 3 步对 SG350H 只读 `others` 默认提示 U-Boot TFTP；2026-12-05 晚
  已恢复 legacy kexec 分支，配合解锁过渡固件复测（结果待定）。
- SSH：SG350H initramfs 每次启动重新生成 host key，`accept-new` 会失败；
  已改为 `StrictHostKeyChecking=no` + `UserKnownHostsFile=/dev/null`。
- **2026-12-05 定案：放弃 kexec。** bootweb 走 U-Boot TFTP（132 KiB）；
  kernel1 走 bootweb service mode；要让 OpenWrt 内直写 `others`，需要解锁固件
  （DTS 去掉 `read-only`）后 `sysupgrade -n`。
- **2026-12-05 晚：** 已恢复 `boards.py` 的 SG350H kexec 字段和菜单第 3 步
  legacy kexec 分支，用解锁过渡固件复测；结果待定。在确认跳转成功前，
  `kexec-kit/Image-diag-sg350h`、`initramfs-sg350h-root/` 仍只作实验用途。
