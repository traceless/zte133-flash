# F7005MV3 电信/移动版 — Telnet 刷机可行性评审

- 评审对象：`ZTE ZXHN F7005MV3`（原厂固件，已开 telnet）
- 目标固件：`ZWRT-Beta-1.3.0-immortalwrt-zte-zx279133-zte_f7005mv3`（249 MiB 大分区）
- 实测设备：`192.168.1.1`，`root / Zte521`，Linux 5.4.196，BusyBox 1.17.2
- 评审方式：只读登录实测 + 固件镜像离线解析，未写入任何 flash
- 评审日期：2026-11-29

## 一、结论

**纯 telnet“一把梭”首刷：不通过。**
telnet 可以完成登录、备份、写入 kernel/initramfs、甚至改写 U-Boot 环境变量，但**首刷必须改动 U-Boot 的 `bootcmd`**，而设备没有第二条带外恢复通道；一旦新内核/UBI/环境变量任一环节异常，设备只能靠 TTL 救回。这与原刷机文档的安全模型冲突。

**条件通过方案（推荐）：telnet 引导 initramfs + SSH 完成 sysupgrade。**
即：用 telnet 把 initramfs 写入现有 `kernel2` 槽，改一次 `bootcmd` 指向 `kernel2`，重启进入内存系统；随后通过 initramfs 自带的 SSH 执行固件自带的 `sysupgrade`（这是固件 `platform.sh` 明确支持的路径）。首次重启若 initramfs 失败，`bootcmd` 末尾保留 `|| zxboot` 回退原厂。该方案仍需 TTL 作为兜底，且最终 `bootcmd` 必须在 sysupgrade 前写入。

## 二、实测能力矩阵

| 能力 | 实测结果 | 结论 |
| --- | --- | --- |
| telnet 登录 | `root/Zte521` 直接进 `/ #`，uid=0 | ✅ |
| MTD 访问 | `/dev/mtd0..16` 存在，`/dev/mtd0` = whole flash 256 MiB | ✅ |
| MTD 写权限 | 所有分区 `flags=0x400`（MTD_WRITEABLE） | ✅ 可写，风险自负 |
| `mtdrw` | 上传 348168 B 到 `/tmp` 可执行，`info/read` 正常 | ✅ |
| 原厂 UBI 工具 | `ubiformat/ubiattach/ubidetach/ubimkvol/ubiupdatevol/ubinfo/ubinize` 均在 | ✅ |
| `ubiformat` 指定偏移 | **不支持** `-o` 偏移参数，只能格式化整个 MTD 节点 | ❌ 无法直接在新偏移建 UBI |
| `/tmp` 容量 | **仅 15 MiB tmpfs**（已用 14.7 MiB） | ⚠️ 34 MiB 固件放不下 |
| 大 tmpfs | `/upgtempfile` 100 MiB（noexec，可放数据） | ✅ |
| 大文件 HTTP 传输 | ≥1 MiB 的 PUT/GET 会被设备侧重置（0.5–6 MiB 处断开） | ❌ 需分块 |
| 128 KiB 分块传输 | 稳定，md5 一致（已实测 131072 B） | ✅ |
| U-Boot 环境 | `mtd1` 偏移 `0x280000`，单副本 128 KiB，CRC32 校验 | ✅ 可读写 |
| 当前 `bootcmd` | `zxboot`（原厂私有引导） | ⚠️ 必须改 |
| U-Boot 本体 | 前 1.7 MiB 熵 6.77，加密/压缩，无法静态确认 `mtd`/FIT 命令 | ⚠️ 依赖文档作者实测结论 |
| kernel2 坏块 | `bad_blocks=0`，`ecc_failures=0` | ✅ 可放 39 MiB initramfs |
| initramfs 内容 | 自带 dropbear(22)、ttyd(7681)、network、sysupgrade、ubiformat、scp | ✅ 可远程接管 |
| initramfs 网络 | `99-zte-onu-network` 默认 `192.168.1.1/24`，root 空密码 | ✅ |
| sysupgrade 支持 | `platform.sh` 明确支持 F7005MV3：raw `kernel` + 共享 `ubi`，`nand_do_upgrade` | ✅ |
| sysupgrade 行为 | 成功、失败路径都执行 `reboot -f` | ⚠️ 环境变量必须先写好 |

## 三、必须知道的坑（与刷机文档的差异）

### 1. MTD 编号完全错位，绝对不能照抄文档命令

原厂运行时的 `/proc/mtd`：

```
mtd0  whole flash  256 MiB @0x0000000
mtd1  u-boot         3 MiB @0x0000000
mtd2  others         2 MiB @0x0300000
mtd3  parameter tags 2 MiB @0x0500000   ← 不是 kernel！
mtd4  wlan           2 MiB @0x0700000   ← 不是 ubi！
mtd5  usercfg        8 MiB @0x0900000
mtd6  middle         6 MiB @0x1100000
mtd7  kernel1       40 MiB @0x1700000
mtd8  kernel2       40 MiB @0x3f00000
mtd9  osgi1         50 MiB @0x6700000
mtd10 osgi2         50 MiB @0x9900000
mtd11 plugin_data   53 MiB @0xcb00000
mtd12 rootfs1     34.75 MiB（嵌在 kernel1 内）
mtd13 rootfs2       40 MiB（与 kernel2 同偏移）
```

文档里的 `ubiformat /dev/mtd4`、`sysupgrade` 等命令均基于**新 DTB 的编号**（mtd3=kernel、mtd4=ubi）。在原厂系统里执行 `ubiformat /dev/mtd4` 只会擦掉 2 MiB 的 wlan，随后必然失败。
因此本方案所有裸写一律走 **`/dev/mtd0` + 绝对偏移**：

