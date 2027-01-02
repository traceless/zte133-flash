# ZTE ZXHN F7005MV3 — ImmortalWrt 免拆刷机

> [F7015MV3 移动版 N19 专用说明](flash-script/f7015mv3/README.md) · 一台已装 ZWRT 的 N19 样机通过 BootWeb 网页接口直刷实测，仍属实验功能，请勿套用 F7005 的镜像或安装步骤。
> 在仓库根目录运行 `python3 flash-script/f7015_stock.py` 进入中文菜单，可自动备份、预检和安装 BootWeb。需 Python 3.11+ 和已授权的原厂 root Telnet。新菜单和原厂首次安装直刷版仍待实机验证。

本仓库记录 ZTE ZXHN F7005MV3（ZX279133，ARM64）刷入 ImmortalWrt 的完整方案、脚本和实机验证记录。

目前分三层：

1. **bootweb 网页刷机（日常主路径，已实机验证）**：U-Boot 先进入 bootweb，电脑访问 `192.168.9.1` 上传刷机包，由 bootweb 写入 rootfs/kernel。
2. **telnet/SSH bootstrap（一次性，未完成真机验证）**：原厂用 telnet、OpenWrt 6 分区用 SSH，写 bootweb 到 others 尾部并更新 `bootcmd`；OpenWrt 5 分区通过 `kexec` 临时诊断内核写入，不需要先升级到 6 分区。
3. **TTL + initramfs（兜底）**：bootweb/env/kernel 出问题时，按教程用 TFTP initramfs 救砖。

三层最终都是 `kernel 16 MiB + ubi 233 MiB`；失败路径仍需要 TTL 救砖，所以“免拆”指正常流程，不是零风险。

> **2026-12-12 基线已同步 upstream**：`zte133-openwrt` 已 fast-forward 到最新主线，F7005 DTS 仍为 5 个实际分区（`u-boot`、`others`、`parameter tags`、`kernel`、`ubi`），没有 `whole flash`、`u-boot-env`、`bootweb` 节点。用当前源码新编的固件请按 **5 分区**处理，bootstrap 走 `kexec`；不要按 6 分区/`whole flash` 流程操作。不要再回退到旧提交，直接使用主线即可。

## 仓库内容

```text
bootweb/            bootweb 源码、F7005 对齐文档、构建工具
zte133-openwrt/     OpenWrt 源码（独立 git 仓库，origin=codeup）
out/                本次构建产物（固件、bootweb 程序与刷机包）
docs/               刷机教程、评审与任务文档
flash-script/       bootstrap / TTL 兜底脚本
  bootweb_menu.py   一次性 bootstrap 菜单（多机型；telnet/SSH）
  bootweb_env.py    U-Boot env 读写工具（--board）
  bootweb_mtdrw.py  telnet/SSH + mtdrw 底层工具（bootstrap / 兜底）
  boards.py         机型表（F7005MV3 / SG350H / G7716V6，新增机型只改这里）
  zteonu.py  开启/固化 telnet（设备未开启 telnet 时用）
  aes_ecb.py        纯 Python AES-ECB，供 zteonu.py 使用
  tftp_server.py    极简 TFTP 服务端（U-Boot tftpboot 用）
mtdrw/              板上使用的 mtdrw 二进制及说明
```

刷机包约 17 MiB，完整固件约 15 MiB。

### 固件版本

本次实机验证的产物（ImmortalWrt 25.12.1 / Linux 7.3.6，目标 `zte_f7005mv3`）：

| 用途 | 文件 | 大小 | sha256 |
| --- | --- | --- | --- |
| bootweb 程序（裸数据） | `bootweb-f7005.bin` | 153,912 B | `8acaf435…59e028d5` |
| bootweb 程序（uImage，写 others 尾部 `0x4C0000`） | `bootweb-f7005.img` | 153,976 B | `1b1f4005…bba12684` |
| bootweb 程序（uImage 副本，写 others 尾部 `0x4C0000`） | `f7005/bootweb-f7005-ubi.img` | 153,976 B | `1b1f4005…bba12684` |
| bootweb 网页刷机包 | `...-bootweb.bin` | 17,234,181 B（16.44 MiB） | `3d20c429…e0514fda` |
| initramfs（TFTP 救砖/临时系统） | `...-initramfs.itb` | 14,306,608 B（13.64 MiB） | `5e361549…d15f779` |
| sysupgrade（Linux 侧升级 / bootweb 通用） | `...-squashfs-sysupgrade.bin` | 14,817,579 B（14.13 MiB） | `5d07fb42…b5863c49` |

