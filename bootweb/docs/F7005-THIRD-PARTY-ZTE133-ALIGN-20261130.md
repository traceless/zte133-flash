# bootweb 接入指南 —— 面向第三方固件维护者（F7005MV3 / zte133-openwrt）

> 版本：2026-11-30
> 读者：第三方固件（`zte133-openwrt`）的维护者
> 目的：说明 bootweb 是什么、怎么工作、为什么要求你改这三处，以及具体怎么改。
> 约束：**不改 U-Boot 二进制**；bootweb 已刷在设备上，你只需要让固件与它的约定一致。

> **2026-12-03 当前仓库状态**：`zte133-openwrt` 已回退到 `2bd455ae2e`，F7005 DTS 恢复为 5 个实际分区，没有 `whole flash` 节点（`mtd0=u-boot`、`mtd1=others`、`mtd2=parameter tags`、`mtd3=kernel`、`mtd4=ubi`）。本文示例中的 `whole flash` 是可选兼容项，bootweb 会忽略；不要为了凑 6 节点再把它加回去。`mtdparts` 使用不含 `whole flash` 的 5 段写法。

---

## 0. 一页结论

bootweb 是运行在 **U-Boot 阶段**的裸机刷机/恢复程序，不是 Linux 里的服务。它安装固件的方式是**按固定偏移整块擦写 kernel 与 root 分区**（旧 D840N 的独立 dtb 分区已随该表删除），所以它要求你的固件满足三项约定：

1. **分区表**与 bootweb 的固定表逐项一致（偏移、大小、label、只读属性、DT 顺序）。
2. **安装包**是 tar + fwtool 元数据，kernel 为 FIT（`dtb` 成员可省略，缺省时从 FIT 内嵌的 flat_dt 提取），root 可以是裸 squashfs（设备端现场生成 `rootfs.ubi`）或**已做好的整块 UBI 容器**。
3. **U-Boot 环境变量**（不是 U-Boot 二进制）改为先引导 bootweb、再引导 FIT kernel。

三处缺一不可。第 2 节解释 bootweb 原理，第 3 节说明与第三方 5 分区布局的对齐，第 4 节给出可直接照抄的修改。

---

## 1. bootweb 的启动链

```
上电
 → BootROM（校验 0x0..0x280000）
 → 原厂 U-Boot（二进制不动）
 → bootcmd 第一条：nand read 0x93000000 0x4C0000 0x40000
 → bootm 0x93000000
      ├─ Reset 键按住 3 秒（或带 serve 参数）→ 进入网页刷机服务
      └─ 未按/未按满 → 立即返回，U-Boot 继续读 kernel 正常启动（对正常启动零影响）
 → 服务结束/重启 → 回到 U-Boot → 读 kernel → bootm
```

bootweb 镜像本身：

| 项 | 值 |
| --- | --- |
| 形态 | legacy uImage（os=U-Boot 0x11、arch=ARM64 0x16、type=standalone 1） |
| 链接/加载地址 | `0x93000000`（实测可用 DRAM 窗口内） |
| 存放位置 | flash `0x4C0000`，others 尾部 256 KiB，`nand read` 长度 `0x40000` |
| 入口 | `bootweb_standalone(argc, argv)`，遵循 `bootm` 的两参数 standalone ABI |
| 常驻条件 | 只依赖 U-Boot 已初始化的硬件状态，不重新初始化 DDR/时钟/PHY |

## 2. bootweb 的工作原理

### 2.1 为什么它住在 U-Boot 里

设备变砖时 Linux 已经不可用，唯一还能跑的代码是 U-Boot。bootweb 因此做成 U-Boot 的 standalone 镜像：由 `bootm` 装入 DRAM 执行，用完返回或重启，不改 U-Boot 镜像、不改引导分区。

### 2.2 入口门控：不影响正常启动

- 采样 Reset 键（F7005MV3：gpio0 line4 / pinctrl pin3，mux `0x10e20000[11:9]=11`，数据 `0x10d10014` bit4，低有效）。
- 采到按键后要求**持续按住 3 秒**才进服务；期间四颗 LAN 灯 250 ms 闪烁提示。
- 串口带 `serve` 参数（`bootm 0x93000000 serve`）可跳过按键直接进服务。
- 未进入服务时，入口把 pinmux 和 LED 恢复原值后**立即返回**，`bootcmd` 继续执行。

### 2.3 服务内部：不跑操作系统

bootweb 自带 lwIP、单页 HTTP、校验器、任务状态机。它**复用 U-Boot 已经初始化好的硬件**，而不是自己重新初始化：

| 能力 | 复用方式 |
| --- | --- |
| NAND 读/擦/写 | 在 DRAM 里找到 U-Boot 的 `struct mtd_info`，调用它的 `_read_oob` / `_erase` / `_write_oob`，ECC 由控制器生成 |
| 网卡 | 找到 U-Boot 的 `eth_device`（名字 `eth0`），调用 `init/send/recv`，并在 `recv` 的 RX 钩子槽上挂一次回调 |
| 串口/计时 | 直接访问 UART 寄存器、`cntfrq_el0/cntvct_el0` |
| 重启 | PSCI `SYSTEM_RESET` |

