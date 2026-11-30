# ZTE ZXHN F7005MV3 — ImmortalWrt 免拆刷机

本仓库记录 ZTE ZXHN F7005MV3（ZX279133，ARM64）在**不拆机、只用 telnet** 的前提下刷入 ImmortalWrt 的完整方案、脚本和实机验证记录。

正常路径免拆；失败路径仍需要 TTL 救砖，所以“免拆”指正常流程，不是零风险。

## 仓库内容

```text
F7005MV3-openwrt/   固件（initramfs / sysupgrade）与原始教程 docx/md
flash-script/       刷机脚本、评审文档
  f7005_menu.py     交互式菜单（推荐入口）
  f7005_env.py      U-Boot env 读写工具
  f7005_mtdrw.py    telnet + mtdrw 底层工具
  zteonu_telnet.py  开启/固化 telnet（设备未开启 telnet 时用）
  REVIEW-telnet-flash.md  方案评审、实测证据、风险
mtdrw/              板上使用的 mtdrw 二进制及说明
```

固件约 74 MiB，推送到远程仓库前请确认仓库大小限制或使用 Git LFS。

### 固件版本

| 用途 | 文件 | 大小 | sha256 |
| --- | --- | --- | --- |
| initramfs（临时内存系统） | `ZWRT-Beta-1.3.0-...-initramfs.itb` | 40,924,236 B（39.03 MiB） | `2ecbf556…d518175` |
| sysupgrade（最终系统） | `ZWRT-Beta-1.4.0-...-squashfs-sysupgrade.bin` | 36,229,421 B（34.55 MiB） | `a5d39d3f…b8a9342` |

当前仓库使用 **1.3.0 initramfs + 1.4.0 sysupgrade**：initramfs 只负责进入内存系统，最终写入的是 1.4.0 固件。

## 开启 telnet（设备未开启时）

如果设备还没有 telnet，可以先用 `flash-script/zteonu_telnet.py` 通过 ONU 的 Web/工厂模式接口开启。它支持只开临时 telnet，也可以固化（`--solidify restart`，不重启设备）。

依赖 AES：

```bash
cd flash-script
python3 -m pip install pycryptodome
```

常用命令（账号密码和设备 MAC 换成你自己的）：

```bash
# 只开临时 telnet
python3 zteonu_telnet.py --ip 192.168.1.1 \
    --user <Web管理员账号> --pass '<Web管理员密码>' \
    --mac <ONU MAC> --adapt

# 开启并固化 telnet（root/Zte521，不重启设备）
python3 zteonu_telnet.py --ip 192.168.1.1 \
    --user <Web管理员账号> --pass '<Web管理员密码>' \
    --mac <ONU MAC> --adapt --solidify restart

# 图形界面（可选）
python3 zteonu_telnet.py serve --listen 127.0.0.1:8088
```

说明：

- `--adapt` 使用移动版工厂模式默认账号；电信/联通等版本请传实际的 Web 管理员账号密码，或去掉 `--adapt`；
- `--mac` 填光猫背面的 MAC，握手需要；
- 成功后用 `telnet 192.168.1.1` 验证，默认 `root / Zte521`；
- 不同固件版本可能失败，脚本只应在自己的设备上使用；
- `--solidify reboot` 会重启光猫，业务会短暂中断。

telnet 可用后，继续下面的“快速开始”。

## 刷机原理

### 1. 分区布局

设备 NAND 共 256 MiB，擦除块 128 KiB。原厂与最终 OpenWrt 布局对比如下：

| 偏移 | 大小 | 原厂 | 最终 ImmortalWrt |
| --- | --- | --- | --- |
| `0x0000000` | 3 MiB | u-boot | u-boot（保留） |
| `0x0300000` | 2 MiB | others | others（保留） |
| `0x0500000` | 2 MiB | parameter tags | parameter tags（保留） |
| `0x0700000` | 16 MiB | wlan / usercfg / middle | kernel |
| `0x1700000` | 233 MiB | kernel1 / rootfs1 / kernel2 / rootfs2 | ubi（rootfs + overlay） |

`/proc/mtd` 中 `mtd0` 是整片 256 MiB，`mtd1` 是 u-boot，`mtd2` 是 others，`mtd3` 是 parameter tags。脚本统一用 `/dev/mtd0` + 绝对偏移，避免分区编号差异。