`bootweb.bin` 与 `sysupgrade.bin` 现在可以共用同一份标准 `sysupgrade.bin`：bootweb 遇到裸 squashfs root 会现场生成 `rootfs.ubi`，遇到预构建 UBI 则原样写入。Linux 侧 `sysupgrade` 继续使用同一份包。

> `out/bootweb-f7005.img` 与 `out/bootweb-f7005-ubi.img` 当前是字节相同的副本（sha256 均为 `1b1f4005…bba12684`）；`-ubi` 只是便于 bootstrap 引用，不代表额外功能。页面“设备信息”里的“版本”字段显示 bootweb 版本（当前 `2026.12.23-6`）。从 `2026.12.22` 起 bootweb 可在网页里更新自己：只接受同型号的 bootweb `.img`，擦写自己的 256 KiB 槽并回读校验，不需要重新拆机或连 telnet；`2026.12.22-2` 增加 `GET /api/bootweb`，写入前可先下载当前槽位作回滚副本（尾部擦除态自动裁掉）。`2026.12.23-6` 修复了镜像漏编设备指纹导致“能启动但 192.168.9.1 无响应”的问题：构建时必须传 `--f7005-base`，否则 `bw_serve` 会在监听前 fail closed；同版重排网页：设备信息常显、固件更新与 bootweb 维护分标签页、日志折叠且失败自动展开；并修复了评审发现的三个问题：线性分区（kernel）擦除失败改为中止而不再跳块移位、状态接口对镜像名做 JSON 转义、固件上传时清掉已暂存的 bootweb 镜像。`2026.12.24-2` 增加“内存启动”：上传 initramfs.itb 到 RAM `0x88000000`（上限 96 MiB），由 bootcmd 的 `bootm 0x88000000` 启动，全程不写 NAND；bootweb 正常退出时会清掉 FIT 头，避免热重启残留的旧镜像被误启动。

## 开启 telnet（设备未开启时）

如果设备还没有 telnet，可以先用 `flash-script/zteonu.py` 通过 ONU 的 Web/工厂模式接口开启。它支持只开临时 telnet，也可以固化（`--solidify restart`，不重启设备）。

`zteonu.py` 内置纯 Python AES-ECB（`aes_ecb.py`），只依赖 Python 标准库，不需要再安装 pycryptodome。

常用命令（账号密码和设备 MAC 换成你自己的）：

```bash
# 只开临时 telnet
python3 zteonu.py --ip 192.168.1.1 \
    --user <Web管理员账号> --pass '<Web管理员密码>' \
    --mac <ONU MAC> --adapt

# 开启并固化 telnet（root/Zte521，不重启设备）
python3 zteonu.py --ip 192.168.1.1 \
    --user <Web管理员账号> --pass '<Web管理员密码>' \
    --mac <ONU MAC> --adapt --solidify restart

# 不带参数：启动图形界面（默认 0.0.0.0:8088，无鉴权，仅可信局域网）
python3 zteonu.py

# 显式启动图形界面
python3 zteonu.py serve

# 用默认参数尝试开启临时 telnet（192.168.1.1，telecomadmin/nE7jA%5m）
python3 zteonu.py telnet
```

说明：

- `--adapt` 使用移动版工厂模式默认账号；电信/联通等版本请传实际的 Web 管理员账号密码，或去掉 `--adapt`；
- `--mac` 填光猫背面的 MAC，握手需要；
- 成功后用 `telnet 192.168.1.1` 验证，默认 `root / Zte521`；
- 不同固件版本可能失败，脚本只应在自己的设备上使用；
- `--solidify reboot` 会重启光猫，业务会短暂中断。

telnet/SSH 可用后：日常刷机看“刷机原理 → 3. bootweb 网页刷机”，首次安装看“一次性 bootstrap”。

## 刷机原理

### 1. 分区布局

设备 NAND 共 256 MiB，擦除块 128 KiB。当前 ImmortalWrt DTS 采用 5 个实际分区，不提供 `whole flash` 整片视图：