这样做的原因：重新初始化 NAND 控制器/DDR/网口风险极高，一旦失败连正常启动都没了。代价是 bootweb 与 U-Boot 的结构布局、函数 ABI 绑定，因此它**只接受已经验证过的 U-Boot 版本**（见 2.5）。

### 2.4 安装模型：固定窗口、整块写入

```
上传包（HTTP）→ 结构/元数据/指纹校验 → /api/confirm（token + 包 sha256）
→ 按固定 span 擦除 → 逐页写入（ECC 由 U-Boot 生成）→ 回读比对 → 重启
```

F7005MV3 的写入窗口是编译期固定的：

| 段 | 偏移范围 | 容量 | 说明 |
| --- | --- | --- | --- |
| kernel | `0x700000..0x1700000` | 16 MiB | 内核 payload |
| root（UBI） | `0x1700000..0x10000000` | 233 MiB | 裸 squashfs 现场生成或整块 UBI 容器，整段擦除 |

**只写这两段**。`u-boot`（含 env）、`others`（含 bootweb）、`parameter tags` 都不在写窗口内。任何越界、回读不一致、坏块处理失败都会中止，不会“写一半报成功”。

### 2.5 安全边界（为什么它“挑剔”）

- 默认构建不挂接厂商 ABI；只有显式编译“写构建”才具备写能力。
- 每次启动生成随机 token；`/api/confirm` 必须同时给出任务 id 和**整包 sha256**；所有 POST 需要 token。
- **设备指纹**：读取 flash `0x0..0x20000` 的 SHA256，必须等于编译进 bootweb 的期望值，否则服务不启动。
- **布局校验**：安装包里的 DTB 必须逐项匹配固定分区表（label/offset/size/read-only/顺序），否则拒收。这是防止把包写到别的布局上的最后一道闸门，**不能为了省事放宽**。
- 明确不做：U-Boot 自身更新、F7005 的 env 修复、在设备上创建/更新 UBI 卷（`rootfs_data` 由首启 fstools 创建，bootweb 只生成静态 `rootfs` 卷）。

### 2.6 它接受什么样的包

tar（USTAR，无 PAX/GNU 扩展）+ fwtool 元数据，结构如下：

```
sysupgrade-zte_f7005mv3/
├── CONTROL          内容必须逐字为 "BOARD=zte_f7005mv3\n"
├── kernel           FIT（.itb）或 legacy uImage，≤16 MiB
├── dtb              可选，仅用于布局校验；缺省时从 FIT 内嵌 flat_dt 提取
└── root / rootfs.ubi  裸 squashfs（标准 sysupgrade.bin，现场生成 UBI）或整块 UBI 容器（"UBI#" 开头、128 KiB PEB 对齐）
```

元数据要求：`metadata_version=1.1`、`version.board=zte_f7005mv3`、`version.target=zte/zx279133`、`supported_devices` 含 `zte,f7005mv3`；完全相同的重复项会被容忍。若 `kernel` 是 legacy uImage 而非 FIT，则必须提供独立的 `dtb` 成员。

整包 ≤ **120 MiB**（设备端上传缓冲）；squashfs 根逐 PEB 流式生成 UBI，不再需要第二份缓冲，因此整包上限即约 **120 MiB**（root 还须放得下 233 MiB UBI 分区，远大于此）。

---

## 3. 与第三方 5 分区布局的对齐

| 项 | 第三方 / 本仓库布局 | bootweb 约定 | 结论 |
| --- | --- | --- | --- |
| 布局 | kernel `0x700000`、ubi `0x1700000`、5 个分区 | 同一张 5 分区表；bootweb 位于 others 尾部 `0x4C0000` | 已对齐 |
| kernel | FIT（`.itb`，DTB 内嵌），无独立 dtb 成员 | FIT 可接受；缺 dtb 时从内嵌 `flat_dt` 提取 | 无冲突 |
| root | 裸 squashfs | 设备端现场生成 UBI；预构建 UBI 原样写入 | 无冲突 |
| env | `bootcmd` 直接读 kernel | 必须先 bootweb 再 kernel | 需改 `bootcmd` |

bootweb 仍然“闭着眼睛按偏移写”，布局校验逐项比对 5 个实际分区的 label/offset/size/read-only/顺序：`u-boot + others + parameter tags + kernel + ubi`。`whole flash` 是供绝对偏移访问的整片视图，可读写；它可有可无，bootweb 会忽略，不参与写入。

---

## 4. 具体怎么改

### 4.1 DTS 分区表

文件：`target/linux/zte/files/arch/arm64/boot/dts/zte/zx279133-zte-f7005mv3.dts`

把 `partitions` 下现有 5 个节点替换为下面 8 个。**顺序、label、reg、read-only 都不能改**（bootweb 逐项比较）：

