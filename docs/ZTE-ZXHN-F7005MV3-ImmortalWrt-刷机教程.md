# ZTE ZXHN F7005MV3 / ImmortalWrt 完整刷机教程（249 MiB 超大分区版）

> TTL 串口接入 → 修改 U-Boot 环境变量 → TFTP 加载内存固件（initramfs） → 刷入 sysupgrade 固件

| STEP 1 | STEP 2 | STEP 3 | STEP 4 |
| --- | --- | --- | --- |
| **接 TTL 进 U-Boot**<br>3.3V 115200 8N1<br>上电连按中断启动 | **改 U-Boot 环境变量**<br>更新 `mtdparts` / `bootcmd`<br>并 `saveenv` 保存 | **TFTP 跑内存固件**<br>`tftpboot` + `bootm`<br>进入 initramfs 校验 | **格 UBI 刷正式包**<br>`ubiformat` mtd4<br>`sysupgrade -n` 重启 |

---

> **【推荐路径】** 本文是 TTL + initramfs 的兜底流程。已实机验证的 bootweb 网页刷机（无需 TTL，网页上传 `bootweb.bin`）见文末 **附录 A**；两种方式最终分区完全一致。

> **2026-12-03 DTS 回退**：`zte133-openwrt` 已回退到 `2bd455ae2e`，F7005 DTS 只有 5 个实际分区，没有 `whole flash` 节点。按当前源码新编固件时，`/proc/mtd` 为 `mtd0=u-boot`、`mtd1=others`、`mtd2=parameter tags`、`mtd3=kernel`、`mtd4=ubi`。下文所有 `whole flash` 行和 mtd4/mtd5 编号属于旧 6 节点 DTB，已不再适用于当前源码；按本文操作时请使用下面已更新的 5 节点编号。

## 第一章 刷机前准备与安全须知

### ▎ 1.1 软硬件准备清单

| 项目 | 适用规格与固件基准 |
| --- | --- |
| 适用设备 | 中国移动 ZTE ZXHN F7005MV3（HW V3.0，vid=5，SoC ZX279133 133s，512 MiB DDR3，SkyHigh 256 MiB SPI-NAND） |
| 硬件接口 | 1× 2.5GbE（lan1，RTL8221B）+ 3× 1GbE（lan2..lan4）+ 10G XG-PON（Semtech GN28L96/GN28L97B）+ 双 USB 3.0 |
| 固件版本 | ImmortalWrt（Linux 7.3.4，原生 NPU 线速硬件快转 + NPU-SQM v4 + 原生 PON / OMCI / BOSA 校准栈） |
| 新分区架构 | 5 分区固定布局：mtd1 others（2 MiB，尾部 256 KiB 放 bootweb）+ mtd3 kernel（16 MiB @0x00700000）+ mtd4 ubi（233 MiB @0x01700000；现场生成 UBI 实测 rootfs_data 1760 LEB / 213.1 MiB，Overlay 可用约 190.2 MiB） |
| 默认后台 | 管理地址 `http://192.168.1.1`，SSH / Web 用户名 `root`（首次刷机默认无密码） |

| 类别 | 必备项 | 说明与注意事项 |
| --- | --- | --- |
| 硬件 | 3.3V USB 转 TTL 串口模块 | 推荐 CH340 / CP2102 / FT232（必须为 3.3V 逻辑电平，严禁使用 5V 电平），配 3 根杜邦线（TX / RX / GND） |
| 硬件 | 电脑 1 台 + 网线 1 根 | 网线直连电脑网口与光猫 LAN 口；建议刷机期间拔掉光纤，等系统装好后再插纤注册 |
| 软件 | 串口终端软件 | Windows 推荐 MobaXterm / PuTTY / Tabby；macOS/Linux 可直接用 `screen` 或 `minicom` |
| 软件 | TFTP 服务端软件 | Windows 推荐 Tftpd64（免安装，放行 UDP 69 端口）；macOS/Linux 可用 `dnsmasq` 或 `tftpd` |
| 固件 1 | `immortalwrt-zte-zx279133-zte_f7005mv3-initramfs.itb` | 内存引导镜像（Initramfs），仅加载到 RAM 运行，用于首次切换大分区与救砖 |
| 固件 2 | `immortalwrt-zte-zx279133-zte_f7005mv3-squashfs-sysupgrade.bin` | 正式持久化系统固件（sysupgrade-tar），包含 kernel 与 squashfs rootfs，写入闪存永久生效 |
| 固件 3（bootweb 路径） | `immortalwrt-zte-zx279133-zte_f7005mv3-squashfs-sysupgrade.bin` 或预构建 `bootweb.bin` | bootweb 网页刷机包：FIT kernel + root（dtb 可选，仅用于布局校验）；root 为裸 squashfs 时由 bootweb 现场生成 UBI，预构建包则直接写 `rootfs.ubi` |