| 区域 | 绝对偏移 | 长度 |
| --- | --- | --- |
| U-Boot 环境 | 0x00280000 | 0x20000 |
| initramfs → kernel2 | 0x03F00000 | 0x02800000（40 MiB 槽） |
| 新 kernel（sysupgrade 写） | 0x00700000 | 0x01000000 |
| 新 UBI（sysupgrade 写） | 0x01700000 | 0x0E900000 |

### 2. `/tmp` 只有 15 MiB

34 MiB sysupgrade、39 MiB initramfs 都不能放 `/tmp`。大文件一律放 `/upgtempfile`（100 MiB），`mtdrw` 放 `/tmp`（可执行）。

### 3. 大文件传输会被重置

实测 HTTP GET/PUT 在 0.5–6 MiB 处被设备 RST；不是空间问题（写入 100 MiB tmpfs 同样复现）。脚本统一使用 **128 KiB 分块 + 每块 md5/sha256 校验**。

### 4. U-Boot 环境是单副本

`mtd1@0x280000` 的 128 KiB 块只有一个副本，CRC32 覆盖 `block[4:131072]`。写坏后 U-Boot 不会自动回退到备份环境，只能 TTL 或用 Linux 再写一次（前提是系统还能起来）。脚本在写入前后都做 CRC 校验，并保留 `env.orig.bin` / `envA.bin` 以便回滚。

### 5. sysupgrade 无论成败都会重启

`nand_do_upgrade_success()` 与 `nand_do_upgrade_failed()` 都调用 `reboot -f`。因此最终 `bootcmd` 必须在执行 `sysupgrade` **之前**写好；一旦 sysupgrade 开始擦 `mtd4`（0x1700000），原厂 kernel1/kernel2 就没了，此后只能 TTL 兜底。

## 四、脚本能力边界（`f7005_mtdrw.py`）

脚本只封装 telnet 能可靠完成的部分，不假装能一键刷完：

| 子命令 | 作用 |
| --- | --- |
| `probe` | 只读打印 `/proc/mtd`、各分区 offset/size、`/tmp` 与 `/upgtempfile` 空间 |
| `upload <本地> <远端>` | 128 KiB 分块上传（设备大文件单连接会被 reset） |
| `erase <off> <len>` | `mtdrw erase /dev/mtd0`，8 MiB 分段 |
| `write <off> <远端> --len N [--erase]` | `mtdrw write /dev/mtd0`，写后回读 md5 |
| `read <off> <len>` | 读回并打印 md5 |
| `write-initramfs <本地>` | 上传并写入 kernel2 槽 `0x3F00000`（40 MiB），回读校验 |
| `write-kernel <本地>` | 上传并写入 kernel 槽 `0x700000`（16 MiB），回读校验 |

脚本**不做**：改 `bootcmd`/`mtdparts`、建 UBI、执行 `sysupgrade`、自动备份。
原因：前两项必须依赖 U-Boot 控制台或 initramfs 内 sysupgrade，纯 telnet 无法安全完成；自动备份 256 MiB 需要额外 20 分钟级分块回传，放在刷机脚本里容易误操作。

完整首刷仍按原文档：TTL 进 U-Boot 改环境 → TFTP 引导 initramfs → `ubiformat` + `sysupgrade`。
telnet 只用于：刷前巡检、把 initramfs/kernel 预先写入空闲槽、以及刷后应急读写。

## 五、风险与回滚

| 风险 | 概率 | 影响 | 兜底 |
| --- | --- | --- | --- |
| env 写坏 | 低（CRC 校验） | 不启动 | TTL + 写回 `env.orig.bin` |
| initramfs 不启动 | 中 | 回退原厂 | `bootcmd` 末尾 `|| zxboot`；kernel1 未动 |
| initramfs 无 SSH | 低（镜像含 dropbear/ttyd） | 无法继续 | TTL 串口；或 ttyd 7681 |
| sysupgrade 失败 | 中 | 设备无系统 | TTL + 按备份恢复原厂分区 |
| 写 NAND 掉电 | 低 | 分区损坏 | TTL + 恢复备份 |
| 无 TTL 且失败 | — | **变砖** | 无 |

**回滚前提**：刷前必须手工完成 256 MiB 全片备份（或用 TTL + 原厂编程器备份）；否则不要写任何分区。

## 六、评审待确认项

1. 是否具备 3.3V USB-TTL 与拆机条件（兜底必需）。
2. 是否接受两次 U-Boot 环境写入（这是纯软件路径不可回避的）。
3. `mtd read`/`bootm`/FIT 支持来自原文档作者实测，U-Boot 加密无法离线复核；需在设备上首次重启验证。
4. 运营商侧是否允许更换设备/PON 认证参数（SN/LOID）在 `parameter tags` 中保留，但业务侧可能限制。
5. 刷机窗口需保证供电稳定，建议 UPS/满电笔记本，禁止断电。

## 七、附：关键实测数据

- initramfs：40,924,236 B，sha256 `2ecbf556cf3c16ed21fbe061b43db789b2d15eccd217f1c98247f4779d518175`
- sysupgrade：35,850,541 B，sha256 `6c9efb04e9a7c99de9737769f58ab1e60201539a329c07b767a6bd2782cb8882`
- sysupgrade 内核成员：7,282,320 B；root squashfs：28,555,264 B
- UBI 几何：PEB 131072 B，min I/O 2048 B，LEB 126976 B（与 `ubinfo` 一致）
- 环境变量关键值：`bootdelay=1`、`fdt_high=84000000`、`ipaddr=192.168.1.1`、`serverip=192.168.1.100`
- U-Boot 版本串：`U-Boot V2.0.0P1N19 20240507152136 0x1700000 ...`