| 偏移 | 大小 | 原厂 | 当前 ImmortalWrt（5 分区） |
| --- | --- | --- | --- |
| `0x0000000` | 3 MiB | u-boot | u-boot（只读；env 在 `0x280000`，不单独建节点） |
| `0x0300000` | 2 MiB | others | others（只读；前 4 KiB 原厂数据，尾部 256 KiB 放 bootweb） |
| `0x0500000` | 2 MiB | parameter tags | parameter tags（保留，只读） |
| `0x0700000` | 16 MiB | wlan 余段 / usercfg / middle / kernel1 前段 | kernel |
| `0x1700000` | 233 MiB | kernel1 余段 / kernel2 / osgi / plugin_data | ubi（rootfs + overlay） |

`/proc/mtd` 只有 5 个节点：`mtd0` u-boot、`mtd1` others、`mtd2` parameter tags、`mtd3` kernel、`mtd4` ubi。bootweb 位于 others 尾部 `0x4C0000..0x500000`（others 内偏移 `0x1C0000`），env 位于 u-boot 内 `0x280000`。

由于没有 `whole flash`，普通 OpenWrt 不能按绝对偏移写前三个只读分区；bootstrap 使用 kexec 诊断内核写入 bootweb/env。原厂和带 `whole flash` 的旧 6 分区固件仍可直接按绝对偏移写。

> 2026-11-30 起 mtd label 由临时名 `bootflags` 改为原厂 `others`；bootweb 只接受 `others`，旧包需重新构建。
>
> **2026-12-03**：之前 8 节点/带 `whole flash` 的 DTS 已随 `2bd455ae2e` 回退删除，上表是当前唯一布局。

原厂没有 `mtdparts`，启动靠 `bootcmd=zxboot`；新内核的 DTB 使用固定分区，因此必须先把内核放到 `0x700000`、UBI 放到 `0x1700000`。

### 2. 启动链路（bootweb + FIT）

当前实机使用的 `bootcmd`：

```text
nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000;
nand read 0x88000000 0x700000 0x1000000; bootm 0x88000000
```

- 第一段把 `bootweb`（256 KiB @`0x4C0000`，others 尾部）读到 `0x93000000` 并执行；不按 Reset 时 bootweb 立即返回，继续下一段；
- 第二段读 `kernel`（FIT @`0x700000`）到 `0x88000000`，与内核解压区（`0x80200000` 向上）和 `fdt_high=0x84000000` 隔离，16 MiB 上限时也不会覆盖 FIT 源；FIT 内含 DTB，`bootm` 不需要额外参数；
- 该 U-Boot 不支持 `||`，只能用 `;` 顺序执行；也不支持 `nand erase.part`（mtdparts 未编入）。

进入 bootweb：

- 上电时按住 Reset 3 秒；
- 或串口执行 `nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000 serve`。

> `bootm` 会改写内存里的镜像；执行过一次普通 `bootm` 后必须重新 `nand read`，否则再带 `serve` 会报 `Wrong Image Format`。

### 3. bootweb 网页刷机（预构建 UBI 与 squashfs 现场生成均已实机验证）

bootweb 启动后设备地址为 `192.168.9.1`，电脑设为 `192.168.9.2/24`。

刷机包是普通 USTAR tar，目录 `sysupgrade-zte_f7005mv3/`，成员固定四个：

| 成员 | 要求 |
| --- | --- |
| `CONTROL` | 恰好 `BOARD=zte_f7005mv3\n` |
| `kernel` | FIT，≤16 MiB |
| `dtb` | 可选；5 分区表（whole flash 可有可无），仅用于校验 |
| `root` / `rootfs.ubi` | 裸 squashfs（标准 `sysupgrade.bin`）或预构建 `UBI#` 容器 |

`root` 是裸 squashfs 时，bootweb 在设备内存里按 libubigen 的格式**流式**生成 `rootfs.ubi`：逐 PEB 生成并写入，不再需要把整份 UBI 放进 RAM，因此整包只受 120 MiB 上传缓冲限制。`rootfs` 静态卷按 squashfs 实际大小取整到 LEB（约 59–60 LEB），`rootfs_data` 动态卷使用剩余空间（预留 42 PEB 给坏块，首启由 fstools 格式化）。生成参数：PEB 131072、page 2048、LEB 126976；7.5 MiB rootfs 对应约 60 LEB，`rootfs_data` 约 1760 LEB。整包末尾必须带 fwtool 元数据；生成流仍走原有跳坏块写入路径。预构建 `rootfs.ubi`（198 LEB/1614 LEB）仍按原方式写入。