### ▎ 1.2 必读安全红线（操作前请逐条确认）

> **【红线警告】刷机前务必遵守以下 4 条底线，杜绝硬件损坏或丢失校准参数**

1. **严禁连接 TTL 的 VCC 供电针脚**：USB-TTL 模块只需连接 TX、RX、GND 三根线，主板由原装电源适配器供电。误接 3.3V/5V VCC 极易烧毁串口芯片或主板。
2. **严禁擦写前三个原厂只读分区**：`u-boot (0x00000000)` 含 133s 加密启动链与 U-Boot 环境变量；`others (0x00300000)` 含 U-Boot 启动元数据；`parameter tags (0x00500000)` 含本机唯一出厂 MAC/SN/LOID 及光模块校准表 `bob_GN28L96_gpon.bin`。这三个分区在系统中已标为只读，切勿强行解锁擦写。
3. **先备份原厂分区，了解回退边界**：本教程会合并回收原厂 wlan / usercfg / middle / kernel1 / kernel2 分区以换取 249 MiB 超大空间。刷入后无法直接用 `zxboot` 切回原厂系统；若以后需要还原原厂，需通过原厂完整分区备份刷回并恢复 `bootcmd=zxboot`。
4. **旧版 8M+145M ImmortalWrt 升级注意**：若您此前已刷入旧分区版（0x06700000），严禁在旧系统内直接执行 `sysupgrade`！必须先按本教程更新 U-Boot 环境变量并 TFTP 引导新版 `initramfs.itb` 完成一次性分区切换。

---

## 第二章 249 MiB 超大分区布局说明

F7005MV3 采用 256 MiB（`0x10000000`，擦除块 128 KiB）SkyHigh SPI-NAND 闪存。已实测验证原厂 `plugin_data` 末尾至 `0x10000000` 均为普通 UBI 块、无片尾坏块表保留区。新方案仅保留开头 7 MiB 关键只读分区，将后续 249 MiB 连续空间全部划归 ImmortalWrt 使用：

| 新 MTD | 分区名 | 起始偏移 | 大小（十六进制） | 属性 | 合并来源与用途 |
| --- | --- | --- | --- | --- | --- |
| mtd0 | u-boot | 0x00000000 | 3 MiB (0x00300000) | 只读 | 原厂 133s 加密 U-Boot、BL31；env 在 `0x280000`，不单独建节点 |
| mtd1 | others | 0x00300000 | 2 MiB (0x00200000) | 只读 | 原厂 BootImageNum；前 4 KiB 原厂数据，尾部 256 KiB 放 bootweb |
| mtd2 | parameter tags | 0x00500000 | 2 MiB (0x00200000) | 只读 | 出厂 TAGH0201（MAC/SN/LOID）与光模块校准文件 |
| mtd3 | kernel | 0x00700000 | 16 MiB (0x01000000) | 读写 | FIT 内核（payload ≤16 MiB；DTB 由 FIT 携带） |
| mtd4 | ubi | 0x01700000 | 233 MiB (0x0e900000) | 读写(UBI) | 合并原 kernel1/2(80M) + osgi1/2(100M) + plugin_data(53M)，rootfs + rootfs_data |

---

## 第三章 步骤一：连接 TTL 串口并中断进入 U-Boot

### ▎ 3.1 硬件接线与串口参数

