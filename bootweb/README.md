# ZTE F7005MV3 bootweb

这是独立的轻量恢复程序开发版本，不是可刷 U-Boot。

已实现单页前端、无操作系统的 HTTP 服务、lwIP TCP 桥、更新包校验、固定目标 NAND 擦写引擎、单任务状态机和离线工具。

默认构建仍链接 `adapter/vendor_unverified.c`，始终拒绝启动。F7005MV3 的 RAM 构建（`adapter/vendor_ram.c`，需 `--vendor-ram`）在运行时发现 MTD/以太网结构；`--vendor-write` 额外开放 kernel+root 写入。只有这类 F7005 构建产物才允许刷入，其余构建仍是未适配占位。

F7005MV3 的 vendor U-Boot 链接基址固定为 `0x82000000`，映像重定位到 DRAM 顶端：512 MiB 机器位于 `0x9E000000..0xA0000000`，1 GiB 机器位于 `0xBE000000..0xC0000000`。bootweb 从实时 `gd` 指针选择对应窗口，并把同一窗口用于 `gd`/`relocaddr` 校验、MTD/以太网结构扫描和 U-Boot 函数指针校验。1 GiB 配置已在实机验证 serve 模式、3 秒 Reset 门控后的正常启动以及 kernel+rootfs 的完整刷写。

G7716V6（ZX279133，1 GiB，原厂 14 分区）目前只有**安装器构建**：`--board g7716 --vendor-ram --vendor-write --g7716-base <sha256>`。它保留原厂分区（含 `wlan` 里 QCN9224 校准与 `usercfg` 光校准），不提供整机固件刷写，只能维护 `others` 尾部 `0x4C0000..0x500000` 的 bootweb 槽。Reset 键已在实机确认：`gpio1 line9` 低有效（gpio1 line9 = GPIO25 → pinctrl pin 66 = p5-0，bank5 mux `0x10e20014` bits[1:0]=3，输入 `0x10d10054` bit9；按住拉低、松开恢复 1）。窗口指示灯也已实测：`gpio4` line2..line5 依次驱动面板 **LAN1–LAN4**（低有效，pinctrl pin 62–65 = `0x10e20010` bits[11:8]，本来就是 GPIO、DIR 也是输出，只需写 SET/CLEAR），bootweb 在 3 秒窗口内让四个灯同闪、进入 serve 后四灯常亮，正常启动则恢复原状态。U-Boot 链接基址由 `gd` 的 `relocaddr/reloc_off` 在运行时推导，不写死猜测值。按住 Reset 3 秒进入页面；也可用 `bootm 0x93000000 serve` 强制进入。

## 已实现与仍缺少的部分

| 部分 | 当前状态 |
| --- | --- |
| 单文件 HTML | 小于 32 KiB，无框架、CDN、外部字体或外部资源 |
| 校验核心、任务状态机、擦写引擎 | 可编译；仅在电脑内存 NAND 模型上验证 |
| 原生 HTTP 服务 | 已用同一份 C 代码测试上传、确认、断连与写入期间的状态查询 |
| TCP 网络栈 | 实际 lwIP 代码通过内存以太网测试；没有测试设备 DMA/网口 |
| 厂商薄适配层 | 尚未接通；重定位、缓存、原始收帧、ECC/BBT、看门狗都待验证 |
| RAM 入口与 Reset 入口 | 四参数命令入口与连续按住 3 秒逻辑已实现；地址、按键 GPIO 和电平未实测 |
| U-Boot 更新包生成 | 工具已实现；不等于生成了含 bootweb 的可启动 U-Boot |
| 常驻补丁 / 241 MiB 根分区 | 未实施，必须先通过 RAM 实机验证 |
| 4 MiB Linux 后备 | 仅实现硬体积检查；现有样本超限，没有划恢复区 |
| F7005 标准 sysupgrade / 在线生成 UBI | 已实现；旧 8 分区布局已实机验证；5 分区布局（bootweb @`0x4C0000`、kernel @`0x700000`、ubi @`0x1700000`）已实机验证，rootfs_data 1760 LEB、overlay 可用 190.2 MiB |

实现按“未知即拒绝”处理。配置文件、上传内容、测试通过结果均不能解锁厂商适配层。

## 在当前 Windows 工作区构建

依赖：Python 3.13、Zig 0.14.1、lwIP 2.2.0。构建脚本不下载安装软件，不连接设备。Capstone 和 IDA 仅用于可选的静态逆向，不是编译恢复程序的依赖。

当前已验证的路径：

```powershell
Set-Location 'C:\UGit\openwrt\SK-D840N\ci-build-repo'
$env:PYTHONUTF8 = '1'
& 'C:\Python313\python.exe' 'C:\UGit\openwrt\SK-D840N\ci-build-repo\bootweb\tools\verify.py'
```

该命令重新编译生产校验库、独立的合成基底测试库、原生 HTTP 测试库、网络测试库和 AArch64 ELF；运行全部离线测试，并写入 `.build/offline-verification.json`。主机测试库启用 UBSan trap；原生程序保留 `x18`，所有 C 代码启用警告即错误。