```dts
		partitions {
			compatible = "fixed-partitions";
			#address-cells = <1>;
			#size-cells = <1>;

			/* DT 顺序 = /dev/mtdN 编号 */
			whole-flash@0 {
				label = "whole flash";
				reg = <0x00000000 0x10000000>;
			};

			/* Secure-boot 镜像；永不写入 */
			u-boot@0 {
				label = "u-boot";
				reg = <0x00000000 0x00300000>;
				read-only;
			};

			/* 原厂 "others"：BootImageNum / DownloadState；
			 * 前 4 KiB 原厂数据，尾部 256 KiB 放 bootweb */
			partition@300000 {
				label = "others";
				reg = <0x00300000 0x00200000>;
				read-only;
			};

			partition@500000 {
				label = "parameter tags";
				reg = <0x00500000 0x00200000>;
				read-only;
			};

			/* FIT 内核（DTB 内嵌），payload ≤16 MiB */
			partition@700000 {
				label = "kernel";
				reg = <0x00700000 0x01000000>;
			};

			partition@1700000 {
				compatible = "linux,ubi";
				label = "ubi";
				reg = <0x01700000 0x0e900000>;
			};
		};
```

注意：

- `whole-flash@0` 与 `u-boot@0` 节点名不同但 unit-address 相同，是允许的；同一层不能重名。
- `whole flash`/`u-boot` 是有意重叠，与设备实际布局一致；env 仍在 `0x280000`，但不单独建节点。
- 不要添加 `mtdN` 的 `/aliases`；bootweb 明确拒绝带 mtd 别名的 DTB。
- `/chosen` 只保留 `stdout-path`，**不要**加 `bootargs`（本树命令行由 `CONFIG_CMDLINE_FORCE` 提供，见 4.3）。
- bootweb 不再单独建节点，而是放在 `others` 尾部 `0x4C0000..0x500000`；`others` 前 4 KiB 的原厂数据必须保留。
- 2026-11-30 起 label 由临时名 `bootflags` 改为原厂 `others`；bootweb 只接受 `others`，改名前的旧包需重新构建。

### 4.2 镜像配方

文件：`target/linux/zte/image/pon-onus.mk`

**(a) 在 `define Device/zte_f7005mv3` 之前加 UBI 生成器**（PEB 128 KiB、page 2 KiB、LEB 126976、rootfs 静态卷 + 预格式化 `rootfs_data` 数据卷）：

> 卷名必须是 **`rootfs_data`**，不要照抄我方树里的 `Plugin`。`Plugin` 是我方通过 `/etc/fstools-shared-overlay` 做的私有重定向；你们的 F7005 没有安装该文件（`CONFIG_PACKAGE_zte-fwslot` 未开），fstools 只认标准的 `rootfs_data`。写错卷名的现象是：系统能启动，但 overlay 挂不上，改配置重启就丢。

```make
F7005_PEB_SIZE := 131072
F7005_PAGE_SIZE := 2048
F7005_LEB_SIZE := 126976
F7005_ROOTFS_BYTES := 25141248      # 24 MiB 卷
F7005_ROOTFS_DATA_LEBS := 1614

define f7005_ubinize
	cp $(IMAGE_ROOTFS) $(1).rootfs.squashfs
	@sz=$$(stat -c%s $(1).rootfs.squashfs); \
	 pad=$$(( (4096 - sz % 4096) % 4096 )); \
	 [ $$pad -eq 0 ] || dd if=/dev/zero bs=1 count=$$pad >> $(1).rootfs.squashfs 2>/dev/null
	mkdir -p $(1).empty
	$(STAGING_DIR_HOST)/bin/mkfs.ubifs -r $(1).empty \
		-m $(F7005_PAGE_SIZE) -e $(F7005_LEB_SIZE) \
		-c $(F7005_ROOTFS_DATA_LEBS) -o $(1).data.ubifs
	( \
		echo '[rootfs]'; \
		echo 'mode=ubi'; \
		echo 'vol_id=0'; \
		echo 'vol_type=static'; \
		echo 'vol_name=rootfs'; \
		echo 'vol_size=$(F7005_ROOTFS_BYTES)'; \
		echo 'image=$(1).rootfs.squashfs'; \
		echo '[rootfs_data]'; \
		echo 'mode=ubi'; \
		echo 'vol_id=1'; \
		echo 'vol_type=dynamic'; \
		echo 'vol_name=rootfs_data'; \
		echo 'image=$(1).data.ubifs'; \
	) > $(1).ini
	$(STAGING_DIR_HOST)/bin/ubinize -o $(1) \
		-p $(F7005_PEB_SIZE) -m $(F7005_PAGE_SIZE) \
		-s $(F7005_PAGE_SIZE) -O $(F7005_PAGE_SIZE) $(1).ini
	rm -rf $(1).ini $(1).rootfs.squashfs $(1).data.ubifs $(1).empty
endef

define Build/f7005-bootweb-root-ubi
	@test $$(stat -c%s $(IMAGE_ROOTFS)) -le $(F7005_ROOTFS_BYTES) || { \
		echo "rootfs.squashfs exceeds the 24 MiB rootfs volume" >&2; exit 1; }
	$(call f7005_ubinize,$$@.root.ubi)
	@sz=$$(stat -c%s $$@.root.ubi); \
	 test $$((sz % $(F7005_PEB_SIZE))) -eq 0 || { \
		echo "rootfs.ubi is not a whole number of PEBs: $$sz bytes" >&2; \
		rm -f $$@.root.ubi; exit 1; }
endef
```

