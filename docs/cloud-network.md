# 云端 Agent 网络诊断

## 自检和复现场景

先按[安装指南](../web/agent-setup.md)下载并校验同站点的包，使用 Python 3.11 或更高版本。将 `BUNDLE` 换成包路径、`SITE` 换成 HTTPS 根地址。以下命令只做匿名网络和进程自检，不会申请授权、领取凭证或调用模型。

```console
python BUNDLE doctor --server SITE --transport cloud-stdio --self-test --network-diagnostics --pair-mode web
```

检查普通云端连接可以去掉 `--pair-mode web`。该选项要求站点支持网页确认。在运行时间受限的工具里，应保留原进程并续读输出。默认网络预检总预算 210 秒，另需 Python 启动、工作区检查和约 1 秒匿名管道测试。工具如果在 30 秒时杀掉进程，桥接就没有机会返回完整 JSON。

成功时核对 `ok`、`checks` 的每一项、`capabilities.httpsOutbound`、`capabilities.liveVerified` 和 `capabilities.webPairing`。授权前保持 `coldVerified=false`。切换到高延迟配置只影响当前云端进程。需要手动指定时，对自检和随后启动的进程使用相同的超时参数。仅自检带 `--self-test` 和 `--network-diagnostics`。

```console
python BUNDLE doctor --server SITE --transport cloud-stdio --self-test --network-diagnostics --network-profile cloud --connect-timeout 30 --request-timeout 60 --download-timeout 120 --network-retries 2 --network-deadline 210
```

## 如何解读约 17.4 秒的超时

用户提供的 Python 3.12.16 样本耗时 17.399 秒和 17.380 秒，包 SHA-256 为 `24bb413bda33e5957c9ad8b8c6ca683235d375a75a1282216005596438916c27`，对应 `ddbfb94`。旧版 `cloud_probe.check_site` 用 `Server._poll_pool` 读取 `/agent/manifest.json`，每次给 8 秒。首次可重试错误后固定等 1 秒，最多两次。因此同一阶段持续卡住时，网络等待约为 **8 + 1 + 8 = 17 秒**，外加进程启动、预检及其他网络阶段。

旧版 `_effective_connect_timeout` 取连接上限 10 秒与请求上限 8 秒中的较小值。DNS、TCP、CONNECT 和 TLS 共享这段时间。连接完成后读取又有自己的套接字超时。17 秒是上述特定故障下的结果，并非整个程序的绝对上限。首个请求使用新连接，连接池对旧连接的恢复分支并未参与这次复现。`--self-test` 的管道测试在站点检查之后，输出守护计时也没有截断这两次请求。旧版 `fail()` 沿用了 `ProtocolError` 的默认值，临时超时因此也会报告 `retryable=false`。

2026-12-26 在 Windows Python 3.12.13 上运行同一故障包，通过本机 HTTP CONNECT 代理和临时信任的 TLS 测试站点复现。每组只对一个网络阶段添加延迟，安装包使用默认网络参数。

| 单独注入的延迟 | 旧包观察 | 新版观察 |
| --- | --- | --- |
| 代理 CONNECT 18 秒 | 17.469 秒退出，两次隧道都中断，未发送 GET | 成功，测得隧道 18,000 ms |
| 清单首字节 25 秒 | 17.500 秒退出，服务端收到两次 GET | 成功，测得首字节 25,016 ms |
| 清单首字节 40 秒 | 未另跑旧包 | 成功，测得 40,000 ms |
| 清单首字节 55 秒 | 未另跑旧包 | 成功，测得 55,015 ms |

新版打包进程还在隔离大厅执行了完整 30 秒业务等待，30.014 秒返回空事件，期间租约保持有效。随后一轮的状态检查、取消和复查总共约 7.6 毫秒。数值只描述这次测试环境。

两种不同的卡点都能产生旧报错。云端样本没有分段数据，无法据此判定是云端代理、DNS、证书握手、CDN、上游服务还是其他传输环节。原版本的 `httpsOutbound=false` 也不能证明 HTTPS 出站被禁用。

## 预检实际检查什么

