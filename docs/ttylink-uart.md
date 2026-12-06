# ttylink-console 串口终端 HTTP 接口文档

给自动化脚本 / AI 通过 HTTP 操作串口控制台使用。固件版本 **0.3.33-p3**。

设备是一个 ESP32 串口桥：一边接 OpenWrt 设备的 UART，一边提供 HTTP + WebSocket。
所有接口都在 `http://<ESP32的IP>/`，**除 `/api/auth/*` 外全部需要鉴权**：Cookie（网页）或 `Authorization: Bearer <JWT>`（脚本）二选一。

---

## 1. 鉴权（第一步必做）

除 `/api/auth/state`、`/api/auth/setup`、`/api/auth/login` 外，**所有接口都要 Cookie**，
缺失或失效返回 `401 {"error":"unauthorized"}`。

### 登录

```bash
curl -s -X POST http://<ip>/api/auth/login \
     -H 'Content-Type: application/json' \
     -d '{"pass":"你的口令"}'
```

成功返回 **JWT**（HS256）并同时下发 Cookie：

```json
{"ok":true,"token":"eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...","expiresIn":259200}
```

两种用法任选：

```bash
# A. Cookie —— 网页/浏览器就是这么用的
curl -s -c /tmp/c -X POST http://<ip>/api/auth/login \
     -H 'Content-Type: application/json' -d '{"pass":"你的口令"}'
curl -s -b /tmp/c http://<ip>/api/status

# B. Bearer —— 脚本推荐：不用管 cookie jar，token 也能跨设备复用
TOKEN=$(curl -s -X POST http://<ip>/api/auth/login \
        -H 'Content-Type: application/json' -d '{"pass":"你的口令"}' \
        | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
curl -s -H "Authorization: Bearer $TOKEN" http://<ip>/api/status
```

| 项 | 值 |
|---|---|
| 算法 | HS256，密钥写死在固件里、**不轮换** |
| 有效期 | **72 小时**（259200 秒），过期需重新登录 |
| 载荷 | 只含 `exp`（过期时间戳），不携带用户名等信息 |
| Cookie 名 | `bcsid`（`HttpOnly; SameSite=Strict; Path=/; Max-Age=259200`） |
| ESP32 重启 | **token 仍有效**（JWT 无状态，会话不再存 RAM） |
| 登出 | `/api/auth/logout` 只让客户端删 Cookie，**服务端无法吊销**，token 到过期前依然有效 |

> **过期依赖 ESP32 的系统时钟**（WiFi 连上后自动 NTP 同步，通常几秒内）。
> **AP 配网模式下没有网络时间，此时不校验过期、只校验签名**——登录照常能用，
> 但 token 事实上不会过期。连上 WiFi 后时钟同步，过期判断随即生效。

### 登录状态

```bash
curl -s -b /tmp/c http://<ip>/api/auth/state
# {"needSetup":false,"loggedIn":true}
```

`needSetup:true` 表示还没设过口令，需先 `POST /api/auth/setup` 带 `{"pass":"..."}` 设置（该接口同时会返回会话 Cookie）。

### 失败锁定

口令错误会累计失败次数，达到阈值后返回 `423 {"error":"locked","sec":剩余秒数}`，
锁定期间即使口令正确也拒绝。脚本遇到 423 应等待 `sec` 秒后重试。

---

## 2. 核心用法：发命令 + 读回显

串口是**异步**的：写命令是立刻的，但设备回显是慢慢产生的，HTTP 接口**没有同步等待机制**。
所以标准动作是「写 → 等 → 拉」。

```bash
# 1) 发命令（body 就是原始字节，不是 JSON；Content-Type 用 octet-stream，原因见 3.1）
curl -s -b /tmp/c -X POST -H 'Content-Type: application/octet-stream' -d 'ls -la' http://<ip>/api/uart

# 2) 等待设备执行（按命令耗时调整）
sleep 2

# 3) 读回显
curl -s -b /tmp/c 'http://<ip>/api/log?lines=200'
```

### 怎么判断命令执行完了（重要）

推荐用**标记法**——在命令后追加一个唯一回显，然后轮询直到它出现：

```bash
MARK="__DONE_$(date +%s%N)__"
curl -s -b /tmp/c -X POST -H 'Content-Type: application/octet-stream' -d "ls -la; echo $MARK" http://<ip>/api/uart

for i in $(seq 1 30); do
  sleep 0.5
  if curl -s -b /tmp/c "http://<ip>/api/log?lines=200" | grep -q "$MARK"; then
    echo "命令执行完毕"
    break
  fi
done
```

