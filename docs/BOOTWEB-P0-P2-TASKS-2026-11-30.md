# Bootweb 集成任务清单（P0–P2，共 11 项）

> 文档日期：2026-11-30
> 目的：把 bootweb 评审结论固化为可追踪任务，避免会话上下文丢失。
> 范围：`zte133-openwrt` 仓库 + 父级刷机项目（`docs/`、`flash-script/`）+ 同级 `bootweb/` 仓库。
>
> **2026-11-30 后续变更**：已改为第三方 5 分区布局——bootweb 移入 `others` 尾部 `0x4C0000`，kernel `0x700000`，ubi `0x1700000`。本文件中的 8 分区记录仅作历史，最新布局见 `bootweb/docs/F7005-THIRD-PARTY-ZTE133-ALIGN-20261130.md` 第 11.5 节。
>
> **2026-12-03 DTS 回退**：`zte133-openwrt` 已整体回退到 `2bd455ae2e`，F7005 DTS 恢复为 5 个实际分区（`u-boot`、`others`、`parameter tags`、`kernel`、`ubi`），没有 `whole flash`、`u-boot-env`、`bootweb` 节点。下文所有 8 节点 DTS、`whole flash`、6 分区以及 mtd5/mtd6/mtd7 编号均视为历史记录，不再作为当前操作依据。当前新编固件请按 5 节点处理，bootweb 仍写 `others` 尾部 `0x4C0000`。

## 0. 当前进度快照

| 项 | 状态 |
| --- | --- |
| 分区布局选型 | 已定：8 节点，bootweb 1 MiB @0x700000、kernel 16 MiB @0x800000、ubi 232 MiB @0x1800000（后改为 5 分区：bootweb @0x4C0000、kernel @0x700000、ubi @0x1700000） |
| 8 节点 DTS 草案 | 已完成并提交，实机 `/proc/mtd` 8 分区完全匹配 |
| 整机固件重编 | 已完成（initramfs 14 MB / sysupgrade 15 MB；FIT `config-1` 已确认） |
| bootweb 构建 | 已完成（指纹 `becab8d8…`，raw 126072 B，写入 `0x700000` 并回读 CRC 一致） |
| bootcmd 方案 | 已落地：FIT，`bootcmd='nand read 0x98000000 0x700000 0x100000; bootm 0x98000000; nand read 0x82000000 0x800000 0xf00000; bootm 0x82000000'`，`saveenv` 后重启验证成功 |
| cmdline 方案 | 方案 C 已实机验证：`/proc/cmdline` 无 `root=`，ubiblock 自动根，overlay 正常挂载 |
| bootcmd / 教程 / flash-script 偏移同步 | 已完成（bootcmd 0x800000、教程 mtd6/mtd7、脚本偏移） |
| bootweb 实机写能力 | **已验证**：RAM 入口、attach-write、root/dtb/kernel 三步写入均成功 |
| `bootweb.bin` 产物 | 已手工生成 17.2 MiB 并实机刷写成功；**尚未集成 Makefile** |
| 实机刷机结果 | 成功启动 ImmortalWrt 25.12.1 / Linux 7.3.6；mtd5=bootweb、mtd6=kernel、mtd7=ubi；rootfs 198 LEB，rootfs_data 1614 LEB（195.4 MiB），overlay 可用 178.7 MiB |
| 待处理 | ① `bootweb.bin` 加入 `pon-onus.mk`（含 UBI 生成器）；② 修 metadata `supported_devices` 重复；③ bootweb 报 `env needs_repair` 需查（不影响启动） |

涉及文件：

- DTS：`target/linux/zte/files/arch/arm64/boot/dts/zte/zx279133-zte-f7005mv3.dts`
- 内核配置：`target/linux/zte/zx279133/config-7.3`
- 镜像定义：`target/linux/zte/image/pon-onus.mk`
- 教程：`../docs/ZTE-ZXHN-F7005MV3-ImmortalWrt-刷机教程.md`
- 刷机脚本：`../flash-script/f7005_env.py`、`../flash-script/f7005_mtdrw.py`
- bootweb：`../../bootweb/docs/F7005-THIRD-PARTY-ZTE133-ALIGN-20261130.md`