Zig 默认路径为 `bootweb\.build\toolchain\zig-x86_64-windows-0.14.1\zig.exe`；lwIP 默认来自相邻 `uboot-an758x\lib\lwip\lwip\src`。也可显式传入 `--zig`、`--lwip-dir`。只选取 BSD 网络栈源码，没有链接该目录中的 Airoha 板级驱动。依赖指纹见 `tools/dependencies.lock.json`。

分开构建和测试：

```powershell
& 'C:\Python313\python.exe' 'C:\UGit\openwrt\SK-D840N\ci-build-repo\bootweb\tools\build.py' --test-core --test-net --test-service --ubsan
if ($LASTEXITCODE -ne 0) { throw '构建失败' }
& 'C:\Python313\python.exe' -m unittest discover -s 'C:\UGit\openwrt\SK-D840N\ci-build-repo\bootweb\tests' -v
```

`verify.py` 将跳过测试视为失败，退出码 0 只表示离线检查通过。报告中的所有硬件验收与可刷标志仍为 `false`。

### 构建 F7005 刷入镜像（Linux）

```bash
cd bootweb
python3 tools/build.py --vendor-ram --vendor-write \
    --f7005-base <设备 0x0..0x20000 的 sha256>
python3 tools/mk_f7005_img.py
```

`mk_f7005_img.py` 读取 `.build/bootweb-write.bin` 和 ELF 入口，打成 legacy uImage（load/entry `0x93000000`），输出 `out/bootweb-f7005-ubi.img`。时间戳默认固定为参考构建值，重复构建字节一致：153,976 B（`0x25978`）、整文件 CRC32 `0xF5247015`、sha256 `1b1f4005…bba12684`；需要不同时间戳时加 `--timestamp <epoch>`。设备侧 `base` 可用 `dd if=/dev/mtd0 bs=131072 count=1 2>/dev/null | sha256sum` 取得（或在 bootweb `/api/state` 的 `base` 字段查看）。

### 构建 G7716V6 安装器镜像（Linux）

```bash
cd bootweb
python3 tools/build.py --board g7716 --vendor-ram --vendor-write \
    --g7716-base ea4074838e79964e7e835bfefe48ada9599bb2d028f38faef33de3cf2e7708c7
python3 tools/mk_f7005_img.py --bin .build/bootweb-g7716-write.bin \
    --elf .build/bootweb-g7716-write.elf --name bootweb-g7716 --out out/bootweb-g7716.img
```

产物 166,976 B（`0x28C40`）、整文件 CRC32 `0xE770E92F`、sha256 `d62c9cc7…bbcdbc7e`（版本 `2026.12.24-6`）。它只接受 name 前缀 `bootweb-g7716` 的自更新镜像，固件更新标签在页面上隐藏；`/api/upload` 直接返回 409。U-Boot 侧引导行是 `mtd read spi-nand0 0x93000000 0x4c0000 0x40000; bootm 0x93000000; bootm 0x88000000; zxboot`，已在设备上实测：不按键时 bootweb 返回 U-Boot、`bootm 0x88000000` 快速失败后由 `zxboot` 回到原厂；开机按住 Reset 3 秒或加 `serve` 参数进入页面。

## 本机页面预览

```powershell
& 'C:\Python313\python.exe' 'C:\UGit\openwrt\SK-D840N\ci-build-repo\bootweb\tools\serve_demo.py' --port 8088
```

打开 `http://127.0.0.1:8088`。默认只能上传和校验，确认写入锁定。此服务器只监听本机，未提供设备访问后端，按 Ctrl+C 退出。`--simulate-writes --base-boot <完整已知基底备份>` 也只修改电脑里的稀疏 NAND 模型，不写备份文件或设备。

设备端目标仍是 `192.168.9.1:80`，电脑静态地址 `192.168.9.2/24`。设备 2.5G 口尚未完成 bootweb 实测，不能用本机预览代替这一验收。

## 内存启动（不写 Flash 的 ITB 验证）

页面「内存启动」页签可以把 OpenWrt `initramfs.itb` 直接放到 RAM 的 `0x88000000`（上限 96 MiB），不打磨、不擦写任何 NAND，然后 bootweb 返回 U-Boot，由 bootcmd 的 `bootm 0x88000000` 启动。启动失败会自然落到后面的 `zxboot`。

这要求在 bootcmd 里加一段 `bootm 0x88000000`，例如 G7716：

```text
mtd read spi-nand0 0x93000000 0x4c0000 0x40000; bootm 0x93000000; bootm 0x88000000; zxboot
```

没有上传 ITB 时，bootweb 正常退出前会清掉 `0x88000000` 的 FIT 头，`bootm` 立即失败，不会误启动热重启残留的旧镜像。ITB 必须带本机 DTB；内存里的 initramfs 若会挂载 `usercfg`/`wlan`，请在其 DTS 中保持只读。

