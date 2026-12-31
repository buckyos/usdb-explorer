# M5.4–M5.6 · Bitcoin 浏览、读取契约与 Gateway 配置

[里程碑](m5.md) · [读取操作表](api.md) · [JSON Schema](bitcoin.schema.json) · [USDB 引用索引](anchor-index.md)

## 使用边界

USDB 测试网 v1 的 Bitcoin 数据来自 **Bitcoin 主网**。网站和 BuckyOS App 只访问选定的 Explorer，用户无需部署节点。M5.4 提供 BTC 主网状态、区块头列表、区块和已确认交易四个只读接口。M5.5 在网站和 App `0.9.6` 接入 BTC 搜索、时间线和详情页。M5.6 在网站和 App `0.9.7` 新增[费率、内存池与挖矿统计](#网络统计)。M5.7 分阶段接入 [Bitcoin 地址、矿工证和余额](bitcoin-addresses.md)。

| 数据 | 所需配置 | 不可用时 |
| --- | --- | --- |
| USDB 历史快照、BH 稳定高度 | 私有 Indexer | 保留基础 USDB 浏览 |
| BTC 区块被哪些 USDB 区块引用 | `anchors.enabled` 与私有 Indexer | 缺失或回填中按既有覆盖范围说明 |
| BTC 主网链头、区块与交易 | `bitcoin.enabled` 与独立的 Core 读取凭据 | 保留 USDB 查询与原有关联接口 |
| 仅凭交易 ID 查询 | 上一行且 `txindex` 已追平 | 从区块交易列表带上完整区块哈希查询 |

旧的 `bitcoin/blocks/{ref}` 仍只负责 USDB 反查。普通 BTC 区块详情使用单数 `bitcoin/block/{ref}`。两个入口均启用时，网关使用同一个 Core 核对 BTC 身份，客户端按完整 BTC 哈希关联。USDB 的快照 ID 和系统状态 ID 不能代替区块哈希。来源能力缺失、索引未就绪或历史被裁剪，均不能据此推断 USDB 引用次数为零。

## 浏览与分享

选择顶部「Bitcoin」。支持 v1 的来源显示 Bitcoin 主网链头、BH 稳定高度、矿工证索引和区块数据可查范围。最近区块按高度排列，右侧 USDB 引用按关联索引覆盖统计。未启用 v1 的来源保留原始锚点查询。当前来源的 Core 同步期间，仍可查独立的 USDB 关联记录。网络或同高哈希冲突时停止展示。

下表路径接在 `#/usdb-testnet-v1/` 后。网页和 App 使用相同路由。

| 路径 | 操作 |
| --- | --- |
| `bitcoin` | 按 BTC 高度打开区块，或输入无前缀的 64 位哈希。另可切换至「BTC 查引用」「USDB 查锚点」，包括按铭文 ID 查矿工证 |
| `bitcoin/stats` | 费率估算、本地手续费换算、当前节点内存池和挖矿统计。按需读取，无对象分享链接 |
| `bitcoin/search/{id}` | 选择按区块哈希、交易 ID 或 USDB 引用查询。已知区块哈希可直接查块内交易。选择前不会把 ID 发送到任何查询接口 |
| `bitcoin/block/{ref}` | 高度或哈希定位后固定到区块哈希。查看出块时间、确认数、重量、大小、总手续费和分页交易列表 |
| `bitcoin/tx/{txid}/{blockHash}` | 由区块进入时自动指定所在区块。省略最后一段时需要交易索引。展示整笔交易的输出总额和手续费，输入与输出按相同偏移翻页，较短一侧可先结束 |
| `btc/{ref}` | 从区块或交易核对所在区块的 USDB 引用。反查页和矿工证快照可按已核实的 BTC 哈希跳回区块 |

「复制公开链接」使用已核对的区块哈希。交易链接同时包含交易 ID。链接不带游标、来源、会话和查询参数，接收方从第一页打开。参见[公开链接](networks.md#公开链接)。分支变化时从频道首页重新查询。金额以整数 sat 核算，BTC 显示八位小数。前序输出不完整时不推算手续费，Coinbase 手续费显示不适用。

## 网络统计

在「Bitcoin」页点击「费率、内存池与挖矿」。只有 `overview.bitcoin_version` 和 `overview.bitcoin_stats_version` 均为整数 `1` 才显示入口。旧版来源保留区块与交易浏览。网站或 App 只在进入统计页时请求 `stats`，前台约 60 秒刷新。页首显示来源、采样时间和已确认链头，点击高度可回查该区块。样本与同来源概览的时间相差超过 120 秒时暂停展示统计。

- **费率**。按 2、6、12 个区块分别执行 [estimatesmartfee](https://bitcoincore.org/en/doc/31.0.0/rpc/util/estimatesmartfee/) 的 `economical` 估算，目标受限时同时显示实际使用的区块数。样本不足、调用失败或字段无效时显示未知。费率按 BTC/kvB 精确换算为整数 sat/kvB 返回，页面除以 1000 显示 sat/vB。手续费按 `ceil(sat_kvb × vsize / 1000)` 取整到 sat，默认 140 vB 仅作演示，可输入 1 至 1,000,000 的整数。输入仅用于本地计算。估算不保证在目标区块数内确认。
- **内存池**。只展示所选节点的 [getmempoolinfo](https://bitcoincore.org/en/doc/31.0.0/rpc/blockchain/getmempoolinfo/) 汇总，包括未确认交易数、虚拟大小、总手续费和节点接收费率下限。按 [BIP 141](https://bips.dev/141/) 的重量上限折算，待打包容量约为 `ceil(vbytes / 1,000,000)` 块。图形最多绘制六块，余量用数字标明。该估算没有模拟矿工模板、依赖、交易替换和新交易到达，不能推断某笔交易的排队位置。加载中、不可用与真实空池分别展示。
- **挖矿**。报告 `getblockchaininfo` 当前难度和 [getnetworkhashps](https://bitcoincore.org/en/doc/31.0.0/rpc/mining/getnetworkhashps/) 给出的全网算力估计。以所采链头为终点，窗口为 120 个区块，链较短时取实际高度。主网按 [2,016 块调整周期](https://developer.bitcoin.org/devguide/block_chain.html) 标注下次调整高度与相差块数。难度和算力是统计值，不参与共识验证。
- **交易状态**。来源能按 ID 查询并返回 `BITCOIN_UNCONFIRMED` 时进入待确认页，保留交易 ID 和刷新入口。下次读取确认入块后才固定区块哈希并允许分享。普通已确认交易有手续费时显示约算的实际费率，使用 `fee_sats / vsize`。找不到交易、无法查全局索引都不能推导待确认状态。

## 运维启用

默认关闭。现有 `anchors.bitcoin_url` 继续仅为锚点核对服务，升级不会主动扩大读取范围。先准备独立的只读 Core 账号和凭据文件。只为所需操作授权。

| Core 方法 | 用途 |
| --- | --- |
| `getblockchaininfo`、`getblockhash`、`getblockheader` | 同步、裁剪、网络、规范链及头部核对，原关联索引也使用这三项 |
| `getblock` | 详细区块，固定 verbosity 1，只取交易 ID 列表 |
| `getblockstats` | 仅请求区块哈希、高度、交易数与总手续费。没有统计数据时仍可看交易 ID |
| `getrawtransaction` | 固定 verbosity 2，读取一笔已确认交易与可用的前序输出 |
| `getindexinfo` | 只查询 `txindex`，用于报告索引能力及判断是否允许省略区块哈希 |
| `getmempoolinfo` | 网络统计可选，仅读取节点内存池汇总 |
| `estimatesmartfee` | 网络统计可选，固定三个目标和经济模式 |
| `getnetworkhashps` | 网络统计可选，固定查询窗口与已核对高度 |

已启用 `bitcoin.enabled` 的新版 Gateway 自动提供统计路由，无需新配置节。只向专用只读账号增加所需的三项权限。个别方法受限时，对应统计不可用，其他查询仍可用。无需开放 `getrawmempool`、区块模板、钱包或写接口。

同机模式在运维源 JSON 顶层增加以下字段。端口是示例，需确认 Core 已提供宿主机可达的私有入口。`auth_file` 必须是绝对路径的小型普通文件，内容为单行 `用户名:密码`，供 Gateway 的 UID/GID 65532 只读。请勿向 App 提供此文件。

```json
{
  "bitcoin": {
    "enabled": true,
    "bitcoin_url": "http://127.0.0.1:8332",
    "auth_file": "/srv/usdb-explorer/secrets/bitcoin.auth"
  }
}
```

- `local-node` 只接受 HTTP 回环 origin，沿用内部 Unix 套接字中继。`external` 要求容器可达的 HTTPS origin。禁止子路径、查询参数、片段与 URL 凭据。不会新增对外监听或开放 Bitcoin RPC。
- 如果 `anchors` 已提供 Core 地址和凭据，只需在顶层增加 `"bitcoin": {"enabled": true}`。地址与凭据必须在同一节内配置且只配置一次。仅启用 Bitcoin 时无需创建关联索引、配置私有 Indexer 或增加存储卷。同时启用时，这台 Core 也参与历史锚点核验，故障会暂停需要它核对的反查。
- 在维护窗口升级匹配的 CLI 和 Gateway，保存源配置。已有部署依次运行 `usdb-explorer down`、`usdb-explorer prepare --replace`、`usdb-explorer up`、`usdb-explorer check`。首次部署用 `prepare`。凭据在 Gateway 启动时读取。常规 `check` 不覆盖下方 Bitcoin 接口，需单独验收。
- 回退时移除 `bitcoin` 节后重新生成部署。若原有锚点核对也依赖这套凭据，保留或迁回 `anchors` 节。旧 CLI 会拒绝未知字段。无需清空索引、账户、钱包或收藏。

## 接口与分页

获取 `GET /api/usdb/v1/overview`。只有顶层 `bitcoin_version` 为整数 `1` 才按此契约请求。该标志仅表示配置启用，概览不等待 Core。旧来源没有这个字段，未知版本也继续走既有路径。App 的来源检测在剩余时间允许时读取一次状态，未就绪不影响保存，错网、同高哈希冲突或核对时发生重组会阻止本次保存。

所有新接口仅接受 GET。下表 Gateway 路径相对 `/api/usdb/v1/bitcoin/`，Worker 路径相对 `/client/v1/usdb-testnet-v1/`。可按[来源 ID](api.md)切换，参数均不接受任意 URL。高度使用无前导零的十进制 uint32，哈希和交易 ID 使用无前缀的 64 位小写十六进制。分页只传服务端给出的 `next_cursor`，没有该字段即结束。

| Gateway | Worker 操作 | 结果 |
| --- | --- | --- |
| `stats` | `btc-stats` | 无参数，额外要求 `bitcoin_stats_version=1`。按同一链头采样的节点内存池、费率与挖矿数据 |
| `status` | `btc-status` | 是否裁剪、仍可查询的最低块体高度、全局交易索引状态 |
| `blocks` | `btc-blocks` | 最多 10 个连续区块头，由新到旧，含创世块。可带 `cursor` |
| `block/{ref}` | `btc-block?ref={ref}` | 首次可用高度或哈希，按完整哈希续页。含区块头、字节数、重量、每页最多 25 个交易 ID 与可用的手续费合计 |
| `transactions/{txid}` | `btc-tx?ref={txid}` | 可带 `block={hash}`。输入与输出使用同一偏移量，各取最多 25 条。续页必须同时带 `block` 与 `cursor` |

成功结果见[机器可读契约](bitcoin.schema.json)。统一包含 `schema_version=usdb-explorer-public:v1`、`bitcoin_version=1`、`network=btc-mainnet`、主网创世哈希 `genesis`、`updated_at` 与本次规范链头 `tip.{height,hash}`。时间戳 `updated_at` 使用 UTC，区块头的 `time` 使用 Unix 秒。区块时间由矿工提供，顺序以高度和父哈希为准。

- **状态**　`pruned=false` 时 `prune_height=null`。`txindex` 取值为 `disabled`、`syncing`、`unavailable` 或 `ready`。仅当 Core 报告已同步且索引高度等于所采链头才用 `ready`。状态不代替具体区块与交易读取成功的证据。
- **区块头**　`items` 逐项包含 `height`、`hash`、`time`、`nTx`、`confirmations` 和非创世块的 `previousblockhash`。列表游标为 `首屏链头哈希.首屏高度.偏移量`。追加区块后从原检查点继续，发现分支替换时返回冲突。采样期间确认数变化也可能需要重新请求。
- **区块**　`header` 绑定规范链，`size` 以字节计，`weight` 以重量单位计。`offset` 从零开始，`txids` 沿原块顺序。游标为 `区块哈希.偏移量`。`total_fee_sats` 缺失表示统计不可用。
- **交易**　包含所在 `header`、`txid`、`size`、`vsize`、`weight`、`coinbase`、`input_count`、`output_count`、`output_sats`、`offset`、`inputs` 和 `outputs`。交易游标为 `区块哈希.交易ID.偏移量`。较短的一侧可先返回空数组。普通输入含 `index`、前序 `txid` 与 `vout`，可选 `prevout`。Coinbase 输入只含 `index` 与 `coinbase=true`。输出含 `index`、`value_sats`、脚本类型 `type` 和可用的 `address`，前序输出省略 `index`。不转发原始交易、脚本、签名、见证、上游错误正文或凭据。
- **金额**　所有 `*_sats` 为十进制整数字符串。按整个交易合计，不按分页求和。所有普通输入的前序输出均可用时计算 `fee_sats`，若 Core 同时提供手续费则核对。Coinbase 或数据不完整时省略该字段。真实零值保留为 `"0"`。Core 对创世块的 Coinbase 有[特殊限制](https://github.com/bitcoin/bitcoin/blob/v30.0/src/rpc/rawtransaction.cpp#L310-L312)，可以查看创世块头，不能由此保证这笔交易可通过交易接口取得。

### 统计字段与缓存

`stats` 复用规范链头、双链身份与 UTC 时间字段。Gateway 对每个可选调用单独限制 500 毫秒。并发请求共用一份按链头高度和哈希绑定的内存样本，最多保留 30 秒，命中时保留原始 `updated_at`。每次仍核对主网身份、同步状态和采样高度的哈希。分支变动时不返回冲突样本。客户端不缓存响应。

| 字段 | 含义 |
| --- | --- |
| `mempool.status` | `ready`、`loading` 或 `unavailable`。仅就绪时附带整数 `transactions`、`vbytes` 和十进制整数字符串 `total_fee_sats`、`min_sat_kvb` |
| `fees[]` | 严格按 `target` 为 2、6、12 排列。可用时同时给出 `blocks` 和十进制整数字符串 `sat_kvb`，否则只保留请求目标 |
| `mining` | `window` 为统计窗口。可选 `difficulty` 为最多三位小数的字符串，`hashes_per_second` 为取整后的 H/s 字符串。缺失值不补零 |

## 错误与负载

错误只读取 `error.code`。与现有接口相同，先核对 USDB 目录、链 ID 及创世块。Core 要求 `chain=main`、主网创世哈希正确、`initialblockdownload=false`、`blocks=headers>0`。每次检查链头哈希，返回前复核原高度。按快照核对确认数及目标区块的规范链身份。这是对所选来源的一致性检查，无法独立证明全网同步或数据真实性。

| HTTP | 代码 | 处理 |
| --- | --- | --- |
| 400 / 405 | `INVALID_QUERY`、`READ_ONLY` | 核对参数、偏移和请求方法 |
| 404 | `BLOCK_NOT_FOUND`、`BITCOIN_TX_NOT_FOUND` | 检查哈希、交易 ID 及指定区块 |
| 409 | `BITCOIN_NETWORK_MISMATCH`、`STATE_CHANGED` | 停止展示。核对来源，丢弃旧页后重新查询 |
| 409 | `BITCOIN_UNCONFIRMED` | 只标记待确认，入块后可核对完整详情 |
| 429 / 503 | `RATE_LIMITED`、`BUSY` | 降低频率并退避 |
| 502 | `INVALID_UPSTREAM_RESPONSE` | 上游结果不符合契约，检查版本 |
| 503 | `BITCOIN_DISABLED`、`BITCOIN_NOT_READY`、`BITCOIN_UNAVAILABLE` | 分别检查开关、同步进度和 Core 连通性或权限 |
| 503 | `BITCOIN_PRUNED`、`BITCOIN_TXINDEX_REQUIRED` | 使用保有该历史的来源，或带完整区块哈希查交易 |

Gateway 每次浏览请求最长 10 秒，单个 Core HTTP 请求最长 4 秒、响应最多 8 MiB。区块费用统计另限 1 秒。超大交易可能超出上游读取限制。专用并发上限 2，按 Gateway 看到的对端 IP 计费，40 个令牌的突发容量，每秒恢复 10 个，每次消耗 4 个。反向代理后的用户可能共享额度。与 USDB 请求分开计数。只缓存最近一份已核对区块的静态交易 ID 列表、大小、重量及可选费用，最多复用 30 秒。每次续页重查规范性与裁剪边界。浏览器和 Worker 响应均禁止存储。

## 验收

1. 使用已有的 Explorer 入口读取 `overview` 和 `bitcoin/status`，核对测试网身份、BTC 主网创世哈希及同步结果。不要把 BH 稳定高度当成 Core 链头。
2. 读取 `bitcoin/blocks`，从首项完整哈希进入 `bitcoin/block/{hash}`。比较交易数、确认数和时间。续页检查父哈希和偏移。
3. 选择非创世块中一笔交易，请求 `bitcoin/transactions/{txid}?block={hash}`。当 `txindex=ready` 时再单独按交易 ID 查询。对比金额以及区块哈希。
4. 开启关联索引的部署另查 `bitcoin/blocks/{hash}`，核对其覆盖高度与 USDB 引用。旧来源验证 USDB 查询和原始锚点路径仍可用。
5. 统计启用时读取 `bitcoin/stats`，对照节点内存池、算力与费率窗口。可选只读验收命令为 `EXPLORER_LIVE_ORIGIN=https://explorer.example.org EXPLORER_LIVE_BITCOIN_STATS=1 python3 -B tests/test_client_live.py LiveBitcoinStats`，把示例替换为待验收的源站。该用例要求内存池就绪且有算力和难度，允许目标费率缺失。

本地复核使用 [Gateway 测试](../../gateway/bitcoin_api_test.go)生成合成响应，由 [Worker 对照脚本](../../tests/common/bitcoin_contract.py)检查字段与分页。安装 `jsonschema` 时同步验收 Schema。[浏览器用例](../../tests/test_explorer_worker.py)中的 `IntegrationTest.test_bitcoin_browser` 和 `IntegrationTest.test_bitcoin_stats_browser` 使用本地夹具检查网站和 App 的搜索、翻页、分享、降级及冲突。未在真实 Core、公开 Gateway 或 OOD 执行上述步骤。

RPC 字段依据 Bitcoin Core 30.0 的 [getblockchaininfo](https://bitcoincore.org/en/doc/30.0.0/rpc/blockchain/getblockchaininfo/)、[getindexinfo](https://bitcoincore.org/en/doc/30.0.0/rpc/util/getindexinfo/)、[getblock](https://bitcoincore.org/en/doc/30.0.0/rpc/blockchain/getblock/)、[getblockstats](https://bitcoincore.org/en/doc/30.0.0/rpc/blockchain/getblockstats/) 和 [getrawtransaction](https://bitcoincore.org/en/doc/30.0.0/rpc/rawtransactions/getrawtransaction/) 文档。