状态图例：`待决策` / `待实现` / `已起草` / `未验证` / `已完成`

---

## 1. 任务总表

| ID | 优先级 | 任务 | 状态 | 是否阻塞刷机 |
| --- | --- | --- | --- | --- |
| P0-1 | P0 | bootweb 写路径实机验证（vendor adapter / NAND 擦写 / Reset 入口） | 部分验证（设备已有 write 构建，CRC 正常；写操作未实测） | 是 |
| P0-2 | P0 | 解决 `CONFIG_CMDLINE_FORCE` 与 bootweb bootargs 冲突 | 已决策（方案 C） | 否 |
| P0-3 | P0 | 8 分区布局落地：DTS + bootcmd + 教程/脚本编号与偏移同步 | **已废弃（2026-12-03 DTS 已回退到 2bd455ae2e，恢复 5 节点）** | 否 |
| P1-4 | P1 | 定义首次安装与旧布局迁移 SOP（含 bootweb 自身写入命令、回退） | 待实现 | 是 |
| P1-5 | P1 | 统一包体积上限并加构建期校验（文档 24 MiB vs 代码 250 MiB） | 待实现 | 是 |
| P1-6 | P1 | 处理 `rootfs_data` 预格式化 1614 LEB 的坏块/几何假设 | 待实现 | 否 |
| P2-7 | P2 | 统一 UBI 大小口径（232 / 233 / 234 MiB） | 待实现 | 否 |
| P2-8 | P2 | 处理 dtb 位于 kernel 分区尾部的边界（`KERNEL_SIZE` 16 MiB vs payload 15 MiB） | 待实现 | 否 |
| P2-9 | P2 | 实机确认 U-Boot 命令与加载地址（`nand read`/`mtd read`、0x98000000、bootm 返回） | 部分验证（nand read/bootm 可用；FIT 兼容性待验证） | 是 |
| P2-10 | P2 | 逐机指纹构建与 bootweb 自身更新/回滚流程 | 待实现 | 否 |
| P2-11 | P2 | 拆分 D840N 与 F7005 文档，消除混读风险 | 待实现 | 否 |

---

## 2. P0 任务

### P0-1 bootweb 写路径实机验证

**问题**

bootweb 源码当前不具备已验证的写 flash 能力：

- `bootweb/README.md` 明确写明尚未完成适配、没有修改设备分区或擦写设备；`.build/bootweb-unadapted.bin` 不能作为救援镜像。
- `bootweb/adapter/vendor_unverified.c` 为未验证适配层；写路径需要 `tools/build.py --vendor-ram --f7005-write-test` 才打开，否则 `capabilities=0`。
- `bootweb/docs/HARDWARE-TESTS-AND-ROLLBACK.md` 的实机门槛（RAM 环境、NAND 只读/擦写、Reset 入口、完整备份）全部未通过。

**任务**

1. 在真机 U-Boot 下确认可用的 RAM 执行环境、NAND 接口与保护区可读性。
2. 打开 F7005 写路径，完成单块擦写测试 → 多块 → kernel/dtb/root 完整写入。
3. 确认 Reset（gpio0 line4，低有效，按住 3 秒）触发行为，短按不得误触发。
4. 形成"写入前备份 → 写入 → 回读哈希 → 重启"的闭环记录。

**验收**

- 能完整写入 kernel、dtb、root 三个区域，逐段回读 SHA256 与源文件一致。
- 写入中断/断电后仍可再次进入 bootweb 并重刷。
- 有实机日志与哈希记录，才能把 bootweb 计入救援链。

---

### P0-2 解决 cmdline 冲突

**问题**

当前内核配置：