网页/脚本流程：

1. `GET /api/state` 取 64 位 `token`，同时返回 `upload_capacity` 与 `max_squashfs_package`（均约 120 MiB，流式生成 UBI 不再占用额外缓冲）；
2. `POST /api/upload`，头带 `X-Bootweb-Token`，body 为整包；必须禁用 `Expect: 100-continue`；
3. 校验通过后状态为 `ready`，返回 `id`、`sha256` 和写入计划；
4. `POST /api/confirm`，body 为 `<id>\n<sha256>\n`；
5. 轮询 `/api/state` 到 `success`，再 `POST /api/reboot`。

F7005 写入顺序为 **rootfs.ubi → kernel**（D840N 仍为 rootfs.ubi → dtb → kernel）；root 会擦除整个 233 MiB UBI 区。

> 标准 `sysupgrade.bin` 现在可以直接给 bootweb：root 是裸 squashfs 时，bootweb 会现场生成 UBI 容器；也仍然接受预构建的 `rootfs.ubi`。Linux 侧 `sysupgrade` 行为不变。

旧 8 分区布局的实机结果：`mtd5=bootweb`、`mtd6=kernel`、`mtd7=ubi`；`rootfs_data` 1614 LEB，overlay 可用 178.7 MiB；系统为 ImmortalWrt 25.12.1 / Linux 7.3.6。旧 6 节点 DTB（额外带 `whole flash` 视图）实测：`mtd2=others`、`mtd4=kernel`、`mtd5=ubi`；rootfs 60 LEB、rootfs_data 1760 LEB（213.1 MiB），overlay 195.0 MiB、可用 190.2 MiB。当前回退后的 5 节点 DTB 编号整体前移一位：`mtd1=others`、`mtd3=kernel`、`mtd4=ubi`。

### 4. 本次接入遇到的问题

1. **TFTP 69 端口需要 root**：普通用户无法绑定 UDP 69，本次用 `sudo python3 flash-script/tftp_server.py out 69`。
2. **`nand erase.part` 不可用**：该 U-Boot 未编入 mtdparts 支持，写 bootweb 需用裸偏移 `nand erase 0x4c0000 0x40000` + `nand write 0x93000000 0x4c0000 0x214c0`，再 `nand read 0x93000000 0x4c0000 0x40000; crc32 0x93000000 0x214c0`（应为 `0x72ebdb2a`）。
3. **`bootm ... serve` 必须用新读入的镜像**：先执行普通 `bootm` 会改写 RAM，第二次 bootm 报 `Wrong Image Format`。
4. **fwtool CRC 口径**：bootweb 校验的是 `crc_run(..., 0xffffffff)`（无最终取反），不是标准 zlib 值；手工追加会 CRC mismatch，应使用 OpenWrt `staging_dir/host/bin/fwtool -I <meta.json> <tar>`。
5. **metadata 设备列表重复**：OpenWrt `append-metadata` 生成重复的 `zte,f7005mv3`；bootweb 现容忍完全相同的重复项，无需手工去重（缺失或冲突仍拒绝）。
6. **bootweb 报 `env needs_repair`**：`crc_ok/version_ok` 为 false，但 `bootcmd` 实际生效、系统正常启动；后续需核对 env 读取口径，避免误触发 env 修复覆盖 bootcmd。

### 5. env 位置与格式

env 位于 u-boot 分区 `mtd1` 的尾部、绝对偏移 `0x280000`，128 KiB，单副本：

- `[0:4]` 为**小端 CRC32**，覆盖后 `0x1FFFC` 字节；
- 数据区为 `key=value\0`，双 NUL 结束，其余补 `0x00`。

### 6. 单向窗口

`ubiformat /dev/mtd4`（当前 5 节点 DTB；旧 6 节点 DTB 为 `/dev/mtd5`，`0x1700000..0x10000000`，233 MiB）会同时擦掉原厂 `kernel1/rootfs1/kernel2/rootfs2` 及 osgi1/osgi2/plugin_data。执行到这一步后，失败只能靠 TTL/编程器和事先备份恢复。

## 前置条件