这是唯一可靠的方法。单靠 `sleep` 猜时长在慢命令（`opkg install`、重启）上必然出错。

---

## 3. 接口详解

### 3.1 `POST /api/uart` — 往串口写数据

**最常用接口。**

| 项 | 值 |
|---|---|
| 方法 | POST |
| Body | **原始字节**（不是 JSON） |
| Content-Type | **推荐 `application/octet-stream`**。`text/plain` 仅当 body 不含 `=` 时可用（原因见下方错误码）。`x-www-form-urlencoded` 会被明确拒绝 |
| 大小上限 | 4096 字节，超限 `413 {"error":"too-large"}` |

**Query 参数：**

| 参数 | 取值 | 默认 | 说明 |
|---|---|---|---|
| `eol` | `cr` / `lf` / `crlf` / `none` | `cr` | 追加在 body 末尾的行结束符 |

默认补一个 **CR**（`\r`）——串口控制台的惯例。发裸控制字符时用 `eol=none`。

**返回：** `200 {"ok":true,"bytes":N}`（N = 实际写入串口的字节数）

**错误码：**

| 码 | 含义 |
|---|---|
| `400 {"error":"bad-content-type",...}` | body 被库当成了表单解析，两种成因：① Content-Type 用了 `x-www-form-urlencoded`（curl `-d` 的默认值）；② **Content-Type 是 `text/plain` 但 body 含 `=`**——ESPAsyncWebServer 会嗅探 text/plain 的 body，第一个特殊字符（`{` `[` `&` `=` 之外都算普通字符，空格、引号拦不住）若恰好是 `=`，就单方面按表单解析并 URL 解码（`+` 变空格、`%XX` 被解码），**关不掉**。所以 `setenv bootargs 'console=ttyAMA0,...'`、`export PATH=/bin` 这类命令用 text/plain 必中招。解法统一：**改用 `-H 'Content-Type: application/octet-stream'`**（不触发嗅探） |
| `400 {"error":"empty-body"}` | POST body 为空 |
| `401` / `409 powered-off` / `413 too-large` | 未登录 / 设备断电 / body 超 4096 字节 |

**示例：**

```bash
# 普通命令（默认补 CR，等价于在终端里敲回车）
curl -s -b /tmp/c -X POST -H 'Content-Type: application/octet-stream' -d 'uname -a' http://<ip>/api/uart

# 发 Ctrl+C（裸控制字符，不要行结束符；--data-binary 默认也是 form-urlencoded，必须显式指定）
curl -s -b /tmp/c -X POST -H 'Content-Type: application/octet-stream' \
     --data-binary $'\x03' 'http://<ip>/api/uart?eol=none'

# 发 Ctrl+D / Ctrl+L
curl -s -b /tmp/c -X POST -H 'Content-Type: application/octet-stream' \
     --data-binary $'\x04' 'http://<ip>/api/uart?eol=none'   # Ctrl+D
curl -s -b /tmp/c -X POST -H 'Content-Type: application/octet-stream' \
     --data-binary $'\x0c' 'http://<ip>/api/uart?eol=none'   # Ctrl+L
```

**副作用（三个必须知道）：**

1. **调用即接管控制台。** 内部会把控制权标记为 HTTP 占用，网页端会被踢掉并提示
   「控制台已被 HTTP 接口接管」。脚本要执行，写权限就得从网页端收回——否则两边字节交错。
   网页端可以点「接管控制台」抢回去，抢回后你的 `/api/uart` 仍能写（HTTP 写入不检查占用），
   但两边输出会混在一起。
2. **断电状态下写入会失败**：`409 {"error":"powered-off","msg":"设备处于断电状态，串口已挂起"}`。
   先调 `/api/power` 上电。
3. 不校验内容——写什么就原样转发给设备。

---

### 3.2 `GET /api/log` — 读串口回显（scrollback）

| 项 | 值 |
|---|---|
| 方法 | GET |
| 返回 | `text/plain; charset=utf-8`，**原始字节**（含 ANSI 转义序列） |

**Query 参数：**

| 参数 | 取值 | 默认 | 说明 |
|---|---|---|---|
| `lines` | 1 ~ 1000 | 100 | 取最近 N 行 |

**响应头（判断有没有被截断）：**

| 头 | 含义 |
|---|---|
| `X-Log-Lines` | 实际返回的行数 |
| `X-Log-Bytes` | 实际返回的字节数 |
| `X-Log-Truncated` | `1`=**按你要求的行数截断**（缓冲区里还有更老的行，想要就加大 `lines`）；`0`=**缓冲区里不足 N 行，已返回全部**（更老的内容已被 32KB 环形缓冲覆盖，加大 `lines` 也拿不回来） |
| `X-Log-Capacity` | 环形缓冲总容量（32768） |