**(b) 设备块新增一个只给 bootweb 的产物**：

```make
define Device/zte_f7005mv3
  $(Device/zte-xgpon-onu-nand-ubi)
  DEVICE_VENDOR := ZTE
  DEVICE_MODEL := ZXHN F7005MV3
  DEVICE_DTS := zx279133-zte-f7005mv3
  KERNEL_SIZE := 16384k
  SUPPORTED_DEVICES += zte,f7005mv3 zte,zxhn-f7005mv3
  # sysupgrade.bin 保持原样（root=裸 squashfs，给 Linux 侧 sysupgrade 用）
  # bootweb.bin 是给 bootweb 的安装包：FIT kernel + 整块 rootfs.ubi（dtb 可选，仅校验）
  IMAGES := sysupgrade.bin bootweb.bin
  IMAGE/bootweb.bin := f7005-bootweb-root-ubi | \
	sysupgrade-tar rootfs=$$@.root.ubi \
		dtb=$$(KDIR)/image-$$(firstword $$(DEVICE_DTS)).dtb | append-metadata
endef
TARGET_DEVICES += zte_f7005mv3
```

要点：

- 目录名和 CONTROL 由 `sysupgrade-tar` 自动生成（`BOARD_NAME` 为空 → `DEVICE_NAME=zte_f7005mv3`），元数据由 `append-metadata` 生成，天然满足要求。
- kernel 成员仍是 FIT，不需要改；bootweb 已支持 FIT 结构校验（`/images` 内联数据 + `/configurations/kernel` 引用），不校验 hash/签名。
- 前提：构建机能产出 `staging_dir/host/bin/ubinize` 和 `mkfs.ubifs`（启用 UBI 相关选项或 `make tools/mtd-utils`）。

### 4.3 U-Boot 环境变量（二进制不动，只改 env）

在 U-Boot 控制台执行（按实际 MAC 等保留原有变量）：

```
setenv bootcmd 'nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000; nand read 0x88000000 0x700000 0x1000000; bootm 0x88000000'
saveenv
```

说明：

- 第一条读的是 **bootweb**；`bootm` 返回后自动落到第二条读 **FIT kernel**。
- FIT 内部带 DTB，因此 `bootm 0x88000000` 不需要第三个参数；F7005 不再写独立 dtb 槽位，包里的 `dtb` 或 FIT 内嵌 DTB 仅用于布局校验。
- kernel 载入地址取 `0x88000000`：FIT 上限 16 MiB 时占 `0x88000000..0x89000000`，与内核解压区（`0x80200000` 向上）和 `fdt_high=0x84000000` 均不重叠；若取 `0x82000000`，大内核解压后可能覆盖 FIT 源。
- **zte133-openwrt 目标树不需要设置 env `bootargs`**：内核启用 `CONFIG_CMDLINE_FORCE=y`，会忽略 env 的 bootargs；且 `patches-7.3/265-mtd-ubi-auto-rootfs-ubiblock.patch` 会在 `rootfs` 卷 attach 且 `ROOT_DEV == 0` 时自动把 `ubiblock` 设为根设备。若将来关闭 `CMDLINE_FORCE`，再补：
  `setenv bootargs 'console=ttyAMA0,115200n8 root=/dev/ubiblock0_0 rootfstype=squashfs ubi.mtd=ubi ubi.block=0,rootfs ro rootwait'`
- DTS `/chosen` 仍只保留 `stdout-path`。

---

## 5. 体积与格式硬限制

| 项 | 上限 | 超限后果 |
| --- | --- | --- |
| 整包（bootweb.bin） | 120 MiB 缓冲；squashfs 根流式生成 UBI | 超出缓冲时拒绝上传 |
| kernel 成员 | 16 MiB | 校验失败 |
| root | 裸 squashfs（标准 `sysupgrade.bin`，设备端生成 UBI）或预构建 `rootfs.ubi`（233 MiB 内、128 KiB 对齐、`UBI#` 开头） | 校验失败 |
| bootweb 镜像 | 256 KiB（others 尾部） | U-Boot 读取/启动失败 |
| squashfs | ≤24 MiB 卷大小 | 构建期失败 |

---

## 6. 自检清单（不需要设备也能做）

1. **包结构**
   ```
   tar tvf <设备>-bootweb.bin | awk '{print $3, $6}'
   ```
   期望：`sysupgrade-zte_f7005mv3/`、`CONTROL`、`kernel`、`rootfs.ubi`（`dtb` 可选）。
2. **CONTROL 逐字**
   ```
   tar xOf <包> sysupgrade-zte_f7005mv3/CONTROL | od -c | head
   ```
   期望：`BOARD=zte_f7005mv3\n` 之后没有任何多余字节。