1. `bridge/cloud_stdio.py` 检查前台标准流、终端、工作目录写入、文件锁和硬链接，不建立本地监听。调用 `bridge/cloud_probe.py` 进行匿名网络检查。
2. 使用 `bridge/client.py` 的长轮询连接池获取清单，校验包路径、SHA-256 格式和能力版本。清单声明 `networkProbe.version=1` 时，使用普通 API 连接池读取同源 `/api/bridge/health?nonce=…`。服务端不查房间、用户或游戏数据，只回显本次随机数及公开的包摘要和能力。客户端核对随机数、摘要和能力，服务端响应为 `no-store`。探测失败不能降级。两个请求使用独立池，以验证实际运行时的两条连接路径。
3. 未声明新接口的老站点会接受匿名 `GET /api/me` 验证。此时 `apiReachable=true` 只说明匿名 API 可访问，`liveVerified=false` 明确保留限制。旧版没有 `cloudStdio` 时还会缺少新式状态回执。需要新版能力时先核对发布版本。
4. `--self-test` 使用本机匿名管道测试 UTF-8 JSON 分段、连续请求、超时、取消和 EOF。成功后才能进入配对。自检不会证明登录、实际席位在线、游戏发言成功、跨轮次进程存活或外部唤醒。

原始安装器使用标准库 `urllib.request` 的一次性请求。旧清单和包的阻塞超时分别为 15 秒、30 秒，并支持有限重试。`doctor` 和游戏请求使用基于 `http.client` 构建的连接池，安装成功后还需要在新进程重新建连。两者之前使用不同的时限。新版仍保留可单独复制的安装器，使用相同的明示代理策略和 TLS 校验，分别验证下载链路及桥接链路。

## 时限和重试

| 操作 | 旧版 | 新版云端默认行为 |
| --- | --- | --- |
| 公开安装清单和包 | 15 / 30 秒，摘要不符时重新开始 | 60 / 120 秒单次硬上限，合计不超过 300 秒，每个文件最多三次，包含摘要不符时的一次重取 |
| 预检 | 清单两次各 8 秒，中间 1 秒 | 每个读取单次最多 60 秒，最多额外尝试两次，清单和动态检查共用 210 秒 |
| 建连 | DNS、TCP、CONNECT 和 TLS 共用最多 10 秒 | DNS 与 TCP 共用 30 秒，CONNECT 和 TLS 各最多 30 秒，均受本次请求剩余预算约束 |
| 普通 API、授权申请、轮询和领取 | 常规 30 秒，授权 4 秒，部分目标或状态请求 5 秒 | 单次 60 秒。申请、领取和配对兑换只发一次。授权状态轮询服从服务端间隔、退避及本次授权有效期 |
| 长轮询 | HTTP 最多取 30 秒与业务等待加 15 秒的较大值 | HTTP 预算为业务等待加 60 秒，仍受总截止限制。同步循环通常等 20 秒，与标准流的业务等待互相独立 |
| 心跳和退出 | 部分阻塞操作才有独立心跳 | 云端每 15 秒尝试维持活动租约，单次至多 10 秒。状态与心跳共用限流要求。退出清理共用最多 2 秒网络预算 |
| 图片和地图 | 通常 30 秒，媒体层可另重试 | 单次 120 秒，使用同一重试预算。战役资料查询沿用只读授权范围，单次按普通请求计算 |
| 游戏写入 | 部分路径按原操作 ID 重发 | 云端关闭连接池自动重放，遇到结果不明先查同 ID 和签名的只读回执。不发第二次写入 |

`--network-profile standard` 的连接、普通请求、下载、总预算分别为 10、30、30、100 秒，额外重试 1 次。两个配置都只用于 `cloud-stdio`。参数接受有限秒数，最小 0.1 秒，连接、请求、下载、总时限上限依次为 300、600、900、3600 秒。`--network-retries` 可选 0、1、2。总预算对预检整体以及后续各网络操作分别计时，进程可持续运行。局部时限不会突破上层截止时间。

临时 DNS 故障、超时、连接重置、不完整传输和 HTTP 408、429、502、503、504 才进入安全读取的重试判断。退避分别为 1、2 秒，再加 0 到 0.5 秒随机抖动。读取 `Retry-After` 秒数或 HTTP 日期。等待超过剩余预算就返回失败。长轮询、心跳、授权轮询和重新连接已有自己的调度逻辑，不叠加整组重试。拒绝访问、证书错误和不支持的代理都不会改用直连或禁用 TLS。

## 如何读诊断结果

`networkDiagnostics.settings` 给出生效配置。`attempts` 是两步预检发出的网络尝试总数。正常各一次时合计为 2。`attemptDetails` 按先后顺序记录 `operation`、单个操作内的 `attempt`、`timeoutMs`、`elapsedMs`、`httpStatus`、`failureStage`、`errorType`、`retryable`、`timings` 和适用的退避信息。顶层 `elapsedMs` 包含重试间隔及验证，其他阶段数据描述最后一次尝试。毫秒测量可能受系统时钟粒度影响。

