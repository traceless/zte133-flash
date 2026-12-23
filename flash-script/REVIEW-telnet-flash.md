# F7005MV3 刷机方案评审（bootweb 主路径 + telnet/SSH bootstrap）

结论：**日常刷机改走 bootweb；bootstrap 原厂用 telnet、OpenWrt 6 分区用 SSH；OpenWrt 5 分区用 kexec 临时诊断内核写入，不需要先升级到 6 分区。**
bootweb 不需要 telnet/SSH、mtdrw、TFTP；但 bootweb 不能安装自己，首次安装仍需要一条 Linux 通道或 U-Boot 控制台。

> **2026-12-03**：`zte133-openwrt` 的 F7005 DTS 已回退到 `2bd455ae2e`，恢复为 5 个实际分区（无 `whole flash`）。用该仓库当前源码新编的固件属于“OpenWrt 5 分区”，bootstrap 走 kexec；6 分区/`whole flash` 流程只适用于其他构建。

---

## 一、实机事实

| 项目 | 值 |
| --- | --- |
| 布局 | 5 分区：u-boot 3M@0x0（env @0x280000）、others 2M@0x300000、parameter tags 2M@0x500000、kernel 16M@0x700000、ubi 233M@0x1700000 |
| bootweb | others 尾部 `0x4C0000..0x500000`，uImage，加载地址 `0x93000000` |
| bootweb 入口 | 上电按住 Reset 3 秒；或 U-Boot `nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000 serve` |
| 服务地址 | `192.168.9.1:80`，电脑设为 `192.168.9.2/24`，无 DHCP |
| 写窗口 | kernel `0x700000`（16 MiB）+ ubi `0x1700000`（233 MiB）；其余分区不写 |
| 设备指纹 | flash `0x0..0x20000` 的 SHA256，编译进 bootweb；不匹配则服务不启动 |
| 当前镜像 | `bootweb-f7005-ubi.img` 153,976 B，sha256 `1b1f4005…bba12684`，CRC32 `0xF5247015`，版本 `2026.12.23-6`（支持网页自升级与备份下载） |
| 包 | 标准 `sysupgrade.bin`（root 裸 squashfs，设备端生成 UBI）或预构建 `bootweb.bin` |

---

## 二、方案

### A. 日常刷机：bootweb HTTP

1. 电脑设 `192.168.9.2/24`，设备上电按住 Reset 3-4 秒；
2. `GET /api/state` 取 `token`、`layout`、`can_confirm`；
3. `POST /api/upload`，头带 `X-Bootweb-Token`，body 为整包，单一 `Content-Length`，禁用 `Expect: 100-continue` / chunked；
4. 状态 `ready` 后 `POST /api/confirm`，body 严格为 `<id>\n<sha256>\n`；
5. 轮询 `/api/state` 到 `success`（F7005 写入顺序 `rootfs.ubi → kernel`）；
6. `POST /api/reboot`，切回 `192.168.1.x` 验收。

以上全部在浏览器完成：打开 `http://192.168.9.1`，选择 `out/` 里的刷机包上传、确认、等待写入并重启。
不提供主机侧刷机脚本；包格式由 bootweb 在设备端校验（tar、`CONTROL`、kernel、root）。

### B. 一次性 bootstrap：安装 bootweb

原厂走 telnet（未开启先用 `zteonu.py`），OpenWrt 6 分区走 SSH（22，root）；都没有时走 U-Boot 控制台：

1. 自检：`/proc/mtd`、`whole flash`、others 尾部是否全 `0xFF`、U-Boot 指纹；
2. 备份 env 与 u-boot 3 MiB 指纹；
3. 上传 bootweb 镜像，擦 `0x4C0000 0x40000`、写入、回读 md5；
4. 写 env：`bootcmd` = bootweb-first + kernel + `zxboot`（原厂和 OpenWrt 6 分区统一），并写 `bootweb` 变量；
5. 重启，按住 Reset 进 bootweb。

主机侧入口：`python3 f7005_menu.py`，启动选 `telnet` / `ssh`。
写 env 的独立命令：`python3 f7005_env.py set-bootcmd --bootstrap --write --i-have-ttl`；
OpenWrt 下加 `--transport ssh`。