3. **root 是 UBI 且对齐**
   ```
   tar xOf <包> sysupgrade-zte_f7005mv3/rootfs.ubi > /tmp/rootfs.ubi
   xxd -l 4 /tmp/rootfs.ubi                      # 55424923 -> "UBI#"
   stat -c%s /tmp/rootfs.ubi                     # 必须是 131072 的整数倍
   ```
4. **kernel 是 FIT 或 uImage**
   ```
   tar xOf <包> sysupgrade-zte_f7005mv3/kernel | xxd -l 8
   # d0 0d fe ed -> FIT；27 05 19 56 -> legacy uImage
   ```
5. **DTB 分区表与本文第 4.1 节一致**
   ```
   dtc -I dtb -O dts -o - <dtb 文件> | sed -n '/partitions {/,/};/p'
   ```
   逐项核对 8 个 label、offset、size、read-only、顺序。
6. **体积**：`ls -l <包>` ≤ 120 MiB（squashfs 根流式生成 UBI，无需额外留空间）；kernel ≤16 MiB；dtb 仅需通过布局校验（不再受槽位大小限制）。
7. **元数据**：`tail -c 512 <包> | strings | grep -E 'metadata_version|board|target|supported'`，确认 board/target/devices。

## 7. 上板联调顺序

1. 刷入 bootweb（写构建，`--f7005-base` 用本机 `0x0..0x20000` 的 SHA256），回读校验。
2. 写入第 4.3 节的 env，冷启动验证：不按键时直接进 Linux，按 Reset 3 秒进网页服务。
3. 浏览器打开 `http://192.168.9.1`，上传 `bootweb.bin`，确认 `success`（写入计划为 `2/2`）。
4. 断电冷启动，确认：
   - 进 Linux，`root=/dev/ubiblock0_0`，overlay 可写，配置掉电保留；
   - 回读 bootweb 区（others 尾部 `0x4C0000..0x500000`）未变化；
   - `cat /proc/mtd` 与第 4.1 节一致。
5. 异常场景：擦除中断电、写 50% 断电、回读失败，确认仍能重新进 bootweb。

## 8. 交付物（给 bootweb 维护方）

- 修改后的 DTS 与 `pon-onus.mk`；
- 生成的 `*-bootweb.bin`（或至少它的 `tar tvf` 输出与 sha256）；
- 最终使用的 `bootcmd` / `bootargs` 原文；
- 设备侧 `cat /proc/mtd`、冷启动串口日志、安装后 `success` 截图/日志。

## 9. 常见拒收原因对照

| 现象/报错 | 原因 | 改法 |
| --- | --- | --- |
| `wrong system CONTROL board` | 目录名或 CONTROL 不是 `zte_f7005mv3` | 用本文的 `sysupgrade-tar` 配方重新打包 |
| `wrong metadata board/target` | 元数据 board/target/devices 不匹配 | 由 `append-metadata` 自动生成，不要手改 |
| `FDT layout mismatch` | 分区 label/offset/size/顺序不符 | 按 4.1 节对齐，不要只改一部分 |
| `FDT must describe 5 partitions` | 分区数量不对 | 按 4.1 节替换（whole flash 可选） |
| `unexpected mtd alias` | DTS 里有 `mtdN` 别名 | 删除 `/aliases` 中的 mtd 项 |
| `invalid/truncated uImage size` 或 FIT 被拒 | kernel 既不是合法 uImage 也不是合法 FIT | 确认 magic：`d00dfeed` 为 FIT，需含 `/images` 内联数据和 `/configurations/kernel` 引用 |
| `rootfs.ubi is not a PEB-aligned UBI image` | 预构建 UBI 未对齐 | 用 4.2 节 `f7005_ubinize` 生成，或直接使用裸 squashfs root |
| `image exceeds fixed partition capacity` | kernel/root 超限 | 见第 5 节 |
| 网页打不开 / 服务不起 | 设备指纹不匹配或 Reset 门控未通过 | 用本机首 128 KiB 的 SHA256 重新编译 bootweb；上电 3–4 秒后再按住 Reset 约 4 秒 |

## 10. 术语与地址速查

| 名称 | 值 |
| --- | --- |
| bootweb 链接/加载地址 | `0x93000000` |
| bootweb 区 | `0x4C0000`，others 尾部 256 KiB |
| kernel 分区 / 写窗口 | `0x700000`，16 MiB（不再有 dtb 槽位） |
| ubi 分区 / 写窗口 | `0x1700000`，233 MiB |
| 设备指纹窗口 | flash `0x0..0x20000`（128 KiB）SHA256 |
| NAND 几何 | page 2048 B、erase block/PEB 128 KiB、OOB 128 B |
| 服务地址 | `192.168.9.1:80`，主机 `192.168.9.2/24` |
| 关键接口 | `GET /api/state`、`POST /api/upload`、`POST /api/confirm`、`POST /api/reboot` |

## 11. 实机验证记录（2026-11-30）

在 ZTE F7005MV3 上完成了一次完整接入，结论如下。