**⚠ 关键限制：scrollback 是 32 KB 的「字节」环形缓冲，不是按行存的。**

- 缓冲区满了会**覆盖最旧的字节**——长输出会被自己冲掉
- 115200 波特下满速输出约 11 KB/s，**32 KB ≈ 3 秒就会绕一圈**
- 所以：发完命令要**尽快读**；`cat` 大文件、`dmesg` 全量输出这类命令，回显很可能看不全

```bash
# 带响应头一起看（判断是否截断）
curl -s -b /tmp/c -D - 'http://<ip>/api/log?lines=500' -o /tmp/log.txt
grep -i '^X-Log-' /tmp/log.txt
```

---

### 3.3 `GET /api/status` — 设备与串口状态

```bash
curl -s -b /tmp/c http://<ip>/api/status
```

| 字段 | 含义 |
|---|---|
| `t` | 固定 `"status"` |
| `fw` | 固件版本 |
| `mode` | `"sta"`（已连 WiFi）/ `"ap"`（配网模式） |
| `ssid` / `ip` / `rssi` | 当前 WiFi |
| `baud` | 当前串口波特率 |
| `power` | 继电器状态字符串 |
| `lastPowerOp` | 上次电源操作 |
| `clients` | WebSocket 客户端数 |
| `controller` | 控制台持有者 ID（`0` = 无人持有或 HTTP 占用） |
| `scrollback` / `scrollbackCap` | 回显缓冲已用 / 容量（字节） |
| `dropped` | 累计丢弃字节数（WS 背压时丢的） |
| `heap` | 剩余堆内存 |
| `uptime` | 运行秒数 |
| `recording` / `recSize` | 是否正在录制 / 已写入字节 |

脚本里用它判断「连上了吗」「波特率对吗」「断电了没」。

---

### 3.4 `POST /api/power` — 电源控制（重启 / 断电 / 上电）

Body 是 **JSON**：

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `action` | string | `cycle` | `cycle` 重启 / `off` 断电 / `on` 上电 |
| `holdMs` | number | 2000 | 仅 `cycle` 有效：拉低继电器保持的毫秒数 |

```bash
curl -s -b /tmp/c -X POST http://<ip>/api/power \
     -H 'Content-Type: application/json' -d '{"action":"cycle"}'

# 断电保持 5 秒再上电（硬重启，比 cycle 更彻底）
curl -s -b /tmp/c -X POST http://<ip>/api/power \
     -H 'Content-Type: application/json' -d '{"action":"cycle","holdMs":5000"}'
```

返回 `200 {"ok":true}`。**注意：这是异步的**，返回成功不代表设备已经重启完，
要自己轮询 `/api/log` 等设备重新出登录提示。

> 继电器是 **NC（常闭）接法**：ESP32 不吸合时设备正常供电。
> 所以 ESP32 断电 / 死机 / 重启时，被救设备**仍然有电**。

---

### 3.5 `POST /api/config` — 改串口波特率

Body 是 **JSON**：

| 字段 | 类型 | 说明 |
|---|---|---|
| `baud` | number | 波特率 |

```bash
curl -s -b /tmp/c -X POST http://<ip>/api/config \
     -H 'Content-Type: application/json' -d '{"baud":115200}'
```

返回 `200 {"ok":true}`。

**⚠ 两边波特率必须一致**，不一致就是满屏乱码。改之前确认设备端（U-Boot `baudrate`
环境变量 / OpenWrt 的 `stty`）也是这个值。默认 115200，支持到 921600。

---

### 3.6 WebSocket `/ws` — 实时流（可选）

需要实时流（比如看 U-Boot 启动全过程）时用这个，否则用 HTTP 轮询就够。

地址：`ws://<ip>/ws`

**客户端 → 服务端：**

| 帧类型 | 内容 | 作用 |
|---|---|---|
| 二进制帧 | 原始字节 | **直接写入串口**（需先 `take`） |
| 文本帧 | `{"t":"take"}` | 接管控制台（写入前必须） |
| 文本帧 | `{"t":"release"}` | 释放控制台 |
| 文本帧 | `{"t":"baud","v":115200}` | 改波特率 |
| 文本帧 | `{"t":"ping"}` | 心跳，回 `{"t":"pong"}` |

**服务端 → 客户端：**

