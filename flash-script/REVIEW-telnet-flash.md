# F7005MV3 免拆刷机评审（telnet + mtdrw + U-Boot env）

结论：**免拆可行，但属于“有条件通过”**。
正常路径全程只用到 telnet、mtdrw、U-Boot env；失败路径仍然需要 TTL，不存在零风险免拆。

---

## 一、实机确认的事实

| 项目 | 实测值 |
| --- | --- |
| 设备 | 192.168.1.1，telnet root/Zte521，无 SSH（22 未开） |
| 整片 | mtd0 = 256 MiB，erasesize 128 KiB，writesize 2 KiB |
| 原厂布局 | mtd1 u-boot 3M、mtd2 others 2M、mtd3 parameter tags 2M、mtd4 wlan 2M、mtd5 usercfg 8M、mtd6 middle 6M、mtd7 kernel1 40M、mtd8 kernel2 40M、mtd9/10 osgi 50M、mtd11 plugin_data 53M、mtd12 rootfs1 34.75M、mtd13 rootfs2 40M |
| 可写性 | mtd0 / mtd1 `flags=0x400`（MTD_WRITEABLE），`mtdrw` 可擦写 |
| initramfs | 40,924,236 B = **39.03 MiB**，sha256 `2ecbf556…d518175` |
| sysupgrade | 35,850,541 B，sha256 `6c9efb04…82cb8882` |
| 内存盘 | `/tmp` 15 MiB，`/upgtempfile` 100 MiB |
| 大文件传输 | 实测单次 `wget` 39 MiB 约 8 秒、sha256 正常，改为单次上传；如现场再中断，再改 5 MiB 分块 |
| U-Boot | 无 `||`；有 `;`、`mtd read`、`zxboot`；`fdt_high=84000000` |
| 环境块 | mtd1@0x280000，128 KiB；`[0:4]` CRC32 **小端**，覆盖后 0x1FFFC 字节；`key=value\0`，双 NUL 结束，其余补 0x00 |
| env 擦写 | 已实测：读原块 → erase → 写回 → 回读，md5 均为 `f44da399…bb55e6`；CRC 头 `07 5f a5 1e`、`bootcmd=zxboot` 不变 |
| 当前 env | `bootcmd=zxboot`、`bootdelay=1`、`mtdids=nand0=spi-nand0` |
| 无工具 | 没有 `fw_setenv`、`base64`、`od`、`nc`、`curl`；有 `hexdump`、`dd`、`tr`、`sed` |

---

## 二、方案

### 1. initramfs 放 kernel2，不放 0x700000

`0x700000` 是 16 MiB 的最终 kernel 槽，装不下 39.03 MiB。
initramfs 写入 **kernel2 槽 `0x3F00000`，长度 `0x2800000`（40 MiB）**，kernel1/rootfs1 保持原厂，作为回退。

### 2. 只改 bootcmd，不改 mtdparts

用裸偏移 `spi-nand0`，单条 bootcmd 顺序尝试：

```text
mtd read spi-nand0 0x88000000 0x700000 0x1000000; bootm 0x88000000#config-1; mtd read spi-nand0 0x88000000 0x3f00000 0x2800000; bootm 0x88000000#config-1; zxboot
```

语义：

1. 先试 `0x700000` 的 16 MiB；现在那里是 wlan/usercfg/middle，`bootm` 失败返回；
2. 回退读 `0x3F00000` 的 40 MiB，引导 initramfs；成功即接管，后面不执行；
3. 都失败则 `zxboot` 回原厂（仅 kernel1/rootfs1 未擦时有效）。

`bootm` 成功不会返回，所以 `;` 就是“失败才继续”，不需要 `||`。
sysupgrade 把正式 kernel 写到 `0x700000` 后自动重启，同一条 bootcmd 第一段即可启动新系统，**不需要第二次改 env**。

### 3. 为什么可行

- 0x88000000 + 40 MiB = 0x8A800000，低于 U-Boot 重定位 0x9EE5CB30，内存安全；
- kernel2 槽 40 MiB，镜像 39.03 MiB，余量约 0.97 MiB；当前 `bad_blocks=0`；
- 写 kernel2 只覆盖 rootfs2，不动 kernel1/rootfs1；
- 第 5 步只写 env 的 bootcmd，mtdparts/mtdids 保持原样，减少变量。

---

## 三、执行流程（菜单 1–6）

