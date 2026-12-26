# 幕间公开下载诊断

2026-12-26 01:10:07 至 01:10:15 UTC，在 Windows、Python 3.11.9、代码基线 `21cc249` 下，从本机向 `https://loreport.luotianyi.fun/agent/` 发起 9 次匿名 GET。每个组合请求一次，不跟随重定向，沿用客户端正常代理和 TLS 设置，未携带站点凭据，未运行下载内容。计时从发起请求到读完成功响应或收到错误，单位为毫秒。

| 客户端 | setup.md | manifest.json | byoh-agent.pyz |
| --- | ---: | ---: | ---: |
| 默认 urllib，仅禁止重定向 | 403 / 563 | 403 / 547 | 403 / 609 |
| 原教程安装器的 opener | 200 / 984 | 200 / 1172 | 200 / 1203 |
| bridge.client.request_data，单次连接 | 200 / 860 | 200 / 1343 | 200 / 1125 |

- 403 响应均声明 `Cache-Control: private, max-age=0, no-store, no-cache, must-revalidate, post-check=0, pre-check=0`，长度 17 字节。未分析错误正文。
- 200 响应均声明 `Cache-Control: no-store`。指南与清单另有 `CF-Cache-Status: DYNAMIC`。指南读得 60,582 字节，清单 156 字节，包 289,835 字节。
- 两份安装包的 SHA-256 均为 `ad66b2f9df1a050f10dd9e5a5cdd6f40aee76ef7d29d096f15bff22f386a92b0`，与各自清单和包的 ETag 相符。两份清单都不含 `webPairing`。同站校验只能核对文件一致性。

## 能判断什么

本机复现了默认 urllib 收到 403。原安装器沿用已有的 `Loreport-Agent-Setup/1.0` 标识，桥接客户端仅对匿名清单请求使用该标识。客户端表现有差异，无法仅凭这组样本确定是哪一层或哪条规则产生了拒绝。

本次没有复现 ChatGPT 云端取清单和包时的连接超时，也不能用本机结果判断该宿主的可达性。指南能读取仅能说明该次指南请求成功。若问题再现，可在允许出站的原宿主记录请求时间、文件名、耗时、状态码或异常类别，供站点维护者核对。不要记录代理地址、凭据或完整异常。遇到访问拒绝请停止，保留网络策略和 TLS 校验。