原厂没有 `mtdparts`，启动靠 `bootcmd=zxboot`；新内核的 DTB 使用固定分区，因此必须先把内核放到 `0x700000`、UBI 放到 `0x1700000`。

### 2. 为什么要先引导 initramfs

- 原厂系统没有 `sysupgrade`，也不能在线重建 UBI；
- 当前 initramfs（1.3.0）是 39.03 MiB，**放不进 16 MiB 的 kernel 槽**；
- 设备 `kernel2` 槽有 40 MiB，正好可以临时存放 initramfs。

因此流程是：telnet 把 initramfs 写进 `kernel2 @0x3F00000` → 改 U-Boot `bootcmd` 引导它 → 在内存系统里执行 `ubiformat` + `sysupgrade`。

### 3. bootcmd 设计

目标：第一次重启进 initramfs；`sysupgrade` 写完正式 kernel 后，同一条 `bootcmd` 能直接进正式系统，不需要二次改 env。

```text
mtd read spi-nand0 0x88000000 0x700000 0x1000000; bootm 0x88000000#config-1; mtd read spi-nand0 0x88000000 0x3f00000 0x2800000; bootm 0x88000000#config-1; zxboot
```

- `;` 顺序执行：`bootm` 成功不会返回，失败才继续下一段；
- 第一段读正式 kernel 槽，刷机前是原厂数据，`bootm` 失败；
- 第二段读 `kernel2`，引导 initramfs；
- 最后 `zxboot` 是保险丝，只在 kernel1 还完整时有效；
- 该 U-Boot 不支持 `||`，不要改回 `||`。

env 位于 u-boot 分区 `mtd1` 的尾部、绝对偏移 `0x280000`，128 KiB，单副本：

- `[0:4]` 为**小端 CRC32**，覆盖后 `0x1FFFC` 字节；
- 数据区为 `key=value\0`，双 NUL 结束，其余补 `0x00`。

### 4. 单向窗口

`ubiformat /dev/mtd4` 会同时擦掉原厂 `kernel1/rootfs1/kernel2/rootfs2`。执行到这一步后，失败只能靠 TTL/编程器和事先备份恢复。

## 前置条件

- 设备已开启 telnet（未开启时先看“开启 telnet”一节）：`root / Zte521`（脚本内置，公开仓库前建议改为参数）；
- 主机与设备在同一网段（默认 `192.168.1.0/24`）；
- Python 3.10+；
- TTL 串口作为失败保险；
- 在 initramfs 刷机前尽量准备可用的原厂备份。

如果脚本运行在受限沙箱中，设备回连主机的 HTTP 端口会被拦截。此时请把 `flash-script` 放到普通终端执行，或授予非沙箱权限。

## 快速开始

```bash
cd flash-script
python3 f7005_menu.py
```

菜单按步骤引导，任何一步都可以单独重跑：

| 步骤 | 内容 | 说明 |
| --- | --- | --- |
| 1 | 自检/巡检 | 检查镜像、telnet、`/proc/mtd`、空间 |
| 2 | 备份 env | 备份到 `back/env.orig.<时间>.bin`，并计算 u-boot 3 MiB 指纹；选择 `1`（已有全片备份）或 `2`（无备份，接受风险） |
| 3 | 上传 initramfs | 单次 `wget` 到 `/upgtempfile/initramfs.bin`，每 0.5 秒轮询文件大小显示进度 |
| 4 | 写 kernel2 | 擦 `0x3F00000` 起 40 MiB，按 2 MiB 分块写入并显示进度，最后回读 md5 |
| 5 | 写 bootcmd | 写前自动备份当前 env，写入后回读校验 CRC |
| 6 | 重启 | 等待 `80/22/7681`，浏览器打开 `http://192.168.1.1` 上传 1.4.0 sysupgrade |

第 6 步之后由用户在浏览器里完成 sysupgrade，脚本不再介入。

### 刷机时需要注意

- 第 4 步只覆盖 `kernel2`，`kernel1/rootfs1` 不动，仍可用 `zxboot` 回原厂；
- 第 5 步 env 是单副本，写坏就没有自动回退；
- 第 6 步进入 initramfs 后，先确认 `/proc/mtd` 是 `kernel=01000000`、`ubi=0e900000`，再刷固件；
- `ubiformat`/`sysupgrade` 期间不要断电。