| 步 | 动作 | 检查/依赖 |
| --- | --- | --- |
| 1 | 自检/巡检：本地镜像 sha256、telnet、`/proc/mtd`、空间 | 无 |
| 2 | 备份 env 到 `back/env.orig.*.bin`；选择 `1`（已有全片备份）或 `2`（无备份，接受风险，稍后在 initramfs 里拉） | 无硬依赖，可随时重跑；若 env 已改会提示 |
| 3 | 单次 `wget` 上传 initramfs 到 `/upgtempfile/initramfs.bin`（实测 39 MiB 约 9 秒；每 0.5 秒轮询文件大小显示进度） | 无硬依赖；未确认备份只提示 |
| 4 | 擦 `0x3F00000` 起 40 MiB，按 2 MiB 分块写入并显示进度，最后回读 md5 | 自动检查远端文件 sha256；不符则提示先做第 3 步 |
| 5 | 写 bootcmd，回读校验 | 未记录第 4 步时警告但不阻止；写前自动备份当前 env |
| 6 | `reboot`，等待 80/22/7681 开放 | 读取当前 env，bootcmd 不含 `0x3f00000` 时警告 |

第 6 步重启后菜单结束。用浏览器打开 `http://192.168.1.1`（或 `:7681`），在 initramfs 网页里上传 sysupgrade 固件并刷机，之后不再需要脚本。

---

## 四、风险

1. **`bootm` 必须对坏镜像返回失败**。若直接复位，`;` 回退不会执行，第一次重启就能验证。
2. **`ubiformat /dev/mtd4` 是单向点**：它会擦掉 kernel1/2、rootfs1/2、osgi，之后 `zxboot` 失效，失败只能 TTL + 全片备份。
3. **env 单副本**：CRC 写错就不启动；工具写前备份、写后回读 md5 + bootcmd 双重校验。
4. **全片备份未自动化**：256 MiB 回传没有可靠通道（无 SSH/base64/PUT），菜单只备份 env 并记录指纹；刷前必须另行完成全片备份。
5. **`mtd read spi-nand0` 语法**：env 中 `mtdids=nand0=spi-nand0`，但未实际上机执行过 bootcmd。
6. **initramfs 登录方式**：空密码 SSH 未验证；不行就走 ttyd 7681。
7. **sysupgrade 自定义布局**：需在 initramfs 内确认 `/proc/mtd` 后才执行；`platform.sh` 的 `CI_KERNPART=kernel`、UBI 卷名未离线验证。
8. **传输**：单次 `wget` 实测 39 MiB/8 秒，成功后校验 sha256；若现场再出现中断，再改 5 MiB 分块。

---

## 五、回滚

| 时点 | 回滚方式 |
| --- | --- |
| 第 5 步之前 | env 未动，直接不重启即可 |
| 第 5 步之后、第 8 步之前 | `f7005_env.py restore back/env.orig.*.bin --write --i-have-ttl`，或 `set-bootcmd --value zxboot`；kernel1/rootfs1 未动，`zxboot` 可回原厂 |
| `ubiformat` 之后 | 只能 TTL + 刷回全片备份 |

---

## 六、工具

### 交互菜单

```bash
cd flash-script
python3 f7005_menu.py
```

按 1–6 顺序执行；未完成前置步骤会被拦住；写 NAND/env 前必须输入 `YES`。第 6 步重启后，在浏览器里上传 sysupgrade 完成刷机。

### env 小工具

```bash
python3 f7005_env.py show
python3 f7005_env.py backup
python3 f7005_env.py set-bootcmd                              # 只预览
python3 f7005_env.py set-bootcmd --write --i-have-ttl
python3 f7005_env.py restore back/env.orig.20260101-120000.bin --write --i-have-ttl
```

env 块格式（已实机验证）：

```text
[0:4]   CRC32，小端，覆盖 [4:0x20000]
[4:]    key=value\0 ... \0\0，剩余补 0x00
```

### 低层 mtdrw 命令

```bash
python3 f7005_mtdrw.py probe
python3 f7005_mtdrw.py upload ./initramfs.itb /upgtempfile/initramfs.bin
python3 f7005_mtdrw.py write-initramfs ./initramfs.itb --i-have-ttl
python3 f7005_mtdrw.py read 0x3F00000 0x2800000
```

---

## 七、上机前必须确认

- [ ] 全片 256 MiB 备份已完成且可读；
- [ ] 第 1 步 mtd0/mtd8 尺寸校验通过，bad blocks 为 0；
- [ ] 第一次重启时 `bootm` 对坏镜像返回失败（回退生效）；
- [ ] initramfs 能通过 SSH 空密码或 7681 登录；
- [ ] initramfs 内 `/proc/mtd` 为 `kernel=01000000`、`ubi=0e900000`；
- [ ] `sysupgrade -n` 在本布局上真机走通（最好先在测试机演练）。