- 日常刷机：电脑设为 `192.168.9.2/24`，能访问 bootweb 的 `192.168.9.1`；
- bootstrap：
  - 原厂：telnet 已开启（未开启时先看“开启 telnet”一节），`root / Zte521`（脚本内置）；
  - OpenWrt 6 分区：SSH 可用，建议先 `ssh-copy-id root@192.168.1.1`；没有密钥时会交互提示输入密码（需 `sshpass`，或系统有 `setsid` 时走 OpenSSH askpass），也可 `export F7005_SSH_PASS=...`；
  - 首次运行会自动创建 `flash-script/.env`，可配置 `F7005_HOST`、`F7005_SSH_PORT`、`F7005_SSH_USER`；连接方式仍由菜单每次询问，避免固定为 SSH 后无法回到 telnet；
  - 首次密码登录成功后，密码会缓存到内存并写回 `.env`（权限 `0600`，已被 gitignore），后续不再重复提问；`.env` 是明文密码文件，不要提交或外传；
  - 主机与设备同在 `192.168.1.0/24`；
- Python 3.10+；
- TTL 串口作为失败保险；
- 刷机前尽量准备可用的原厂备份。

如果脚本运行在受限沙箱中，设备回连主机的 HTTP 端口会被拦截。此时请把 `flash-script` 放到普通终端执行，或授予非沙箱权限。

## 一次性 bootstrap：安装 bootweb（多机型）

设备已装 bootweb 且 `bootcmd` 正确时跳过本节，直接走上面的 bootweb 网页刷机。
本流程需要 telnet（原厂）或 SSH（OpenWrt），bootweb 不能安装自己。

```bash
cd flash-script
python3 bootweb_menu.py   # 先选机型，再选原厂 telnet / OpenWrt SSH
```

写入 bootweb 前会弹出 `确认刷入？[y/N]` 确认框；bootweb 只写引导区，
不影响原厂系统，写坏仍可用 TTL 救砖。