## 更新包格式

编译期布局表当前有三项：`f7005`（F7005MV3：u-boot 3M、others 2M（尾部 256K 放 bootweb）、parameter tags 2M、kernel 16M、ubi 233M；5 个业务分区，whole flash 视图可选，DTB 由 FIT 携带、仅校验）、`sg350h`（只写 kernel1）和 `g7716`（仅安装器：`update_mode=SELF_ONLY`，不解析固件包）。bootweb 链接在 `0x93000000`，F7005/G7716 上传缓冲 120 MiB；UBI 逐 PEB 流式生成，整包上限约 120 MiB。

- 包目录为 `sysupgrade-zte_f7005mv3/`，成员为 `CONTROL`、`kernel`、`dtb`、`rootfs.ubi`（也接受官方 `sysupgrade.bin` 的 `root` 成员，无需重打包）。
- root 是裸 squashfs 时，设备端按 libubigen 格式现场生成 UBI（`rootfs` 静态卷 + 空 `rootfs_data` 动态卷，首启格式化）；root 已是 `UBI#` 时原样写入。
- 写入顺序固定为 `rootfs.ubi → kernel`；u-boot、env、others/bootweb、parameter tags 全部只读。
- U-Boot 更新包一律拒绝（`U-Boot updates are not supported`），secure boot 覆盖该区域。

新增机型时，在 `include/bootweb.h` 的 `enum bw_layout`、`src/layout.c` 的表项、`src/fdt.c` 的校验函数和 `adapter/` 常量中补一组定义即可；`g7716` 是“仅安装器”模式的参考实现（`BW_UPDATE_SELF_ONLY` + 空固件写入窗口），完整刷机机型仍以 `f7005` 为模板。

`tools/package.py` 与 `profiles/` 保留为旧 D840N 离线分析工具，不再参与设备刷写路径。

## bootweb 自身升级

bootweb 带 bug 时如果只能用 PC 脚本重装，设备就可能永久刷不进去。页面“bootweb 维护”标签解决这个问题：直接上传新的 bootweb `.img`，由正在运行的 bootweb 原地重写自己的 NAND 槽。

- 槽位：F7005 与 G7716V6 为 `0x4C0000..0x500000`，SG350H 为 `0x47C0000..0x4800000`，大小都是 256 KiB（`0x40000`）。bootweb 从 RAM `0x93000000` 运行，因此擦写自身槽不会中断当前进程。
- 只接受 `tools/mk_f7005_img.py` 打出的同一机型镜像：校验 uImage 头（magic、头/数据 CRC、load/entry `0x93000000`、OS `0x11`、ARCH `0x16`、TYPE `0x01`、COMP `0x00`）和 name 前缀（`bootweb-f7005` / `bootweb-sg350h` / `bootweb-g7716`），跨板镜像直接拒绝。
- 自升级**不跳过坏块**：镜像必须连续，槽内出现坏块就在第一次擦除前中止；擦除失败或回读比对不一致也中止，并提示用 PC 脚本重装。固件包路径仍按原规则跳过坏块。
- 流程：`GET /api/bootweb` 先下载当前槽位（尾部擦除态 `0xFF` 会被裁掉，得到的文件与当初写入的 `.img` 逐字节相同，可直接留作回滚副本）→ `POST /api/self` 上传并校验（暂存到 RAM）→ `POST /api/self/apply` 擦写并回读校验 → 断电重启即生效。写入期间不能断电；写坏后 bootcmd 的 kernel 兜底仍能进系统，用 PC 脚本重装即可恢复。
- 固件包处于 READY/RECEIVING/VALIDATING 时拒绝自升级，避免两条写入路径同时操作 NAND。

## 源码与交付说明

- `src/`：校验、任务、HTTP、擦写及按键入口逻辑。
- `include/`：平台与 NAND/原始以太网接口。
- `adapter/`：开发入口、链接脚本、lwIP 桥和锁定的厂商适配占位。
- `profiles/`：旧 D840N 社区的静态分析记录（仅历史参考，不参与 F7005 刷写）。
- `tools/`：构建、校验、候选包生成、IDA 分析和后备体积检查。
- `tests/`：合成更新包、内存 NAND、原生 HTTP 与真实 lwIP 的内存测试。
- `docs/ADAPTATION.md`：版本与 ABI 证据，仍需完成的硬件接入。
- `docs/SAFETY-AND-FORMATS.md`：固定布局、格式和写入保护。
- `docs/HARDWARE-TESTS-AND-ROLLBACK.md`：实机门槛、备份及串口回退约束。
- `reports/2026-11-02-offline.md`：本次真实完成的检查与未完成项。

bootweb 自有代码按 GPL-2.0-only 提供；lwIP 继续遵循其 BSD-3-Clause 许可，见 `LICENSES/lwip.txt`。厂商 dump、IDA 数据库、构建产物、设备配置及原厂参数不纳入源码交付。未修改工作区里原有 DTS、升级脚本、驱动和 CI 的用户改动。