1. 光猫断电后拆机，找到主板上的 4 针 TTL 串口焊盘（通常标有 `GND / TX / RX / VCC`）。使用万用表确认接地端后，仅连接三根线：TTL 模块 TX → 主板 RX、TTL 模块 RX → 主板 TX、TTL 模块 GND → 主板 GND（VCC 留空不接）。
2. 将 USB-TTL 插入电脑，在设备管理器（或 `ls /dev/tty.*`）确认串口号，按以下参数打开串口终端：波特率 115200、数据位 8、停止位 1、无校验（8N1）、流控关闭（None）。
3. 使用网线直连电脑有线网卡与光猫的 LAN 口，将电脑有线网卡设为静态 IP：`IP: 192.168.1.100`、`子网掩码: 255.255.255.0`、`网关: 192.168.1.1`。
4. 打开电脑上的 TFTP 服务端（如 Tftpd64），将共享目录设为存放固件的文件夹，绑定网卡 `192.168.1.100`，并临时关闭系统防火墙（或放行 UDP 69 端口）。

### ▎ 3.2 上电中断自动启动并留存当前环境

F7005MV3 原厂 U-Boot 的 `bootdelay=1`，中断窗口仅 1 秒。请先将鼠标点入串口终端窗口，左手持续快速连按回车键（或空格 / Ctrl+C），右手再插上光猫电源，直至串口停止滚动并出现 U-Boot 命令行提示符（如 `=>` 或 `ZTE>`）。

进入 U-Boot 后，强烈建议先执行以下命令并将输出完整复制保存到记事本留档：

```text
# 查看并备份原厂 U-Boot 环境变量（重点留存 ethaddr、mtdparts、bootcmd）
printenv

# 查看当前 SPI-NAND MTD 分区列表
mtd list
```

---

## 第四章 步骤二：修改并保存 U-Boot 环境变量

ImmortalWrt 内核已强制启用 `CONFIG_CMDLINE_FORCE=y` 且关闭了 `CONFIG_MTD_CMDLINE_PARTS`，开机时会自动以固件内置 DTB 识别 5 个实际分区（无 `whole flash`）并自动挂载 `ubi0:rootfs`。因此原厂环境中的 `mtdids=nand0=spi-nand0`、`fdt_high=84000000` 与 `bootargs` 均保持原样无需改动，只需更新 `mtdparts` 与 `bootcmd` 两条环境变量。

> 说明：`CONFIG_CMDLINE_FORCE=y` 下 env 的 `bootargs` 会被内核忽略；根文件系统由 `patches-7.3/265-mtd-ubi-auto-rootfs-ubiblock.patch` 在 `rootfs` 卷 attach 时自动设为 ubiblock。bootweb 文档已按此修正，无需额外设置 bootargs。

### ▎ 4.1 复制执行以下 U-Boot 环境变量设置命令

```text
# 1. 更新 mtdparts（5 分区；内核实际以 DTB 为准，此项仅保持环境一致）
setenv mtdparts 'mtdparts=spi-nand0:3m@0x0(u-boot),2m@0x300000(others),2m@0x500000(parameter tags),16m@0x700000(kernel),233m@0x1700000(ubi)'

# 2. 设置默认启动命令：从 kernel 分区读取 FIT 镜像到 0x88000000 并启动 #config-1
setenv bootcmd 'mtd read kernel 0x88000000; bootm 0x88000000#config-1'

# 3. 核对新分区已生效，并持久化保存环境变量到闪存 0x280000
mtd list
saveenv
```

> **【提示】关于加载地址 0x88000000 与裸片备选写法的说明**
>
> - **为什么选 0x88000000**：FIT 内核解压入口位于 `0x80200000`，设备树重定位上限 `fdt_high=0x84000000`，U-Boot 自身重定位在 `0x9ee5cb30` 附近。将 FIT 镜像装载到 `0x88000000` 可与三者完全隔离，即使引导 20+ MiB 的 initramfs 也绝不踩踏内存。
> - **等价裸片偏移写法**：如果希望启动命令完全不依赖 `mtdparts` 中的分区名，也可将第 2 条命令替换为：`setenv bootcmd 'mtd read spi-nand0 0x88000000 0x700000 0x1000000; bootm 0x88000000#config-1'`。
> - **核对结果**：执行 `mtd list` 后应能看到 `others (0x00300000, size 0x00200000)`、`parameter tags (0x00500000, size 0x00200000)`、`kernel (0x00700000, size 0x01000000)` 与 `ubi (0x01700000, size 0x0e900000)`；bootweb 位于 others 尾部 `0x4C0000`，不单独列出。执行 `saveenv` 后应提示 `Writing to NAND... OK`。

---

## 第五章 步骤三：TFTP 加载并启动内存固件（initramfs）