- `target/linux/zte/zx279133/config-7.3`：`CONFIG_CMDLINE_FORCE=y`，`CONFIG_CMDLINE="earlycon console=ttyAMA0,115200n8 rootfstype=squashfs ro rootwait"`（无 `root=`）。
- bootweb 文档要求 bootargs 由 U-Boot env 提供：`root=/dev/ubiblock0_0 rootfstype=squashfs ubi.mtd=ubi ubi.block=0,rootfs ro rootwait`，且 DTS `/chosen` 不带 `bootargs`。

`CMDLINE_FORCE=y` 会完全忽略 env 的 bootargs，因此 bootweb 文档中的 env 配置实际不生效。当前系统能启动是靠 UBI 自动 rootfs/ubiblock 补丁，不是靠 env。

**可选方案（需拍板）**

| 方案 | 做法 | 风险 |
| --- | --- | --- |
| A | 关闭 `CMDLINE_FORCE`，改由 U-Boot env 提供完整 bootargs | env 丢失/损坏时无法启动；需保证 bootcmd 同时恢复 bootargs |
| B | 保留 `CMDLINE_FORCE`，把 `root=/dev/ubiblock0_0 ubi.mtd=ubi ubi.block=0,rootfs` 写进 `CONFIG_CMDLINE` | 与现有自动 rootfs 逻辑需去重/验证；env 可写但被忽略 |
| C | 保留 FORCE，但把根设备交给自动探测，文档删除"必须 env bootargs"的要求 | 与 bootweb 文档不一致，需要同步改文档 |

**决策：采用方案 C（2026-11-30）**

依据 `patches-7.3/265-mtd-ubi-auto-rootfs-ubiblock.patch`：`rootfs` 卷 attach 且 `ROOT_DEV == 0` 时，内核自动把 `ubiblock` 设为根设备。因此保留 `CONFIG_CMDLINE_FORCE=y`、不改内核；`bootweb/docs/F7005-...md` 已删除"必须由 env 提供 bootargs"的要求，仅保留 `bootcmd`。

**验收**

- 冷启动能挂载 `ubi0:rootfs`，`/overlay` 正常。
- env 为空、env 错误、正常三种情况下行为可预测。
- `/chosen` 保持只有 `stdout-path`。

---

### P0-3 8 分区布局落地

> **已废弃（2026-12-03）**：8 节点 DTS 已随 `2bd455ae2e` 回退删除，当前 DTS 只有 5 个实际分区。本节仅作历史记录，不要再按 8 分区/mtd5/mtd6/mtd7 操作。

**已完成（草案）**

- DTS 已改为 8 节点：`whole flash`、`u-boot`、`u-boot-env`、`others`（临时名 `bootflags` 已弃用）、`parameter tags`、`bootweb`、`kernel`、`ubi`。
- 区间：bootweb 1 MiB @0x700000；kernel 16 MiB @0x800000；ubi 232 MiB @0x1800000（`0x1800000 + 0xE800000 = 0x10000000`）。
- 单独编译 DTB 成功，反编译核对 8 个节点顺序、label、reg、read-only 全部匹配。

**待完成**

1. U-Boot `bootcmd` 裸偏移 `0x700000` → `0x800000`（使用分区名 `mtd read kernel` 时可不改，但文档统一按裸偏移写）。
2. 教程门禁值：
   - `/proc/mtd` 变为 mtd5=bootweb、mtd6=kernel、mtd7=ubi；
   - `ubidetach -m 4` → `-m 7`；`ubiformat /dev/mtd4` → `/dev/mtd7`；
   - 预期 ubi 大小 `0e800000`。
3. `flash-script/f7005_env.py`、`flash-script/f7005_mtdrw.py`、父级 `README.md`、`docs/REVIEW-2026-11-30.md` 中的偏移/编号同步。
4. 重新编译整机固件并核对 `/proc/mtd`。

**验收**

- 实机 `/proc/mtd` 与 8 节点表逐行一致。
- bootweb 的 DTB 布局校验通过（bootweb 能进入服务，而不是拒绝启动）。
- Linux 正常启动、overlay 正常。

