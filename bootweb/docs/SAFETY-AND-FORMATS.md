# 固定布局、更新格式与安全边界

本文件描述已实现的离线策略，不授予实机刷写许可。地址区间均为左闭右开的物理 NAND 字节偏移。Flash 为 256 MiB，擦除块 128 KiB，页 2048 字节；实际驱动必须再次确认几何参数。

## 当前布局与保护

| 区域 | 偏移区间 | 大小 | bootweb 策略 |
| --- | --- | --- | --- |
| u-boot（含 `0x280000` env） | `0x00000000–0x00300000` | 3 MiB | 永远不写；env 只读解析 |
| others（尾部 `0x4C0000` 放 bootweb） | `0x00300000–0x00500000` | 2 MiB | 永远不写 |
| parameter tags | `0x00500000–0x00700000` | 2 MiB | 整区永远不写 |
| kernel | `0x00700000–0x01700000` | 16 MiB | 系统包最后写 |
| ubi / root | `0x01700000–0x10000000` | 233 MiB | 系统包首先写 |

本表没有 factory/recovery 分区：`struct bw_layout_info` 的 factory 字段为 0，页面隐藏对应表单；`check_recovery_size.py` 仅保留为历史离线工具。所有写操作必须先通过 `is_bad` 预检，且写窗口不得低于 `0x700000`。

## 系统更新包

使用标准 sysupgrade tar 格式，接受普通 USTAR/GNU regular tar 成员，不接受压缩 tar、PAX、扩展名称、链接和特殊文件。

目录前缀固定为 `sysupgrade-zte_f7005mv3/`，包含 `CONTROL`、`kernel`、`dtb`、`rootfs.ubi`（也接受官方 `root` 成员）四个非空文件；允许一个对应目录成员。`CONTROL` 内容固定为 `BOARD=zte_f7005mv3` 加 LF。未知成员、重复成员、路径穿越、非零填充、拼接 archive、截断和无完整终结块均拒绝。

检查 fwtool 元数据及其 CRC；要求板型、target、兼容版本匹配。可识别 fwtool signature chunk 的 CRC，但**没有签名真实性验证**，SHA256/CRC 不等于来源可信。只应使用用户信任的镜像。

kernel 必须是 ARM64/Linux/gzip uImage，load/entry 为 `0x80200000`，长度不超过 16 MiB，校验头 CRC、数据 CRC、声明长度及 gzip 头。也接受 FIT（`.itb`）：按 FDT magic 分流，仅校验容器结构（`/images` 下带内联 `data` 的镜像、`/configurations` 指向它的 `kernel` 引用），**不校验 hash/签名**。当前没有实现 gzip 解压后的内核语义验证。

DTB 检查根板型 `zte,f7005mv3`、唯一 fixed-partitions 表、五个分区（u-boot / others / parameter tags / kernel / ubi）的偏移和长度、保护分区 `read-only` 属性；可选的 `whole flash` 视图会被忽略。分区表及祖先节点不能禁用；F7005 不允许任何 `mtdN` 别名，也不允许 `/chosen/bootargs`（命令行由 U-Boot env 提供）。`rootfs.ubi` 必须是 PEB 对齐的 `UBI#` 容器，或裸 squashfs（执行时流式生成 UBI）。不做完整文件系统一致性检查。

所有成员 SHA256 和整包 SHA256 在 RAM 中计算。只能按固定顺序写入：`rootfs.ubi → kernel`；浏览器和更新包不能指定偏移。

## U-Boot 候选包（历史格式，bootweb 已拒绝）

以下格式仅保留给 `tools/package.py` 的离线检查；校验阶段直接返回 `U-Boot updates are not supported`，不会产生可刷写包。

固定为普通 tar，恰好包含：

```text
CONTROL
uboot.bin
sha256sums
```

`CONTROL` 恰好五个 LF 结尾的字段，每个字段只能出现一次：

```text
FORMAT=sk-d840n-uboot-v1
BOARD=skyworth_sk-d840n
BASE_SHA256=<当前适配基底 stage2 的 64 位小写十六进制 SHA256>
PAYLOAD_SHA256=<uboot.bin 的 SHA256>
PAYLOAD_BYTES=1441792
```

不允许 `OFFSET`、目标分区、脚本或任何附加字段。`uboot.bin` 必须恰好 `0x160000` 字节，只代表 `[0x20000,0x180000)`；2 MiB 的完整 boot.bin 会被拒绝。`sha256sums` 使用 `hash`、两个空格、成员名和 LF，恰好列出 CONTROL 与 uboot.bin。

包内基底必须匹配固化在适配构建中的基底；擦除前还会通过固定 ECC 读取实际已安装 stage2 并核对。原厂 `svn358069` 不会因为提供了 profile 就变成可写基底。安装新的 stage2 后，要重新审查对应适配基底，不能让上传包自行声明新版本可信。

除普通格式校验外，U-Boot 擦写必须通过目标平台 `verify_boot`，检查实际 BTL 装载长度、容器条件和可执行结构。当前尚无真实回调，所以不能刷 U-Boot。

## 任务与 NAND 行为

1. 一次只接收一个完整包；上传不完整或校验失败不擦除。
2. 明确确认绑定任务编号、启动期随机 token 和整包 SHA256；执行前再次检查缓冲区没有变化。
3. 擦除前校验全部目标好块容量、实际基底与保护区哈希。后一分区容量不足也必须保持零擦除。
4. 只通过已验证的厂商 ECC/坏块接口访问，不使用 raw/OOB 写入或 `run_command("nand ...")`。错误与短读都必须按失败处理。
5. 按物理分区上限跳坏块，逐页写入，并按相同好块顺序读回 SHA256。当前遇到擦写失败即停止，不自动重试或跨界寻找空间。
6. 写入成功或擦写过程中失败，都尝试再次核对 BTL、env、boot 尾部和 tags。失败不得显示成功；保护区读取失败也不视为保护已通过。
7. 确认请求重复提交不能启动第二次写入；确认响应断连仍继续原任务。刷新页面只查已有任务。写入期间仅服务有界的只读 HTTP 请求，拒绝重启、取消或替换任务。

掉电不具备事务原子性。系统包中途失败可能留下混合版本，U-Boot 更新中途掉电可能无法正常启动。写后读回成功只是本次写入完成，必须再经实际重启验证。

## HTTP 边界

只允许 `GET /`、`GET /api/state` 以及带 token 的 `POST /api/upload`、`/api/confirm`、`/api/cancel`、`/api/reboot`。无 shell、任意内存写、Flash 偏移或文件路径接口。

单头部上限 4096 字节，最多 32 个头；拒绝 chunked、Expect、重复 Content-Length、异常换行、折叠头和 GET body。设备端 Host 必须为 `192.168.9.1[:80]`，Origin 如存在也必须匹配；不启用 CORS，返回 no-store 与限制性 CSP。

token 必须来自设备熵源，不可用公开 MAC 或启动时间代替。当前设备熵源也尚未适配。网络端为无 TLS 的隔离直连恢复网段，不面向 WAN。
