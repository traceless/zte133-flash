# mtdrw — MTD 读写擦小工具

板上只有 busybox，且没有 `fw_printenv` / `nanddump` / `nandwrite` 时，用来对
MTD 字符设备做 info / read / write / erase。

源码是原始二进制（源码未留档）按反汇编恢复的等价实现，接口与输出完全一致。
实测 `info` 输出、同一范围 `read` 的 md5 与原工具逐字/逐字节相同。

## 目录内容

- `mtdrw.c`      源码
- `build.sh`     交叉编译脚本
- `README.md`    本文件

## 编译环境

需要**树内 OpenWrt 的 aarch64 musl 交叉工具链**（gcc 14.3.0）：

```
src/openwrt/staging_dir/toolchain-aarch64_cortex-a53_gcc-14.3.0_musl/bin
  前缀: aarch64-openwrt-linux-musl-gcc
```

如果这个工具链还不存在，先在 `src/openwrt` 里生成（任选其一）：

```
make toolchain/install        # 只构建工具链
# 或者完成一次整包构建，工具链会顺带生成
```

编译：

```
./build.sh                 # 输出到 ./mtdrw
./build.sh /tmp/mtdrw      # 指定输出路径
```

脚本会自动设置 `STAGING_DIR`（不设会有无害告警）。也可覆盖：

```
TOOLCHAIN=/path/to/toolchain/bin ./build.sh
CROSS=aarch64-openwrt-linux-musl-gcc ./build.sh
```

等价的单条命令：

```
STAGING_DIR=src/openwrt/staging_dir \
src/openwrt/staging_dir/toolchain-aarch64_cortex-a53_gcc-14.3.0_musl/bin/aarch64-openwrt-linux-musl-gcc \
    -static -O2 -o mtdrw mtdrw.c
```

为什么要 **musl 静态**：板子 rootfs 是 musl，静态链接避免运行时依赖；用树内
工具链最贴合板端 ABI。产物为 `ELF 64-bit, ARM aarch64, statically linked`。

## 用法

```
mtdrw <erase|write|read|info> <dev> [off] [len] [file]
```

- `<dev>`：MTD **字符设备路径**，例如 `/dev/mtd5`（编号查 `cat /proc/mtd`）。
  ⚠️ 传 `/dev/mtdN`，不能传标签名（如 `u-boot-env`），本工具直接 `open()` 该路径。
- `<off>` / `<len>`：偏移和长度，支持 `0x` 十六进制或十进制（`strtoul` base=0）。

子命令：

| 子命令 | 参数 | 说明 |
|---|---|---|
| `info`  | `<dev>` | `MEMGETINFO`，打印 type/flags/size/erasesize/writesize/oobsize |
| `read`  | `<dev> <off> <len> <file>` | 把 MTD 范围拷到文件 |
| `write` | `<dev> <off> <len> <file>` | 把文件写入 MTD 范围（**不擦除**） |
| `erase` | `<dev> <off> <len>` | `MEMERASE`；`off`/`len` 必须是 `erasesize` 整数倍 |

退出码：无参数 → 1；数字非法 → 2；`open` 设备失败 → 3；其它错误 → 1。

输出示例（实机 `/dev/mtd5` = bootweb）：

```
# mtdrw info /dev/mtd5
type=4 flags=0x400 size=0x100000 erasesize=0x20000 writesize=0x800 oobsize=0x80

# mtdrw read /dev/mtd5 0 0x10000 /tmp/o.bin
read 0x10000 bytes at 0x0 -> /tmp/o.bin
```

其中 `type=4` 是 `MTD_NANDFLASH`，`flags=0x400` 是 `MTD_WRITEABLE`。

## 典型流程

查分区：

```
cat /proc/mtd
```

刷某个分区（示例：bootweb = `/dev/mtd5`，128 KiB 擦除块）：

```
mtdrw erase /dev/mtd5 0 0x100000
mtdrw write /dev/mtd5 0 0x100000 bootweb.img
mtdrw read  /dev/mtd5 0 0x100000 verify.img
md5sum bootweb.img verify.img
```

传到板子：

```
scp mtdrw root@<board-ip>:/tmp/
ssh root@<board-ip> chmod +x /tmp/mtdrw
```

## 注意事项

- **write 不擦除**：NAND 先 `erase` 再 `write`。
- **erase 对齐**：`off`、`len` 必须是 `erasesize` 的整数倍，且 `off+len ≤ 分区 size`，否则直接报错。
- **只读分区**：如本 target 的 `u-boot-env`、`u-boot` 在内核侧没有 `MTD_WRITEABLE`，`write`/`erase` 会 `EPERM`；改 U-Boot env 请用 U-Boot 的 `setenv`/`saveenv`。
- 使用 **64 KiB 栈缓冲区**（`char buf[65536]`）。
- `/tmp` 是内存盘，重启即失；需要持久化请放 overlay。

## 验证记录

- 与原二进制在板上对比：`info` 输出逐字一致；`read` 同一范围 md5 一致。
- `write`/`erase` 未做破坏性回归；其代码路径与反汇编逐条对齐
  （`MEMGETINFO=0x80204d01`、`MEMERASE=0x40084d02`、64 KiB 分块、write 不擦除）。
