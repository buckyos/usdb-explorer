# M6.1 私有管理 API v1

[运行方法与边界](server-architecture.md) · [产品设计](explorer-server.md)

仅 `127.0.0.1` 的固定端口。`GET /api/server/v1/snapshot` 携带 `Authorization: Bearer <本次启动口令>`。同源加载的静态页面可以匿名打开，读取实际数据必须认证。不支持 URL 口令、Cookie、跨域访问、参数指定数据源或写接口。口令仅留在当前页面内存。演示进程无文件入口，允许额外路径 `/api/server/v1/snapshot/{healthy,degraded,stale,empty}`。

成功返回 JSON 对象。`mode` 为 `live` 或 `demo`，`health` 为 `healthy`、`degraded`、`failed`、`unprepared`、`stale` 之一，`issues` 为稳定诊断代码数组，`snapshot` 为下面的 v1 对象。诊断下载使用同一份响应，不附加鉴权头、日志或环境信息。健康判断在每次请求时重算，不信任文件提供的总评。

| 快照字段 | 类型和来源 |
|---|---|
| `schema_version`、`captured_at`、`tool` | `usdb-explorer-server:v1`、采集完成时的 Unix 秒、已验证工具版本 |
| `deployment`、`site` | `prepared / unprepared / invalid / changed`。已准备时带网络、链 ID、站点版本、访客 origin、接入模式、暴露范围、能力开关及内存预算。无效或切换中丢弃本批业务观察 |
| `upstream`、`paths` | 上游状态、耗时、检查点、历史和追踪样本。各访问路径保留标签、总状态、RPC / API / canonical、耗时毫秒和首个白名单错误类别，跳过与失败分开 |
| `services`、`disk_free_bytes` | 期望服务的容器状态、健康信号，以及部署目录所在分区可用字节，不推断数据卷容量 |
| `overview` | 同一公开概览中的链高、Blockscout 高度、同高哈希比较、双链关联覆盖高度和 Indexer 信号。核对网络、创世与链 ID 后才能展示。检查点另列 |
| `esplora` | 已配置的地址索引来源，保留网络和链头检查结果及通过检查的 BTC 高度。未与 Core 交叉核验 |
| `faucet` | 可选的链上余额、策略和最多五笔领取的时间、状态与金额。金额为十进制字符串 |

文件使用 [server_snapshot.py](../../explorer/server_snapshot.py) 的完整字段白名单。未知或缺失字段、超长数组、非法枚举、过大文件、符号链接及非私有文件拒绝加载。权限 `0600`，上限 128 KiB。缺测显示空值，关停的可选功能不触发告警。合并逻辑优先处理过期、部署不可用、上游或访客路径失败，再呈现局部异常和缺测。索引与链头高度差超过 1 时提示核对，同高异哈希单独标为关键异常。单个区块的高度差只展示，未找到交易样本不判追踪失败。每份快照只代表该主机该时刻的观察，采集结束超过 120 秒后标为历史数据。

| HTTP 状态 | 含义 |
|---|---|
| 200 | 已授权，有结构有效的快照，包括未准备、异常及过期观察 |
| 401 / 403 | 缺少或错误口令 / Host 或来源不允许 |
| 404 / 405 | 未定义路径或方法 |
| 503 | 快照缺失或不能安全读取，返回固定错误码，不回显本机路径或异常正文 |

M6.1d 才扩展节点发现与能力验证。新版本单独协商，公开 `/api/usdb/v1` 和现有 CLI JSON 契约保持不变。