完成环境变量保存后，切勿直接重启（此时新的 kernel 和 ubi 分区尚未写入数据）。接下来直接在当前 U-Boot 提示符下通过 TFTP 将新版 initramfs.itb 加载到内存并运行。

### ▎ 5.1 测试电脑 TFTP 网络连通性

```text
# 确认光猫 IP 与电脑 TFTP 服务器 IP（通常已默认为 192.168.1.1 / 192.168.1.100）
setenv ipaddr 192.168.1.1
setenv serverip 192.168.1.100
ping 192.168.1.100
```

若终端返回 `host 192.168.1.100 is alive`，说明网线与电脑静态 IP 均已正常（若提示 not alive，请检查防火墙或更换光猫的另一个 LAN 口）。

### ▎ 5.2 下载并运行内存固件（initramfs.itb）

```text
# 从电脑 TFTP 目录下载新版 initramfs.itb 到内存 0x88000000
tftpboot 0x88000000 immortalwrt-zte-zx279133-zte_f7005mv3-initramfs.itb

# 校验传输完成后，从内存启动临时 ImmortalWrt 系统
bootm 0x88000000#config-1
```

> **提示**：为减少输入出错，可将电脑 TFTP 目录内的文件临时改名为 `initramfs.itb`，再执行 `tftpboot 0x88000000 initramfs.itb`。传输进度条 `####` 走完并显示 `Bytes transferred = ...` 后再执行 `bootm 0x88000000#config-1`。

等待约 10～15 秒内核启动完成，在串口按回车看到 `root@ImmortalWrt:~#` 即表示已成功进入新版 249 MiB 大分区内存系统！

---

## 第六章 步骤四：核对分区、格式化 UBI 并刷入 sysupgrade 固件

### ▎ 6.1 刷写前强制核对 /proc/mtd 分区表

在 initramfs 串口终端执行以下命令，核实新分区表已由内核准确接管：

```text
cat /proc/mtd
```

**预期正确输出（必须逐行吻合，尤其是 mtd3=01000000 与 mtd4=0e900000）**

```text
dev:    size   erasesize  name
mtd0: 00300000 00020000 "u-boot"
mtd1: 00200000 00020000 "others"
mtd2: 00200000 00020000 "parameter tags"
mtd3: 01000000 00020000 "kernel"
mtd4: 0e900000 00020000 "ubi"
```

> **【注意】门禁检查：分区不符请立即停止！**
> 如果 `cat /proc/mtd` 中仍出现 `oem_kernel1` / `oem_kernel2`，或 `mtd3` 不是 `01000000 "kernel"`、`mtd4` 不是 `0e900000 "ubi"`，说明当前引导的仍是旧版镜像，请勿继续格式化或刷写，先重新编译/核对新版 `initramfs.itb`。如果多出 `whole flash` 行、mtd 编号整体后移一位，说明用的是旧 6 节点 DTB，也不要继续。

### ▎ 6.2 将 sysupgrade 固件传输至光猫 /tmp/ 目录

以下两种方式任选其一，将正式包放入光猫内存 `/tmp/` 目录（推荐方式 A，直接复用已开着的 TFTP）：

```text
# 【方式 A（推荐）】在光猫串口直接从电脑 TFTP 拉取（前提：sysupgrade.bin 也在 TFTP 目录内）
cd /tmp
tftp -g -r immortalwrt-zte-zx279133-zte_f7005mv3-squashfs-sysupgrade.bin 192.168.1.100

# 【方式 B】在电脑命令行通过 SCP 推送（或用 WinSCP / MobaXterm 拖入 /tmp/）
# scp -O immortalwrt-zte-zx279133-zte_f7005mv3-squashfs-sysupgrade.bin root@192.168.1.1:/tmp/

# 核对文件已完整上传（正常大小约 18~25 MiB，绝不可为 0 字节）
ls -lh /tmp/*sysupgrade.bin
```

### ▎ 6.3 首次切换必做：清格 233 MiB 新 UBI 分区（mtd4）

由于新的 `mtd4 (0x01700000..0x10000000)` 同时横跨原厂 `kernel1/kernel2` 与旧版 UBI 区域，内部混有原厂非 UBI 数据与旧 UBI 头。刷写前先执行一次 `ubiformat`，将其彻底初始化为纯净的 233 MiB UBI 容器（耗时约 10～20 秒，请耐心等待完成）：