OpenWrt 5 分区（无 `whole flash`）：第 3 步自动走 `bootweb_kexec.py`，用
`kexec-kit/Image-diag` 临时内核把 `mtd0/mtd1` 变可写，由 initramfs 同时写
bootweb 和 env，然后重启回原系统；不需要先升级到 6 分区。

### C. TTL 兜底

bootweb 损坏、kernel/ubi 写坏、env 写错时，仍按教程第三至六章：
TTL → U-Boot → 改 `bootcmd`/`mtdparts` → TFTP `initramfs.itb` → `ubiformat` + `sysupgrade`。
`tftp_server.py` 与 `initramfs.itb` 继续保留。

---

## 三、为什么这样改

- bootweb 已经把“写 kernel + 建 UBI”搬到 U-Boot 阶段，Linux 侧不再需要 40 MiB initramfs 和 kernel2 槽；
- 旧菜单的 `0x3F00000` 在 5 分区布局里落在目标 ubi 区内，继续使用会白写并破坏待刷 rootfs；
- bootweb 写窗口只覆盖 kernel/ubi，u-boot、env、others（含 bootweb）、parameter tags 都不动；
- 日常刷机不再依赖 telnet 密码、`mtdrw` 上传、`/upgtempfile` 空间。

---

## 四、风险

1. **不能通用分发 bootweb 镜像**：指纹逐机绑定，必须先读 `0x0..0x20000` 的 SHA256，再决定是否可写；不一致时 bootstrap 菜单会拦截。
2. **bootstrap 不是完全免拆**：OpenWrt 5 分区已支持 kexec 诊断内核写入；只有 kexec 也失败、或环境不是 OpenWrt/原厂时，才需要 U-Boot 控制台/TTL。
3. **env 单副本**：写坏只能 TTL；写前备份、写后回读 md5 + bootcmd/bootweb 双重校验。
4. **bootcmd 兜底**：bootstrap 统一保留 `; zxboot`，减少环境分支。
5. **bootweb 写 root 会整段擦 233 MiB UBI**：等价恢复出厂，配置不保留。
6. **静态网段**：`192.168.9.0/24` 需手工设电脑 IP；脚本只提示，不改主机网络。
7. **MTD 编号不固定**：脚本按 `/proc/mtd` 的 label 解析，不再依赖 `/dev/mtd0/1` 编号；无 `whole flash` 的 5 分区走 `bootweb_kexec.py`，其他无 whole flash 的环境才走 U-Boot 控制台。

---

## 五、回退

| 时点 | 回退方式 |
| --- | --- |
| 写 bootweb 后、写 bootcmd 前 | 重启仍走原 bootcmd |
| 写 bootcmd 后、bootweb 刷机前 | `f7005_env.py restore back/env.orig.*.bin --write --i-have-ttl`，或 `set-bootcmd --value zxboot` |
| bootweb 写完 root/kernel 后 | TTL/编程器 + 原厂全片备份 |

---

## 六、工具

日常刷机：浏览器打开 `http://192.168.9.1`，选择 `out/` 里的刷机包上传。

```bash
cd flash-script
python3 f7005_menu.py                 # 一次性 bootstrap
python3 f7005_env.py show             # env 解析
python3 f7005_env.py set-bootcmd --bootstrap   # 预览带 zxboot 的 bootcmd
python3 f7005_mtdrw.py probe          # 分区/偏移
```

---

## 七、上机前必须确认

- [ ] 目标机 `0x0..0x20000` 指纹与 bootweb 镜像期望值一致；
- [ ] others 尾部 `0x4C0000..0x500000` 全 `0xFF`、坏块为 0；
- [ ] `whole flash` 节点存在且可写；
- [ ] env 备份可读、CRC 正常；
- [ ] 第一次 Reset 进入 bootweb 后 `/api/state` 的 `layout=f7005`、`can_confirm=true`；
- [ ] 刷完冷启动进入 Linux，`/proc/mtd` 与 overlay 正常。