### 11.1 已验证（首次接入，预构建 UBI）

| 项 | 结果 |
| --- | --- |
| bootweb 构建 | raw 126072 B，uImage 126136 B；写入 `0x700000` 后回读 CRC 一致 |
| 指纹 | `becab8d8baae720bfd80600863f9272bf2431632aa5245935bc27df861539ae0` |
| 刷机包 | 17,234,181 B，sha256 `3d20c42959b2f727192f8155aa0703aaa5d623d7757982f75179a4f9e0514fda` |
| 校验 | `/api/state` → `ready`，写入计划 rootfs.ubi/dtb/kernel 正确（当时仍含 dtb 槽位） |
| 写入 | `/api/confirm` 后 `success`，3/3 校验通过，耗时约 30 秒 |
| 启动 | 重启进入 ImmortalWrt 25.12.1 / Linux 7.3.6 |
| 分区 | mtd5=bootweb、mtd6=kernel、mtd7=ubi，8 节点完全匹配 |
| UBI | rootfs 198 LEB（23.9 MiB），rootfs_data 1614 LEB（195.4 MiB） |
| Overlay | `/dev/ubi0_1` 可用 178.7 MiB |
| 网络 | `pon` 与 `lan1..4` MAC 连续继承 `54:2b:76:8b:0b:ea..ee` |

### 11.2 本次遇到的问题与处理

| 现象 | 原因 / 处理 |
| --- | --- |
| 上传报 `chunked/Expect uploads are unsupported` | curl 对大文件自动加 `Expect: 100-continue`；加 `-H 'Expect:'` |
| 上传报 `missing/invalid fwtool trailer` | 包尾必须有 fwtool 元数据，用 OpenWrt `fwtool -I` 追加 |
| 上传报 `fwtool CRC mismatch` | bootweb 使用 `crc_run(...,0xffffffff)`（无最终取反）；不要手工用 zlib 值 |
| 上传报 `missing/duplicate supported device identifiers` | `append-metadata` 生成重复 `zte,f7005mv3`；现版本已容忍完全相同的重复项，无需再手工去重 |
| `nand erase.part` 报不支持 | 该 U-Boot 未编入 mtdparts 支持；用裸偏移 `nand erase/write` |
| `bootm ... serve` 报 Wrong Image Format | 之前执行过普通 `bootm`，RAM 镜像被改写；重新 `nand read` 后再执行 |
| `/api/state` 的 `env.needs_repair=true` | 本次未影响启动，bootcmd 已生效；原因待查，暂不要触发 env 修复 |
| TFTP 69 端口绑定失败 | 普通用户无权限；用 root 或改用非标准端口（需 U-Boot 支持 `tftpdstp`） |

### 11.3 尚未完成

- 断电/擦写中断等异常场景测试；
- `env.needs_repair` 的 CRC/version 口径需要与本站 U-Boot env 实现核对；
- ~~标准 `sysupgrade.bin`（裸 squashfs root）现场生成 UBI 尚未在真机执行写入~~ —— 已完成实机验证，见 11.4。

### 11.4 标准 sysupgrade.bin 支持（2026-11-30 新增）

bootweb 现在同时接受两种 root：

| root 内容 | 处理 |
| --- | --- |
| 裸 squashfs（标准 `sysupgrade.bin` 的 `root`） | 设备端按 libubigen 格式生成 UBI 流后写入 |
| 预构建 `rootfs.ubi`（`UBI#`、128 KiB 对齐） | 原样写入（原有路径） |

生成参数：

- PEB 131072、page 2048、VID 偏移 2048、data 偏移 4096、LEB 126976；
- `rootfs` 静态卷大小 = `ceil(squashfs 长度 / LEB)`（真实 7.5 MiB rootfs 约 60 LEB）；
- `rootfs_data` 动态卷 = `总 PEB - 2 layout - rootfs LEB - 42`（约 1752 LEB；42 PEB 坏块余量）；
- 只写 layout + rootfs PEB；`rootfs_data` 保持擦除，首启由 fstools 格式化；
- 生成流仍走原有“跳过坏块、LEB 编号不变”的写入路径；
- `image_seq` 由 squashfs 内容 CRC 派生，换包后序列号随之变化。

验证情况：主机侧 69 项测试全部通过，包括生成 UBI 的卷表/头字段、首块坏块重定位、以及原预构建 UBI 路径不回归；用真实 `sysupgrade.bin` 的 7,564,288 B root 生成 8,126,464 B UBI，与 `ubinize`（同 PEB/page/vol_size）字节级完全一致。

真机验证（2026-11-30，`bootweb-f7005-ubi.img` 133,160 B，已写入 `0x700000`，回读 CRC32 `0x402f70e6` 与主机一致）：直接上传标准 `sysupgrade.bin` → 确认页显示 root 生成 8,126,464 B → 执行 3/3 success（当时仍写 dtb 槽位；新版本为 2 步）→ 重启进入 Linux 7.3.6。`mtdinfo -u` 显示 `rootfs` 60 LEB（7.2 MiB）、`rootfs_data` 1752 LEB（212.1 MiB），`/overlay` 可用 189.3 MiB。标准 sysupgrade 的重复 `supported_devices` 与缺失 `dtb` 成员（改从 FIT 内嵌 DTB 提取）均已兼容。