```text
# 卸载可能已自动挂载的脏 UBI（若提示未挂载可忽略）
ubidetach -m 4 2>/dev/null || true

# 全量格式化 mtd4 为干净的 233 MiB UBI 分区（自动跳过出厂坏块）
ubiformat /dev/mtd4 -y
```

### ▎ 6.4 执行 sysupgrade -n 刷入正式固件

```text
# 写入 kernel（mtd3）与 rootfs + rootfs_data（mtd4 UBI），刷完自动重启
sysupgrade -n /tmp/immortalwrt-zte-zx279133-zte_f7005mv3-squashfs-sysupgrade.bin
```

> **【注意】刷写过程中严禁断电或拔电源！**
> 执行 `sysupgrade -n` 后，系统会自动将 `root` 写入 `ubi0:rootfs`、将 `kernel` 写入 `mtd3`，并自动创建占满剩余全部空间的 `ubi0:rootfs_data`，总耗时约 30～60 秒。
> 刷写完成后设备自动重启，此时**不要按键盘中断 U-Boot**，观察串口自动执行 `mtd read kernel 0x88000000; bootm 0x88000000#config-1` 并进入正式 ImmortalWrt 系统！

---

## 第七章 刷机后验收与后续日常升级

### ▎ 7.1 首次开机四项必查验收命令

正式系统冷启动完成、电脑网卡改回自动获取 IP（DHCP）后，通过串口或 SSH 登录 192.168.1.1，依次核对以下四项：

```text
# 1. 验收 249 MiB 超大分区与可用 Overlay 空间（预期 /overlay 可用约 ~205~214 MiB）
cat /proc/mtd
df -h /overlay

# 2. 验收 2.5G 网口（lan1）与千兆口（lan2..lan4）链路与出厂 MAC 分配
ethtool lan1 | grep -E 'Speed|Duplex|Link detected'
ip -br link show | grep -E '^(lan|pon)'

# 3. 验收 GN28L97 光模块校准与实时 DDM 遥测（预期 calib_status=applied、温压正常非全零）
zte-ponctl ddm

# 4. 验收 PON 注册状态（插纤并在 LuCI 配置 SN/LOID 后应进入 O5 (Operation)）
zte-ponctl status
```

> **【验收通过标准】全功能正常运行标志**
>
> - **存储空间**：`df -h /overlay` 显示可用容量约 ~210 MiB，软件安装空间充裕。
> - **网络与 MAC**：`pon` 与 `lan1..lan4` 自动从 `mtd2 (parameter tags)` 继承出厂连续 MAC；`lan1` 接 2.5G 设备协商 `2500Mb/s Full`，接 1G/100M 自动自适应。
> - **光口与拨号**：`zte-ponctl ddm` 正常读出温度、电压与收发光功率；登录 Web 后台 `http://192.168.1.1` → 「网络 → PON 配置」填写运营商认证参数（SN / LOID），进入 `O5 (Operation)` 且 `OMCI ready` 后，在「网络 → 接口」新建 `pon.<宽带VLAN>` 即可 PPPoE/IPoE 拨号并享受 NPU 线速硬件卸载。

### ▎ 7.2 后续日常升级（无需再接 TTL）

完成本次大分区迁移后，以后升级新版 F7005MV3 固件时完全不需要再拆机或进入 U-Boot：直接登录 LuCI 后台「系统 → 备份与升级 → 刷写新的固件」，上传新版 `immortalwrt-zte-zx279133-zte_f7005mv3-squashfs-sysupgrade.bin`（支持勾选保留配置），点击刷写等待自动重启即可。

---

## 附录 A：bootweb 网页刷机（推荐，已实机验证）

### ▎ A.1 前提

- bootweb 写入 others 尾部 `0x4C0000`，长度 `0x40000`；新布局实测镜像 135,144 B（`0x20fe8`），整文件 CRC32 `0x80582DDC`，写入后回读一致；
- 电脑与设备同网段，能访问 bootweb 的 `192.168.9.1`，电脑建议设 `192.168.9.2/24`；
- 可直接使用标准 `sysupgrade.bin`（root 为裸 squashfs），也可使用预构建 `bootweb.bin`（root 为整块 `rootfs.ubi`）。

### ▎ A.2 进入 bootweb

- 上电时按住 Reset 3 秒；
- 或 U-Boot 下执行：

```text
nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000 serve
```