**重要约束**

kernel/ubi 偏移已改变，已刷旧布局的设备不能普通 `sysupgrade` 迁移，必须重走 TTL/initramfs + `ubiformat`。

---

## 3. P1 任务

### P1-4 首次安装与迁移 SOP

**问题**

- bootweb 文档只说"刷入 bootweb（写构建，用 `--f7005-base`）"，没有给出 U-Boot 下写入 `0x700000` 的可复制命令、校验方式与失败回退。
- 旧布局设备迁移、bootweb 自身升级都没有定义路径。

**任务**

1. 写清楚 bootweb 镜像从 TFTP/U 盘到 `0x700000` 的 U-Boot 命令（`nand write`/`mtd write`）、长度上限 1 MiB、回读校验。
2. 写清楚旧布局 → 新布局的迁移步骤：备份 → 改 env → TFTP initramfs → 核对 `/proc/mtd` → `ubiformat /dev/mtd7` → sysupgrade。
3. 明确失败回退：bootweb 损坏、kernel 损坏、UBI 损坏三种场景。
4. 产出检查清单，避免"网页上传一份 JSON 自行解锁"式绕过。

**验收**

- 一名未参与开发的人按文档可完成首次安装与回退。
- 每一步都有可验证的输出（哈希、`/proc/mtd`、bootweb 页面状态）。

---

### P1-5 统一包体积上限

**问题**

- 文档写"整包 ≤24 MiB（受设备端上传缓冲限制）"。
- 代码 `bootweb/include/bootweb.h` 的 `BW_MAX_UPLOAD=0x0FA10000`，约 250 MiB。
- 构建脚本只检查 squashfs ≤ `F7005_ROOTFS_BYTES=25141248`（24 MiB 卷），未检查整包。
- 整包 = kernel（≤15 MiB）+ dtb（≤64 KiB）+ UBI 容器（squashfs + `data.ubifs` 约 1.7 MiB + PEB 开销）。实测 7.5 MiB squashfs 生成的 UBI 约 9.96 MiB。

**任务**

1. 决定唯一上限：按设备端实际上传能力（250 MiB）还是按 24 MiB 设计约束。
2. 在构建期校验整包大小，超限直接失败。
3. 明确 squashfs 的实际上限（24 MiB 上限下约 14 MiB），并在文档中算清公式。
4. 产出 `bootweb.bin`（`pon-onus.mk` 增加镜像产物，root 成员必须是整块 UBI 容器）。

**验收**

- 构建产物大小与设备端限制一致，不会出现"能编出来但设备拒绝"。
- `bootweb.bin` 解包后 `CONTROL/kernel/dtb/root` 四个成员齐全且满足上限。

---

### P1-6 rootfs_data 预格式化假设

**问题**

`F7005_ROOTFS_DATA_LEBS := 1614` 按 232 MiB / 128 KiB PEB、无坏块计算：

- 总 PEB 1856；rootfs 静态卷 198 LEB；data 1614 LEB；layout 卷 2 PEB；
- 剩余约 42 PEB 作为坏块/磨损余量。

坏块超过余量，或实际几何与假设不一致时，预格式化 UBIFS 可能挂载失败，表现为"能启动但 overlay 不可用"。

**任务（三选一）**

1. 实测多台设备的坏块数量，确认 42 PEB 余量足够；
2. 改为首次启动由 fstools 标准格式化 `rootfs_data`（放弃预格式化）；
3. 构建时按实际 PEB 数动态计算 LEB 数并留固定余量。

**验收**

- 在至少有坏块的设备上，首次启动 overlay 能正常挂载并持久化配置。

---

## 4. P2 任务

### P2-7 统一 UBI 大小口径