## 命令行工具

### f7005_menu.py

推荐入口，封装了 telnet 登录、上传、写入、校验的完整流程。

### f7005_mtdrw.py

只做 telnet 能可靠完成的事，所有写操作都需要 `--i-have-ttl`。

```bash
python3 f7005_mtdrw.py probe
python3 f7005_mtdrw.py upload ./initramfs.itb /upgtempfile/initramfs.bin
python3 f7005_mtdrw.py erase 0x3F00000 0x2800000 --i-have-ttl
python3 f7005_mtdrw.py write 0x3F00000 /upgtempfile/initramfs.bin \
    --len 40924236 --erase --i-have-ttl
python3 f7005_mtdrw.py read 0x3F00000 0x2800000
python3 f7005_mtdrw.py write-initramfs ./initramfs.itb --i-have-ttl
python3 f7005_mtdrw.py write-kernel ./kernel.bin --i-have-ttl
```

### f7005_env.py

```bash
python3 f7005_env.py show                  # 解析并校验 env
python3 f7005_env.py backup                # 备份到 back/
python3 f7005_env.py set-bootcmd           # 预览默认 bootcmd
python3 f7005_env.py set-bootcmd --write --i-have-ttl
python3 f7005_env.py restore back/env.orig.<时间>.bin --write --i-have-ttl
```

写操作会先备份当前 env，写完回读 md5 和 bootcmd。

### mtdrw

板上二进制，接口见 [mtdrw/README.md](mtdrw/README.md)。

```text
mtdrw <erase|write|read|info> <dev> [off] [len] [file]
```

注意：`write` 不擦除；`erase` 的偏移和长度必须是 erasesize 整数倍；U-Boot 等只读分区在内核侧不可写。

## 回退与救砖

| 阶段 | 回退方式 |
| --- | --- |
| 第 4 步后、第 5 步前 | 重启仍进原厂；`kernel1` 未动 |
| 第 5 步后、`ubiformat` 前 | `f7005_env.py restore back/env.orig.*.bin --write --i-have-ttl`，或 `set-bootcmd --value zxboot` |
| `ubiformat` 之后 | TTL/编程器 + 原厂全片备份 |

脚本只备份 env 和计算 u-boot 指纹，**不自动做 256 MiB 全片备份**。如 initramfs 的 SSH 可用，可在刷机前拉取：

```bash
ssh root@192.168.1.1 'dd if=/dev/mtd0 bs=64k' > back/mtd0.orig.bin
ls -l back/mtd0.orig.bin      # 应为 268435456
```

## 已验证 / 未验证

已在本机实机验证：

- telnet 登录、`/proc/mtd`、`/upgtempfile` 空间；
- env 解析、CRC 校验、同内容擦写后 md5 不变（mtd1 可写）；
- 单次 `wget` 上传 39 MiB 约 8–9 秒，sha256 一致；
- 上传进度轮询、2 MiB 分块 `dd`/`mtdrw` 逻辑；
- 菜单第 1、2 步。

**尚未在真机执行：**

- 第 4 步真正写 kernel2；
- 第 5 步写入新 bootcmd 并验证 `bootm` 失败后能否返回（回退是否生效）；
- initramfs 启动、浏览器访问与 sysupgrade 全流程。

第一次执行第 4–6 步时，请保持 TTL 可用，并记录 `/proc/mtd`、回读 md5 和启动日志。

## 风险

1. `bootm` 对坏镜像必须返回失败，`;` 后面的回退才会执行；如果直接复位，回退不生效。
2. env 单副本 128 KiB，写坏只能 TTL。
3. `ubiformat` 后原厂 kernel1/2 被擦除，没有全片备份就无法软件回退。
4. 光猫属于运营商资产，拆机/刷机可能影响保修、PON 认证和业务下发，请自行确认合规性。
5. 脚本内硬编码了设备地址和 telnet 密码，公开仓库前建议改为环境变量或命令行参数。

## 相关文档

- [原始刷机教程（Markdown）](F7005MV3-openwrt/ZTE-ZXHN-F7005MV3-ImmortalWrt-刷机教程.md)
- [Telnet 方案评审](flash-script/REVIEW-telnet-flash.md)
- [mtdrw 使用说明](mtdrw/README.md)