> 每次 `serve` 前必须重新 `nand read`。先执行普通 `bootm` 会改写 RAM 中的镜像，再带 `serve` 会报 `Wrong Image Format`。

### ▎ A.3 刷机包格式

目录固定为 `sysupgrade-zte_f7005mv3/`，成员如下（`dtb` 可选）：

| 成员 | 要求 |
| --- | --- |
| `CONTROL` | 恰好 `BOARD=zte_f7005mv3\n` |
| `kernel` | FIT，≤16 MiB |
| `dtb` | 可选，≤64 KiB；缺省时从 FIT 内嵌 flat_dt 提取（legacy uImage 内核必须提供） |
| `root` / `rootfs.ubi` | 裸 squashfs（标准 `sysupgrade.bin`）或预构建 `UBI#` 容器（128 KiB PEB 对齐） |

root 为裸 squashfs 时，bootweb 现场按 libubigen 格式生成 UBI：PEB 131072、page 2048、LEB 126976；`rootfs` 静态卷按实际大小取整（约 59–60 LEB），`rootfs_data` 动态卷使用剩余空间（预留 42 PEB 坏块余量，首启由 fstools 格式化），约 1752 LEB。整包末尾必须追加 fwtool 元数据；`supported_devices` 允许完全相同的重复项。预构建 `rootfs.ubi`（198 LEB/1614 LEB）仍按原方式整块写入。标准 `sysupgrade.bin` 实测生成 `rootfs` 60 LEB（7.2 MiB）、`rootfs_data` 1752 LEB（212.1 MiB）。

### ▎ A.4 网页/API 流程

1. `GET /api/state` 取 `token`；
2. `POST /api/upload`，头带 `X-Bootweb-Token`，body 为整包；必须禁用 `Expect: 100-continue`；
3. 校验通过状态为 `ready`，返回 `id`、`sha256` 和写入计划；
4. `POST /api/confirm`，body 为 `<id>\n<sha256>\n`；
5. 轮询 `/api/state` 到 `success`，再 `POST /api/reboot`。

F7005 写入顺序为 **rootfs.ubi → kernel**（D840N 仍为 rootfs.ubi → dtb → kernel）；root 会擦除整个 233 MiB UBI 区。

### ▎ A.5 实测结果

> 前半为旧 8 分区布局的实测记录；5 分区布局（bootweb @`0x4C0000`、kernel @`0x700000`、ubi @`0x1700000`）已于 2026-11-30 实机验证。当时 DTB 额外带 `whole flash` 视图；2026-12-03 回退后 DTS 为 5 个实际分区，mtd 编号整体前移一位。

- 写入两步 `success` 并逐段校验；
- 重启进入 ImmortalWrt 25.12.1 / Linux 7.3.6；
- 旧布局 `/proc/mtd` 为 8 节点（mtd5=bootweb、mtd6=kernel、mtd7=ubi）；旧 6 节点 DTB（带 whole flash）下为 mtd2=others、mtd4=kernel、mtd5=ubi；当前回退后的 5 节点 DTB 下为 mtd1=others、mtd3=kernel、mtd4=ubi；
- 预构建 `rootfs.ubi`：rootfs 198 LEB，rootfs_data 1614 LEB；`/overlay` 可用 178.7 MiB；
- 标准 `sysupgrade.bin`（裸 squashfs）：旧布局 rootfs 60 LEB、rootfs_data 1752 LEB；新布局实测 rootfs 60 LEB、rootfs_data 1760 LEB（213.1 MiB），overlay 195.0 MiB、可用 190.2 MiB；
- 旧 bootcmd：`nand read 0x98000000 0x700000 0x100000; bootm 0x98000000; nand read 0x82000000 0x800000 0xf00000; bootm 0x82000000`；新 bootcmd：`nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000; nand read 0x88000000 0x700000 0x1000000; bootm 0x88000000`（kernel 载入地址取 `0x88000000`，避开 `0x80200000` 向上的解压区与 `fdt_high=0x84000000`）。
- bootweb 移到 `0x93000000`、上传缓冲扩为 120 MiB 后，`/api/state` 返回 `upload_capacity=125829120`、`max_squashfs_package=125829120`（UBI 逐 PEB 流式生成，不再占用额外缓冲）；镜像 135,144 B / CRC32 `0x80582DDC` 写入 `0x4C0000` 并回读一致，设备内 sha256 `3c4b098c…dad92`；旧 1.4.0 包（36,229,421 B，5 节点 DTB）已完成端到端实测：上传 `ready` 后确认写入，`rootfs.ubi 30,146,560 B → kernel 7,282,324 B`，擦除/写入/回读 `2/2 success`，重启进入 Linux 7.3.4，`/proc/mtd` 5 节点，`/dev/ubi0_1` overlay 可用 171.4 MiB。注意其 DTB 没有 `whole flash`，刷入后 `/proc/mtd` 只有 5 行，`mtdrw` 依赖的 `/dev/mtd0` 绝对偏移方式会失效。