### 11.5 后续修复与分区改名（2026-11-30）

| 项 | 结论 |
| --- | --- |
| 标准 sysupgrade 在线生成 UBI | 已实机验证：裸 squashfs root 现场生成，见 11.4；与 `ubinize` 字节级一致 |
| 缺 `dtb` 成员 | 已支持：从 FIT 内嵌的 `flat_dt` 提取，仍执行同一套分区表校验；legacy uImage 内核仍需独立 dtb |
| `supported_devices` 重复 | 完全相同的重复项已容忍；缺失或冲突仍拒绝 |
| 确认页 rootfs 长度 | 生成模式下显示实际生成长度（此前显示 0） |
| 分区名 `bootflags` → `others` | DTS 与 bootweb 内置表均已改为原厂名 `others`；不再接受旧标签，旧包需重新构建 |
| kernel 尾部 dtb 槽位 | 写入与启动探测均已移除：写入计划为 `rootfs.ubi → kernel` 两步，布局由编译期固定；dtb 仍从成员或 FIT 提取并做布局校验。已随 5 分区布局实机验证 |
| 5 分区布局 | bootweb 移入 others 尾部 `0x4C0000`，kernel 下移到 `0x700000`，ubi 扩为 233 MiB；DTS/bootweb 校验/写窗口/bootcmd 均已同步。`0x4C0000..0x500000` 实测全 `0xFF`，others 分区坏块数 0。**已实机验证**：rootfs_data 1760 LEB，overlay 可用 190.2 MiB |
| whole flash 校验 | 5 个实际分区必需且逐项校验；`whole flash` 视图可有可无，bootweb 忽略，不再因缺少该节点拒收 5 节点 DTB |
| bootweb 加载地址 | 固定为 `0x93000000`，bootcmd/`serve` 命令同步；120 MiB 缓冲落在实测窗口 `0x93000000..0x9D6F9000` 内。已实机验证 |
| 上传缓冲 | `BW_UPLOAD_BYTES` 24 MiB → 120 MiB；UBI 改为逐 PEB 流式生成，整包上限约 120 MiB，页面按 `upload_capacity` 显示。已用 1.4.0 的 36.2 MB 包完成端到端写入验证 |

分区改名后，建议同步更新 U-Boot 环境中的 `mtdparts`（仅保持环境一致，内核以 DTB 为准）；`/proc/mtd` 中 mtd2 将显示 `others`，不再有独立的 u-boot-env/bootweb 节点。旧固件的 DTB 仍是 `bootflags`，新 bootweb 会拒收，需重新构建后再刷。

> 命名提醒：本文中的 `bootweb.bin` 指网页刷机包；bootweb 程序本身是 `bootweb-f7005.img`（uImage，写入 others 尾部 `0x4C0000`），两者不要混用。

### 11.6 5 分区迁移顺序（2026-11-30 已执行）

1. 重编固件（DTS 已改为 5 分区）和 bootweb 镜像；
2. U-Boot 下先把新 bootweb 写到 `0x4C0000`（当前镜像 135,144 B = `0x20fe8`，sha256 `3c4b098c…dfdad92`，整文件 CRC32 `0x80582DDC`）：
   `nand erase 0x4c0000 0x40000` + `nand write 0x93000000 0x4c0000 0x20fe8`，再 `nand read 0x93000000 0x4c0000 0x40000; crc32 0x93000000 0x20fe8`（应为 `0x80582DDC`）；
3. 更新 `bootcmd`/`mtdparts` 并 `saveenv`；
4. 重启时按住 Reset（或执行 `bootm 0x93000000 serve`）进入新 bootweb；
5. 上传新 `sysupgrade.bin`，确认页应为 `rootfs.ubi → kernel` 两步，root 起点 `0x1700000`；
6. 重启进入 Linux，核对 `/proc/mtd` 为 5 分区、`rootfs_data` 约 1760 LEB。

注意：第 3 步之后 `0x700000` 不再是启动入口；在第 5 步完成前 Linux 无法启动是预期行为，不要断电。

5 分区首次刷写实测（当时 bootweb 仍为 `0x98000000` / 24 MiB）：新 `sysupgrade.bin`（14,817,581 B / sha256 `5d07fb42…b5863c49`）上传后确认页显示 `rootfs.ubi 8,126,464 B → kernel 7,248,916 B`，写入 `2/2 success`；重启后 `/proc/mtd` 为 whole flash + 5 分区，`rootfs_data` 1760 LEB，overlay 可用 190.2 MiB。

### 11.7 0x93000000 / 120 MiB 实机验证（2026-11-30）