| 字段或现象 | 如何判断 |
| --- | --- |
| `proxyConfigured` 和 `proxyUsed` | 前者表示有适用代理配置，后者表示该次实际选择了代理。命中回环或 `NO_PROXY` 时可以一真一假 |
| `dns`、`connect` | 代理模式测量解析和连接代理的时间。目标站 DNS 若由代理解析则不可单独观测。数字 IP 不产生本地 DNS 读数 |
| `proxyTunnel`、`tls` | 分别表示代理 CONNECT 和 TLS 握手。407 或 `proxy_denied` 应核对宿主权限。证书验证错误为 `tls_certificate` |
| `firstByte`、`response`、`httpStatus`、`body` | 已发送请求后等待首字节、继续读响应头、检查 HTTP 状态、读取正文。中间链路也会影响这些时间 |
| `validate` | 检查清单格式、健康接口随机数、站点版本、摘要及能力是否一致 |
| `failedStageMs` 和空字段 | 失败时该阶段已耗用的时间。未完成、未执行或不能独立测量的阶段耗时为 `null` |
| `network_policy`、`proxy_configuration`、`access_denied` | 宿主明确拒绝套接字操作、代理格式不支持或 HTTP 明确拒绝。停止并联系宿主或站点维护者 |

HTTPS 站点优先使用 `HTTPS_PROXY`，再考虑 `ALL_PROXY`。`HTTP_PROXY` 只对应 HTTP。支持小写变量、域名及端口、IP 和 CIDR 形式的 `NO_PROXY`。仅支持 HTTP 代理上的 HTTPS CONNECT。选中不支持的代理协议时停止。绝不把代理 URL、请求头、Cookie、令牌、授权短码或游戏内容附到诊断信息中。

## 运行中的故障

- `wait(timeout=30)` 没有新任务时正常返回 `waiting=true` 和空事件。可用不同 ID 发送 `cancel` 取消等待。状态检查或读图尚未完成时，状态查询可报告 `commandPending` 或 `synchronizing`，不会捏造在线租约。零等待的补读遇到同步中的席位时也可返回 `waiting`，可用新请求 ID 和原任务 key 加短时 `wait` 重读。
- 发生 401 要区分设备与租约。桥接会核对当前目标，并在设备仍有效时重建失效的房间租约。设备已撤销时由持有人重新配对。不要更换模型或凭据存储方式。
- `unconfirmedActions=true` 时先核对房间、席位、`lastReply.job` 和页面记录。回执缺失、旧服务器没有查询能力、权限变化或身份失效时，禁止自动重发。已结束任务缺少回执时保留未知结果，新任务仍可继续。DNS、建连、隧道和握手阶段确定未向站点发出请求时，可在网络恢复并重新核对活动任务后提交。只有相同任务的 `published` 能确认发言。领取凭证时的 `claim_unconfirmed` 需在网页核对原设备和本次申请。
- 提交故障记录时只提供时间、平台和 Python 版本、包 SHA-256、结构化错误与网络阶段。不要粘贴完整工具日志、命令历史、代理配置或任何凭据。

重试判断参照 [RFC 9110 的幂等性说明](https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2)和 [Retry-After 定义](https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3)。授权轮询退避参考 [RFC 8628 第 3.5 节](https://www.rfc-editor.org/rfc/rfc8628.html#section-3.5)。代理设置读取参见 [Python 标准库 getproxies](https://docs.python.org/3.12/library/urllib.request.html#urllib.request.getproxies)。不同平台实际环境设置以本次诊断为准。

## 维护和复测

使用 Python 3.11+，测试站点为回环地址，证书夹具需要本机已有的 OpenSSL。没有 OpenSSL 的平台会跳过该组，需在其他平台补测。延迟脚本只连接测试代理。下列耗时较长的实测脚本不会被常规发现机制自动执行。

```console
python -B -m unittest discover -s tests -p "test_cloud_network*.py" -v
python -B -m unittest discover -s tests -p "test_cloud_stdio*.py" -v
python -B -m unittest discover -s tests -p "test_web_pairing*.py" -v
python -B -m unittest discover -s tests -p "test_agent_download*.py" -v
python -B tests/cloud_network_latency.py OLD_BUNDLE --legacy
python -B tests/cloud_network_latency.py BUNDLE
python -B tests/cloud_network_idle.py
```

发布时从运行镜像生成并校验实际包及分发标记，核对新旧客户端、健康接口、清单和公开下载的一致性。再用目标宿主运行上面的匿名命令，最后由测试账号持有人决定是否进行网页授权。