- 现状：bootweb 文档 232 MiB；`bootweb/README.md` 写 234 MiB；旧教程/旧 DTS 为 233 MiB。
- 新 DTS 已采用 232 MiB（`0x0E800000`）。
- 任务：把 README、教程、评审文档全部改为 232 MiB，并注明 `0x1800000 + 0xE800000 = 0x10000000`。

### P2-8 dtb 位于 kernel 分区尾部

- dtb 写窗口 `0x1700000..0x1720000` 落在 kernel MTD（`0x800000..0x1800000`）内部。
- `KERNEL_SIZE := 16384k` 允许内核最大 16 MiB，但 bootweb 只接受 15 MiB payload。
- 风险：未来内核 >15 MiB 覆盖 dtb；`sysupgrade` 若整分区擦除会清掉 dtb。
- 任务：把构建上限对齐 15 MiB（或增加显式校验）；确认 `nand_do_upgrade` 只擦除实际需要块；在文档标注该共享区域。

### P2-9 U-Boot 命令与加载地址实机确认

- bootweb 文档 bootcmd 使用 `nand read`，本项目历史资料使用 `mtd read`。需在真机 `help` 确认可用命令，必要时提供 `mtd read` 版本。
- `0x98000000` 加载 1 MiB bootweb 与 U-Boot 重定位地址（约 `0x9EE5CB30`）的间隔需实测确认不被 bootweb 堆/栈覆盖。
- `bootm 0x98000000` 返回后 `;` 是否继续执行下一条 `nand read`，需在串口验证。

### P2-10 逐机指纹与 bootweb 自身更新

- 设备指纹为 flash `0x0..0x20000` 的 SHA256，编译进 bootweb；不匹配则拒绝启动。
- 后果：不能发布通用 `bootweb.bin`，必须逐台读取指纹后构建；发布流程需记录"设备 → 指纹 → 镜像哈希"。
- bootweb 自身（`0x700000`）如何更新、失败如何回退，文档未定义，需要与 P1-4 一起补。

### P2-11 拆分 D840N 与 F7005 文档

- `bootweb/README.md`、`SAFETY-AND-FORMATS.md`、`HARDWARE-TESTS-AND-ROLLBACK.md` 主要描述 SK-D840N；F7005 只有一份对齐文档，容易按错设备操作。
- 任务：拆分为独立设备文档，明确"已验证/未验证"，并指定 F7005 唯一权威来源。

---

## 5. 建议执行顺序

1. **P0-2 决策**（cmdline）——决定后续镜像行为，先拍板。
2. **P0-3 剩余同步**（bootcmd、教程、脚本编号）——保证布局自洽。
3. **P2-9**（U-Boot 命令/地址）——与 P0-3 一起在串口验证。
4. **P1-4**（安装/迁移 SOP）——形成可执行刷机链。
5. **P0-1**（bootweb 写能力实测）——在布局与 SOP 就绪后做。
6. **P1-5 / P1-6**（包体积与 overlay）——产出可上传的 `bootweb.bin`。
7. **P2-7 / P2-8 / P2-10 / P2-11**——文档与发布流程收尾。

## 6. 附注（不计入 11 项）

- bootweb 对 F7005 的 `root` 成员强制要求 `UBI#` 魔数且 128 KiB 对齐（`bootweb/src/package.c`）。官方 `sysupgrade.bin` 的 `root` 是裸 squashfs，**不能**直接用于 bootweb；README 中"同时接受官方 sysupgrade.bin 的 root 成员"的说法需要改为"接受成员名 `root`，但内容必须是 UBI 容器"。
- `bootweb.bin` 建议单独产出、单独命名，避免与 `sysupgrade.bin` 混用。

## 7. 实机 U-Boot 探测记录（2026-11-30）

通过 ESP32 ttylink（192.168.5.25）串口接入 F7005，设备当前已处于 8 分区布局，结论如下。