- F7005 bootweb 链接/加载地址改为 `0x93000000`，上传缓冲改为 120 MiB；U-Boot 的 `bootcmd`/`bootweb` 已更新（kernel 载入地址统一为 `0x88000000`）并 `saveenv`，重复的 `bwsvc` 已删除。
- 新镜像 135,144 B / 整文件 CRC32 `0x80582DDC` 写入 `0x4C0000`，U-Boot 回读 crc32 一致；Linux 内设备 sha256 `3c4b098c…dfdad92`。
- 新 bootweb `/api/state` 返回 `upload_capacity=125829120`、`max_squashfs_package=62914560`（当时仍是整份 UBI 缓冲策略；流式版本改为 125829120，见下条）。
- 用旧 1.4.0 包（36,229,421 B，5 节点 DTB，无 `whole flash`）完成端到端写入：上传 `ready`（`rootfs.ubi 30,146,560 B → kernel 7,282,324 B`），`/api/confirm` 后擦除/写入/回读 `2/2 success`，自动重启进入 Linux 7.3.4；`/proc/mtd` 为 5 节点，`/dev/ubi0_1`（rootfs_data）总 176.2 MiB、可用 171.4 MiB；`others` 内 bootweb sha256 仍为 `3c4b098c…dfdad92`。流式生成版本重复一次，结果一致。
- 取消并重启后当前固件正常启动，`/proc/mtd` 为 5 个实际分区；`others`（无 `whole flash` 的 DTB 中为 `/dev/mtd1`，6 节点 DTB 中为 `/dev/mtd2`）偏移 `0x1C0000` 处 bootweb sha256 为 `3c4b098c…dfdad92`。
- 2026-12-01 起的构建把 UBI 改为逐 PEB 流式生成（不再占用第二份缓冲），`max_squashfs_package` 从 `capacity/2` 改为 `capacity`（120 MiB）；同时按 F7005 实际布局解析 `0x280000` 的 env（标准 CRC、无 `envver`）：`/api/state` 返回 `env.known=true、needs_repair=false、crc_ok=true、ethaddr=54:2b:76:8b:0b:ea`，但仍不执行 env 修复。
- 设备 env 已清理：删除 `tftpdstp`、`filesize`、`fileaddr`、`initrd_start/end`、`fdtcontroladdr`；保留 `bootargs` 作为 `CONFIG_CMDLINE_FORCE` 关闭时的兜底，并已 `saveenv`、重启验证。

### 11.8 U-Boot 环境变量核对（2026-11-30）

`printenv` 现状（已 `saveenv` 并重启验证）：

| 变量 | 当前值 | 结论 |
| --- | --- | --- |
| `bootcmd` | `nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000; nand read 0x88000000 0x700000 0x1000000; bootm 0x88000000` | 正确：先 bootweb 后 kernel；kernel 载入 `0x88000000`，与解压区/`fdt_high` 隔离 |
| `bootweb` | `nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000 serve` | 正确，与 `bootcmd` 第一段一致；原重复的 `bwsvc` 已删除 |
| `bootargs` | `console=ttyAMA0,115200n8 vid=5 mem=512M ubi.mtd=ubi ubi.block=0,rootfs root=/dev/ubiblock0_0 rootfstype=squashfs ro rootwait` | 内核启用 `CONFIG_CMDLINE_FORCE`，该项被忽略；保留仅作参照，不是启动依据 |
| `mtdparts` | `256m@0x0(whole flash),3m@0x0(u-boot),2m@0x300000(others),2m@0x500000(parameter tags),16m@0x700000(kernel),233m@0x1700000(ubi)` | 与 5 分区 DTB 一致；内核以 DTB 为准 |
| `bootdelay` | `1` | 1 秒中断窗口，符合按住 Reset / 串口打断的用法 |
| `ethaddr` | `54:2b:76:8b:0b:ea` | 原厂 MAC，勿改 |
| `ipaddr` / `serverip` | `192.168.1.1` / `192.168.1.22` | 仅刷机时使用；`serverip` 指向当前 TFTP 主机 |
| `filesize` / `fileaddr` / `fdtcontroladdr` / `initrd_*` | `1ff18` / `93000000` / `9ee5cc50` / `0` | `saveenv` 会把运行时变量一并存盘，均为上次 `tftpboot`/启动的残留，启动时会被重新赋值，无影响（`filesize` 已过时，仅显示用） |
| `tftpdstp` | `6969` | 命名像 TFTP 目的端口，但实测 RRQ 仍到达主机 69 端口并传输成功；本 U-Boot 未按此值发往 6969，确认前不要依赖它 |

已处理的两点（2026-11-30 已 `saveenv` 并重启验证）：

1. `bootweb` 变量原为 D840N 旧布局（`0x98000000`、kernel 偏移 `0x700000` 读 1 MiB），已改为
   `setenv bootweb 'nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000 serve'`，并删除重复的 `bwsvc`。
2. kernel 载入地址已由 `0x82000000` 统一为 `0x88000000`：
   `setenv bootcmd 'nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000; nand read 0x88000000 0x700000 0x1000000; bootm 0x88000000'; saveenv`。
   `flash-script/f7005_env.py` 的 `DEFAULT_BOOTCMD`、README 与教程已同步；重启实测正常进入 Linux。