机型差异集中在 [boards.py](file:///home/doctor/code/zte133-flash/flash-script/boards.py)：新增机型时增加一条 `Board`，菜单、env 工具和偏移都会跟着使用。

| 机型 | bootweb 位置 | 安装通道 | env 写入 |
| --- | --- | --- | --- |
| F7005MV3 | `others` 尾部 `0x4C0000` | 原厂 telnet / OpenWrt SSH；有 `whole flash` 按绝对偏移，5 分区走 kexec | Linux 写 env 块 |
| G7716V6 | `others` 尾部 `0x4C0000` | 原厂 telnet；有 `whole flash` 按绝对偏移（只装 bootweb，不刷固件） | Linux 写 env 块（`0x280000`，与 F7005 同格式） |
| SG350H | `others` 尾部 `0x47C0000`（分区内 `0x5C0000`） | 原厂 telnet / OpenWrt SSH；`others` 只读，kexec 能加载但跳不过去，bootweb 走 U-Boot TFTP | U-Boot 控制台 `setenv`/`saveenv` |

启动先选机型，再选 `[1] 原厂 telnet` 或 `[2] OpenWrt SSH`，第 1 步自动检测：

- 原厂 / 旧 OpenWrt 6 分区（有可写 `whole flash`）：进入下面的安装步骤；
- OpenWrt 5 分区（无 `whole flash`，当前仓库 DTS 新编固件属于这一类）：使用 `kexec-kit/Image-diag` 临时启动 7.3.6 内核，忽略 DTB 的 `read-only`，由 initramfs 写入 bootweb/env；**不需要升级到 6 分区**。诊断内核只用于安装流程，不能作为日常固件。
- SG350H：`others` 只读，且本 SoC 上 kexec 能加载、跳不过去（BL31 PSCI `CPU_OFF`），第 3 步会拦截并提示 U-Boot TFTP；bootweb 用 `nand erase/write 0x47C0000` 写入。第 4 步仍生成 U-Boot `setenv`/`saveenv` 命令（保存到 `work/sg350h-uboot-env.txt`）。

| 步骤 | 内容 | 说明 |
| --- | --- | --- |
| 1 | 自检 / 巡检 | 检查本地镜像、`/proc/mtd`、机型是否匹配、bootweb 区、U-Boot 指纹 |
| 2 | 备份 | F7005MV3 原厂 Telnet 自动备份整片、env 并核对 U-Boot，失败则停止。其他环境仍走原有 env / 指纹流程 |
| 3 | 写 bootweb | F7005/G7716：擦 `0x4C0000` 起 256 KiB（F7005 5 分区走 kexec）；SG350H：不写，拦截并提示 U-Boot TFTP（`0x47C0000`，kexec 不可用）；均回读校验 |
| 4 | 写 env 引导参数 | F7005/G7716 写 `bootcmd`/`bootweb`（G7716 的最小行带 `zxboot` 兜底）；SG350H 生成 `bootweb`/`bootkernel`/`bootcmd`/`saveenv` 命令 |
| 5 | 重启进 bootweb | 设备重启、LAN 灯亮起时按住 Reset 3-4 秒；电脑设 `192.168.9.2/24`，等待 `192.168.9.1:80` |

注意事项：

- bootweb 镜像绑定本机 U-Boot 指纹（flash `0x0..0x20000` 的 SHA256）；不一致时第 1 步报 `MISMATCH`，需按本机指纹重新编译。
- F7005 的 OpenWrt 6 分区需要 `whole flash`（`0x10000000`）MTD 节点可写；5 分区改用 `kexec` 诊断内核路径（见 `flash-script/kexec-kit/README.md`）。
- SG350H 原厂默认关闭 telnet，先在 Web 后台启用（参考 [docs/SG350H-开启telnet.md](file:///home/doctor/code/zte133-flash/docs/SG350H-开启telnet.md)）；脚本用 `admin` 登录后自动 `su root`。`others` 只读，kexec 在本 SoC 上能加载但 `-e` 跳不过去（BL31 PSCI `CPU_OFF`），必须用 U-Boot 控制台 + TFTP。
- G7716V6 的 Reset 键已实测为 `gpio1 line9`（低有效，按住拉低、松开恢复），bootweb 用它进入页面；若后续换硬件版本导致按键失效，在 `bootweb/adapter/entry.c` 修正 `BW_RESET_PINMUX/BW_RESET_DATA/BW_RESET_BIT`。G7716 目前只装 bootweb，不改原厂分区，也不提供整机固件刷写。
- bootstrap 的 `bootcmd` 末尾统一保留 `zxboot`，bootweb/kernel 启动失败时仍可回原厂。
- 第 5 步检测 `192.168.9.1:80` 需要本机同时有 `192.168.9.x` 地址；没有则设好 IP 后用浏览器打开 `http://192.168.9.1` 验证。
- OpenWrt SSH 认证优先密钥（`ssh-copy-id root@192.168.1.1`）；没有密钥时菜单会交互提示密码（`sshpass` 或 OpenSSH askpass），也支持 `export F7005_SSH_PASS=...`，不会把密码写进脚本。
- env 写坏只能 TTL；失败兜底仍是 TTL + TFTP initramfs，见教程第三至六章。

## 命令行工具

### bootweb_menu.py

多机型一次性 bootstrap 菜单，支持原厂 telnet 和 OpenWrt SSH。启动后先在
菜单里选机型，再选连接方式；F7005 自动区分 5/6 分区，5 分区在第 3 步调用
`bootweb_kexec.py` 同时写 bootweb 和 env。SG350H 的 `others` 只读时改走
legacy kexec（实验）；分区可写时仍直接写。env 默认保存 U-Boot 命令到
`work/sg350h-uboot-env.txt`；刷了带 `uboot-envtools` 的过渡固件后，第 4 步
也可选 `fw_setenv` 直写。

### bootweb_kexec.py

F7005 OpenWrt 5 分区专用；SG350H 分区只读时也可用 legacy kexec（实验）：读取当前 env，生成未压缩 initramfs，上传
`kexec-kit/Image-diag`（7.3.6 诊断内核）并通过 `kexec_file_load` 启动，
由 initramfs 写 `mtd0@0x280000` 和 `mtd1@0x1c0000`，回读校验后重启。
`Image-diag` 只用于安装，禁止作为日常固件发布；它是预构建产物，重建需要
`zte133-openwrt` 7.3.6 内核树和 OpenWrt aarch64 musl 工具链；
`initramfs-5p.cpio` 由 Python + `cpio` 在运行时生成。
完整原理、依赖和构建命令见 [kexec-kit/README.md](file:///home/doctor/code/zte133-flash/flash-script/kexec-kit/README.md)。
SG350H 的 kexec 曾实测能加载但跳不过去（BL31 PSCI CPU_OFF）；2026-12-05 晚已恢复脚本，配合解锁过渡固件复测，结果待定，见
[docs/SG350H-bootweb适配计划.md](file:///home/doctor/code/zte133-flash/docs/SG350H-bootweb适配计划.md)。

### bootweb_mtdrw.py

只做连接通道能可靠完成的事，所有写操作都需要 `--i-have-ttl`。

```bash
python3 bootweb_mtdrw.py probe
python3 bootweb_mtdrw.py --transport ssh probe          # OpenWrt
python3 bootweb_mtdrw.py upload ./f7005/bootweb-f7005-ubi.img /tmp/bootweb.img
python3 bootweb_mtdrw.py erase 0x4C0000 0x40000 --i-have-ttl
python3 bootweb_mtdrw.py write 0x4C0000 /tmp/bootweb.img \
    --len 136384 --erase --i-have-ttl
python3 bootweb_mtdrw.py read 0x4C0000 0x40000
```

所有绝对偏移操作按 `/proc/mtd` 的 label 找 `whole flash`，不再假设 `/dev/mtd0` 编号。当前 5 节点 DTB 没有 `whole flash`，这些绝对偏移命令只适用于原厂或旧 6 分区固件；5 分区请走 `bootweb_menu.py` 的 kexec 分支，SG350H 请在菜单里选择机型。

### bootweb_env.py

```bash
python3 bootweb_env.py show                  # 解析并校验 env（默认 F7005）
python3 bootweb_env.py --board sg350h show   # SG350H（只读；env 默认 U-Boot，过渡固件可选 fw_setenv）
python3 bootweb_env.py --transport ssh show  # OpenWrt
python3 bootweb_env.py backup                # 备份到 back/
python3 bootweb_env.py set-bootcmd           # 预览默认 bootcmd
python3 bootweb_env.py set-bootcmd --write --i-have-ttl
python3 bootweb_env.py restore back/env.orig.<时间>.bin --write --i-have-ttl
```

写操作会先备份当前 env，写完回读 md5 和 bootcmd。SG350H 的 env 由
`bootweb_menu.py` 生成 `setenv`/`saveenv` 命令，不在 Linux 侧整块擦写。

### mtdrw

板上二进制，接口见 [mtdrw/README.md](mtdrw/README.md)。

```text
mtdrw <erase|write|read|info> <dev> [off] [len] [file]
```

注意：`write` 不擦除；`erase` 的偏移和长度必须是 erasesize 整数倍；U-Boot 等只读分区在内核侧不可写。

## 回退与救砖

| 阶段 | 回退方式 |
| --- | --- |
| 写 bootweb 后、写 bootcmd 前 | 重启仍走原 bootcmd；bootweb 区可再次覆盖 |
| 写 bootcmd 后、bootweb 刷机前 | `bootweb_env.py restore back/env.orig.*.bin --write --i-have-ttl`，或 `set-bootcmd --value zxboot`；SG350H 在 U-Boot 用 `setenv bootcmd zxboot; saveenv` |
| bootweb 写入 root/kernel 之后 | TTL/编程器 + 原厂全片备份 |

### F7005MV3 原厂 Telnet 自动备份

在仓库根目录运行 `python3 flash-script/bootweb_menu.py`，选择 **F7005MV3 → 原厂 Telnet → 1 自检 → 2 自动整片备份**。仅做备份时，完成后按 q 退出。第 2 步不会擦写闪存或重启。后续安装前不要换机。

- 仅适用于已授权的原厂 root Telnet、内置 N19/N22 指纹和 `mtd0` 为 256 MiB `whole flash` 的原厂布局。要求 128 KiB 擦除块、2 KiB 页，无坏块或 ECC 失败。原厂名称不符、预检或备份失败时停止。不要用 F7015MV3 的安装脚本。
- 断开光纤，隔离直连 LAN1。电脑 192.168.1.100/24，设备 192.168.1.1。需要设备端 curl、sha256sum、/tmp 至少 8 MiB 和电脑至少 264 MiB 可用空间。Telnet 和 HTTP 为明文，需允许设备连接电脑临时端口。
- 每次新建独立目录，默认在用户主目录的 `BootWeb-backups` 下。分 64 块传输，每块 4 MiB，比对 SHA256 并整片落盘回读。保存 `flash.bin` 与 `SHA256SUMS`，再核对环境块与 U-Boot 前 3 MiB。请另存到安全位置，不要公开备份或将 `.partial` 当作完整备份。在线读取期间不要修改设备配置。
- F7005MV3 三份 N19 备份及一份 F7015MV3 备份通过本地 HTTP 回环模拟测试。新流程尚未在原厂设备实测，N22 未用真机备份验证。OpenWrt / ZWRT 上 `mtd0` 可能只是 U-Boot，原有 SSH 菜单不提供原厂整片备份。

## 已验证 / 未验证

已在 F7005MV3 实机验证：

- 旧 8 分区布局：bootweb 写入 `0x700000`、网页服务 `192.168.9.1`、root/kernel 两步写入、FIT 启动、UBI rootfs/rootfs_data、overlay 178.7 MiB；
- 标准 `sysupgrade.bin`（裸 squashfs root）在线生成 UBI 后刷写成功（旧布局：rootfs 60 LEB / rootfs_data 1752 LEB，overlay 189.3 MiB）；
- 5 分区布局（bootweb @`0x4C0000`、kernel @`0x700000`、ubi @`0x1700000`）实机刷写成功：旧 6 节点 DTB 下 `/proc/mtd` 为 whole flash + 5 分区，当前 5 节点 DTB 下为 5 个实际分区、无 whole flash；`rootfs_data` 1760 LEB，overlay 可用 190.2 MiB；
- bootweb 加载地址改为 `0x93000000`、上传缓冲 120 MiB 后，旧 1.4.0 包（36,229,421 B，5 节点 DTB）已实机完整写入：上传 `ready` 后 `rootfs.ubi 30,146,560 B → kernel 7,282,324 B`，擦除/写入/回读校验 `2/2 success`，重启进入 7.3.4 系统，`/proc/mtd` 5 节点，`/dev/ubi0_1` overlay 可用 171.4 MiB，bootweb 自身 sha256 未变；
- 缺 `dtb` 成员时从 FIT 内嵌 DTB 提取；分区名已改回原厂 `others`。

旧 telnet 路径已验证：telnet 登录、env 解析与 CRC、设备侧上传。
bootweb 网页上传路径已实机验证：浏览器选择标准 `sysupgrade.bin` 上传、确认、写入、重启均正常。

**尚未验证：**

- OpenWrt SSH 通道（密钥优先，密码交互提示 / `F7005_SSH_PASS` 回退）尚未完整实机验证；
- 新 bootstrap 菜单的写 bootweb、写 env、Reset 入口（第 1/3/4/5 步）尚未实机跑通，原厂和 OpenWrt 6 分区都未验证；
- bootweb 报 `env needs_repair` 的原因；
- `bootweb.bin` 的 Makefile 集成（目前手工生成）。

第一次操作时请保持 TTL 可用，并记录 `/proc/mtd`、写入校验结果和启动日志。

## 风险

1. `bootm` 对坏镜像必须返回失败，`;` 后面的回退才会执行；如果直接复位，回退不生效。
2. env 单副本 128 KiB，写坏只能 TTL。
3. `ubiformat` 后原厂 kernel1/2 被擦除，没有全片备份就无法软件回退。
4. 光猫属于运营商资产，拆机/刷机可能影响保修、PON 认证和业务下发，请自行确认合规性。
5. 脚本内仍硬编码原厂 telnet 密码 `Zte521`；OpenWrt SSH 不保存密码，优先密钥，没有密钥时用 `getpass` 交互读取（或 `F7005_SSH_PASS`），密码不会写入文件。

## 相关文档

- [刷机教程（TTL/initramfs 详细版）](docs/ZTE-ZXHN-F7005MV3-ImmortalWrt-刷机教程.md)
- [bootweb F7005 对齐文档（分区/包格式）](bootweb/docs/F7005-THIRD-PARTY-ZTE133-ALIGN-20261130.md)
- [bootweb 接入任务清单与实机记录](docs/BOOTWEB-P0-P2-TASKS-2026-11-30.md)
- [固件源码评审](docs/REVIEW-2026-11-30.md)
- [刷机方案评审（bootweb + bootstrap）](flash-script/REVIEW-telnet-flash.md)
- [mtdrw 使用说明](mtdrw/README.md)

新增 G7716v6