| 项 | 实测结果 |
| --- | --- |
| U-Boot | 2021.01 (Aug 09 2024)，`version` 可用；`echo` **不支持** |
| 命令 | `nand read/write/erase.part/read.raw`、`mtd list`、`fdt`、`crc32` 可用；`iminfo` 不可用 |
| NAND | 128 KiB 擦除块、2 KiB 页、OOB 128；`nand bad` 无坏块 |
| U-Boot mtdparts | 7 个分区（无 whole flash）：u-boot 3M、u-boot-env 128K、bootflags 2M、parameter tags 2M、bootweb 1M、kernel 16M @0x800000、ubi 232M @0x1800000 |
| bootweb | 0x700000 处为 legacy uImage，名称 `bootweb-write-f7005`，大小 124216 字节，数据 CRC `b792c698` 与头部一致 → 写能力构建已安装且完整 |
| kernel | 0x800000 处为 legacy uImage `ARM64 ImmortalWrt Linux-6.18.38`，大小 0x6f4170；头部 dcrc 与实测 CRC 不一致，但 `bootm` 仍能启动（该 U-Boot 未校验数据 CRC 或镜像被工具二次修改） |
| dtb | 0x1700000 处为有效 FDT，含 8 个分区节点，label/reg/read-only 与本仓库草案一致；额外带 `u-boot-env` 的 `nvmem-layout { ethaddr }` |
| 启动 | `reset` 后自动启动成功：`ubi0: attached mtd7 (name "ubi", size 232 MiB)`，1856 PEB、0 坏块，`ubiblock0_0` 挂载 rootfs |
| bootcmd | `nand read bootweb → bootm serve；nand read kernel 0xf00000 → nand read dtb → bootm 0x82000000 - 0x84000000`；无 zxboot 兜底 |
| Linux 侧 | 已启动到 `ImmortalWrt login:`；root 空密码与 `Zte521` 均失败，未有可用口令 |

**待确认的新差异**

1. 设备当前 kernel 是 legacy uImage + 外部 dtb；本仓库构建的是 FIT（`.itb`）。`bootm 0x82000000 - 0x84000000` 对 FIT 是否生效需在刷入前验证，建议刷入后把 bootcmd 改为 `bootm 0x82000000`（FIT 默认 config）。
2. 设备 DTB 的 `u-boot-env` 带 `nvmem-layout { ethaddr }`，本仓库 DTS 没有该节点；需确认 7.3.6 树里 MAC 的来源，避免刷入后 MAC 变化。
3. 设备 DTB 节点名（`bootflags@300000`、`kernel@800000` 等）与本仓库（`partition@...`）不同，但 label/reg/read-only 一致；bootweb 只比较这些字段。

## 8. 构建产物（2026-11-30）

| 文件 | 大小 | SHA256 |
| --- | --- | --- |
| `out/bootweb-f7005.bin`（raw payload） | 126072 B | `fcdf681d4ab5591618356a76809fc5d36dfe39ff5cc22eaf520edeff6ba3f3c0` |
| `out/bootweb-f7005.img`（uImage，写入 0x700000） | 126072 B + 头 | `f96c7b66544861958f396eee402e052ea57b31367f1eca1fe3a677d855dc7104` |
| `out/immortalwrt-...-initramfs.itb` | 14 MB | `5e3615491b1f2a63a4314758bcf15a67fc8dba62944e88ae5e70cdf43d15f779` |
| `out/immortalwrt-...-squashfs-sysupgrade.bin` | 15 MB | `5008b8a14cad6ac060caa0a3f9cce24c9ce0c954e583c0687c0246ff51be9680` |

- bootweb 指纹取自现有构建产物中的 `BW_BASE_F7005`：`becab8d8baae720bfd80600863f9272bf2431632aa5245935bc27df861539ae0`。
- 新内核 FIT 已确认 `configurations { default = "config-1"; }`，因此 `bootm 0x82000000` 可直接启动。
- **注意**：设备当前 kernel 仍是 legacy uImage；在刷入 FIT sysupgrade 之前不要先改 env 的 bootcmd，否则现有系统无法启动。正确顺序是先写 kernel/ubi，再改 bootcmd。