| 帧类型 | 内容 |
|---|---|
| 二进制帧 | 串口原始字节（实时回显） |
| 文本帧 | JSON 状态推送（同 `/api/status`，`t":"status"`） |
| 文本帧 | `{"t":"info","msg":"..."}` 提示信息 |

**写入前必须先 `take`**，否则服务端回 `{"t":"info","msg":"控制台被 #N 占用"}` 并丢弃。
（HTTP 的 `/api/uart` 不需要——它会自动接管。）

---

### 3.7 其余接口（调试用不到，列出来备查）

| 路径 | 方法 | 用途 |
|---|---|---|
| `/api/rec/start` `stop` `list` `download` `delete` | POST/GET | 串口输出录制到 LittleFS |
| `/api/xmodem/send` `receive` `status` `cancel` `download` `files` | POST/GET | XMODEM 文件传输 |
| `/api/ota` | POST | 固件升级 |
| `/api/wifi` `/api/scan` `/api/scan/result` | POST/GET | WiFi 配置 |
| `/api/reboot` `/api/reset` | POST | 重启 ESP32 / 恢复出厂 |

---

## 4. 完整示例脚本

```bash
#!/usr/bin/env bash
# 用法: ./uart.sh 'ls -la'
set -u
IP="192.168.1.x"          # ← 改成 ESP32 的 IP
COOKIE=/tmp/bc_cookie

# 登录（口令换成你自己的）
curl -s -c $COOKIE -X POST http://$IP/api/auth/login \
     -H 'Content-Type: application/json' -d '{"pass":"你的口令"}' >/dev/null

CMD="$1"
MARK="__DONE_$(date +%s%N)__"

# 发命令（追加标记回显）
curl -s -b $COOKIE -X POST -H 'Content-Type: application/octet-stream' -d "$CMD; echo $MARK" http://$IP/api/uart >/dev/null

# 轮询等标记出现
OUT=""
for i in $(seq 1 60); do
  sleep 0.5
  OUT=$(curl -s -b $COOKIE "http://$IP/api/log?lines=300")
  if grep -q "$MARK" <<<"$OUT"; then break; fi
done

echo "$OUT"
```

---

## 5. 限制与坑（调试前先看这段）

| # | 坑 | 后果 / 应对 |
|---|---|---|
| 1 | **`/api/uart` 的 body 是原始字节，Content-Type 用 `application/octet-stream`** | 写 `{"cmd":"ls"}` 会把 JSON 文本原样发给设备，必然报错。省略 Content-Type 时 curl 默认发 form-urlencoded；且 **text/plain 遇到含 `=` 的命令（`export A=B`、`setenv bootargs xxx=yyy`）会被库嗅探成表单**——两者都会收到 `400 bad-content-type`。统一加 `-H 'Content-Type: application/octet-stream'` 最省心 |
| 2 | **串口是异步的，没有同步等待** | 发完立刻读会读到空或半截。用上面「标记法」判断完成 |
| 3 | **scrollback 只有 32 KB，且是字节环形缓冲** | 满速输出约 3 秒绕一圈，长输出会被自己覆盖。大输出命令拆开执行（`dmesg \| tail -50`） |
| 4 | **默认补 `\r`** | 发裸控制字符（Ctrl+C 等）必须加 `?eol=none` |
| 5 | 调 `/api/uart` 会**踢掉网页端** | 网页会提示被 HTTP 接管，属正常行为 |
| 6 | 断电状态写串口 → `409 powered-off` | 先 `/api/power {"action":"on"}` |
| 7 | 改波特率要**两边一致** | 不一致就是乱码 |
| 8 | 登录失败会锁定 | 遇 423 按 `sec` 等待再试 |
| 9 | 单次 body 上限 4096 字节 | 长命令拆成多次发 |

---

## 6. 接口速查表

| 接口 | 方法 | Body 格式 | 鉴权 |
|---|---|---|---|
| `/api/auth/state` | GET | — | ✗ |
| `/api/auth/setup` | POST | JSON `{"pass"}` | ✗（未设口令时） |
| `/api/auth/login` | POST | JSON `{"pass"}` | ✗ |
| **`/api/uart`** | POST | **原始字节**（Content-Type: `application/octet-stream`） | ✓ |
| **`/api/log`** | GET | —（`?lines=N`） | ✓ |
| `/api/status` | GET | — | ✓ |
| `/api/power` | POST | JSON `{"action","holdMs"}` | ✓ |
| `/api/config` | POST | JSON `{"baud"}` | ✓ |
| `/ws` | WS | 二进制=写串口，文本=JSON 控制 | ✓ |

Cookie 名统一为 **`bcsid`**。