### ▎ A.6 本次遇到的问题

| 现象 | 原因 / 处理 |
| --- | --- |
| `nand erase.part` 报不支持 | 该 U-Boot 未编入 mtdparts 支持；改用裸偏移 `nand erase 0x4c0000 0x40000` + `nand write 0x93000000 0x4c0000 <长度>` |
| `bootm ... serve` 报 Wrong Image Format | 之前执行过普通 `bootm`，RAM 镜像被改写；重新 `nand read` 后再执行 |
| 上传报 `fwtool CRC mismatch` | bootweb 使用无最终取反的 CRC；用 OpenWrt `fwtool -I <meta.json> <tar>` 追加，不要手工算 zlib |
| 上传报 `missing/duplicate supported device identifiers` | `append-metadata` 生成了重复设备；现版本已容忍完全相同的重复项，无需手工去重 |
| 上传报 `missing archive member`（缺 `dtb`） | 标准 `sysupgrade.bin` 无 dtb 成员；现版本从 FIT 内嵌 `flat_dt` 提取 |
| bootweb 显示 `env needs_repair` | 本次未影响启动；bootcmd 已生效，待后续核对 env 读取口径 |
| `printenv` 中 `bootweb` 仍指向 `0x98000000` | 已修正：`bootweb` 改为 `nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000 serve`，并删除重复的 `bwsvc` |

## 第八章 常见问题排查与救砖恢复

| 常见现象 | 可能原因 | 解决办法 |
| --- | --- | --- |
| 串口无任何输出或满屏乱码 | TX/RX 未交叉、未共地 GND、波特率错误或误用 5V 串口模块 | 断电复查接线（TX↔RX、GND↔GND、不接 VCC），终端固定 115200 8N1、关闭硬件/软件流控。 |
| TFTP 传输满屏 T T T 超时 | 电脑未设 192.168.1.100、防火墙拦截 UDP 69、Tftpd64 绑定错网卡或文件名不对 | 临时关闭 Windows 防火墙，确认 Tftpd64 网卡选 192.168.1.100，U-Boot 下先 `ping 192.168.1.100`；仍不通可换插光猫另一个 LAN 口。 |
| `mtd read kernel` 提示找不到分区 | `mtdparts` 漏写单引号或漏掉前缀 `mtdparts=spi-nand0:` | 执行 `printenv mtdparts` 核对格式并用 `mtd list` 确认存在 kernel；或直接改用裸片命令：`setenv bootcmd 'mtd read spi-nand0 0x88000000 0x700000 0x1000000; bootm 0x88000000#config-1' && saveenv`。 |
| 重启后卡 U-Boot 或提示 Bad Data CRC | kernel 写入不完整、旧环境未保存或读偏移仍停在 0x6700000 | 由于 u-boot（含 env）/ others（含 bootweb）/ parameter tags 只读未受损，绝不会变砖！重新按第五章 TFTP 引导 `initramfs.itb`，核对 `bootcmd` 后重跑 `ubiformat` 与 `sysupgrade` 即可秒恢复。 |
| 开机后无法读取光功率 / 无发射光 | 刷入了旧版固件或未完成光模块校准 | 确认刷入包含 F7005MV3 I2C1 / pwm-pins / txp(gpio2.2) 修复的新版固件；手动执行 `zte-pon-calibrate --force` 后再用 `zte-ponctl ddm` 检查。 |
| 需要彻底回退原厂系统 | 已合并覆盖原厂 kernel1/kernel2 | 在 U-Boot 下恢复备份的原厂 `mtdparts` 与 `setenv bootcmd zxboot && saveenv`，再通过 initramfs 或 U-Boot `mtd write` 将原厂备份的 wlan / usercfg / kernel1 / kernel2 写回原偏移即可恢复。 |
