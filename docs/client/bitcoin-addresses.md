# M5.7 · Bitcoin 地址与 USDB 矿工证

[四产品协作基线](../products/README.md) · [Server 与 Wallet 计划](../products/roadmap.md) · [Esplora 独立运维](../products/esplora.md)

网站和 BuckyOS App 共用一张 Bitcoin 主网地址页。用户可以从搜索、交易输出和矿工证进入，先看地址在什么高度有多少余额、持有哪些矿工证，再按需查看余额变化。USDB 测试网 v1 使用 Bitcoin 主网地址。

## 依赖和故障边界

```text
网站 ──────────────────┐
App → 私有 Worker ──────┴→ 所选 Explorer Gateway
                           ├─ Bitcoin Core              区块、交易与网络统计
                           ├─ USDB Indexer              矿工证持有关系
                           ├─ Balance History (BH)      稳定余额、历史和资金流
                           └─ Esplora 兼容服务          地址交易、UTXO 和未确认活动
```

Gateway 直接调用所需的私有服务。Indexer 保留现有的 BH 依赖，禁止通过 Indexer 转发 Esplora 请求。节点同步、出块、共识、Indexer 数据库及其就绪条件均无需变更。每个选配来源单独限并发、限时和校验身份。概览只公布配置能力，探测不触发地址查询。故障只影响相应面板。禁止把地址自动发到公共服务或其他已保存来源。

## M6.3 访客网站的只读范围

[访客网站](../products/server-visitor-live.md) 0.1.1 通过固定来源读取按地址持证、稳定余额和余额历史。只公开本站已启用且访客允许的能力。余额历史依赖余额快照，即使上游只声明历史也不会单独开放。上游的完整 Bitcoin 浏览、网络统计和 Esplora 地址活动不向该访客应用开放。

在 Bitcoin 页选择一条已核对的锚点，打开出块矿工证并点击「查看地址」。页面按同一快照查询持证关系，按 BH 稳定高度另查余额。若回填进度落后，可在[双链关联页](anchor-index.md)单独核对最近已索引区块。地址详情分享保留已固定的持证快照，去掉分页游标，打开后重新读取稳定余额。

如需验证部署，在仓库根目录执行以下匿名检查，替换为已授权的访客站 Zone 域名。命令会在同一网站查询候选首页第一张证的公开持有人地址，不打印地址、证号或余额。

```bash
python3 -B tests/check_visitor.py --zone alice.example.org --bitcoin
```

检查只读一页持证记录，若目标矿工证不在首页，会返回 `OWNER_SAMPLE_NOT_ON_FIRST_PAGE`。检查读取两个余额窗口并对照同一稳定提交，返回覆盖下界、稳定高度和实际桶数。若已有核对过的最近 BTC 哈希，再反查一页引用。`reverse=pending` 表示本次缺少可反查的绑定。覆盖进度和反查仍需单独验收。省略 `--bitcoin` 可检查旧站，不读取地址。

## 接口及阶段验收

所有读取都走 `GET /api/usdb/v1/`。旧站没有 `overview.bitcoin_address_capabilities` 时客户端仍能显示地址和能力说明。版本 1 独立声明 `miner_passes`、`balance`、`balance_history`、`transactions`、`utxos`、`mempool`。后三项由所选 Gateway 的 Esplora 配置分别声明。用户看到的“未提供”“正在同步”“历史已裁剪”“查询失败”和成功返回的零值必须能区分。

1. **M5.7.1 地址入口**。校验 Base58Check 的主网 P2PKH / P2SH 以及 bc1 的 SegWit 校验和、版本和长度。保留 Base58 大小写，统一全大写 SegWit。Gateway 根据标准输出脚本计算 Electrum 顺序的脚本哈希用于上游查询，网站和 App 独立计算并核对。拒绝混合大小写、错误网络、裸脚本和任意参数。旧来源无需 Core 或新接口即可打开地址页。
2. **M5.7.2 矿工证**。`bitcoin/addresses/{address}/passes` 读取 `get_owner_passes_at_height`，固定高度和系统状态，每页 10 条，按最近事件降序。续页必须携带 `height`、`state` 和 `cursor`。前后核对历史快照、区块哈希和重组代次，核对每条记录的持有脚本。矿工证详情和地址之间沿用同一快照。分别展示该高度的持有数量和此前是否曾有效持有。奖励地址、Leader 绑定或一次转账均不能证明持有关系。
3. **M5.7.3 BH**。`bitcoin/addresses/{address}/balance` 返回稳定高度、哈希、提交、余额及可查询边界。`bitcoin/addresses/{address}/history` 以 `height`、`commit` 固定同一视图，`window` 限 144 或 1008 块，最多 24 桶。使用半开区间，起点受历史下限限制。核对桶边界、流量、变化次数、余额连续性和期末值。流入和流出分别累计各块净增加和净减少，不能据此推算逐笔交易额或可花费余额。金额以十进制 sat 字符串传递。BH 与矿工证各自标明高度，不冒充实时链头。
4. **M5.7.4 可选完整索引**。Gateway 添加独立 Esplora HTTP 适配器，按接口探测能力，核对主网和链头，限制翻页、响应大小、超时与重试。区分已确认、未确认及冲突。只提供 Electrum 协议的服务需要对应适配器。BH 的单个 outpoint 查询无法枚举地址 UTXO。
5. **M5.7.5 部署与验收**。分开测量索引初建、追赶、重组、磁盘增长和查询延时。覆盖未安装、单项开启、服务中断、恢复和旧版本回退。按[三个阶段](../products/roadmap.md)交付。5a 完成模式隔离、磁盘保护与镜像安装，5b 在独立 BTC 节点实测，5c 验收网站、OOD、独立 Worker 与真实 USDB 节点。索引独立存储，卸载不动核心卷。

### 持有人地址的证据和降级

当前 Indexer 的 `get_pass_economic_profile` 返回 `owner_script_hash`，`owner_btc_addr` 可以为空。两项能力都启用时，Gateway 在单证详情中可用 BH 的 `resolve_script_hashes` 补全一个地址，限定 500 毫秒。只采纳主网中状态为 `found_base` 或 `found_overlay` 的标准地址，重新编码后必须匹配持有人脚本。注册表缺失、覆盖不全、返回冲突、繁忙或超时均保留原详情及脚本哈希。已知地址仍可独立向 Indexer 查询持有关系。

地址页进入时读取余额和持有关系，前台约 60 秒刷新。经矿工证或翻页进入时只固定持有快照，余额独立标注 BH 稳定高度。窗口只在本地切换，不写入公开链接。每个来源各有两个并发名额，每次查询最多 7 秒。`ADDRESS_DISABLED` 表示未开启，`BALANCE_NOT_READY` 表示服务暂未就绪，`BALANCE_PRUNED` 表示保留边界已不覆盖请求，`STATE_CHANGED` 要求重新获取快照。完整请求、参数和数据类型见[客户端契约](api.md#bitcoin-地址)和[响应 Schema](bitcoin-address.schema.json)。

## M5.7.4 地址活动

进入地址页不会自动向 Esplora 发送地址。用户点击「已确认交易」「未花费输出」或「待确认交易」时，Gateway 才查询相应的 [Esplora HTTP 接口](https://github.com/Blockstream/esplora/blob/master/API.md)。面板展示索引自身的链头和本次查询时间。页面定时刷新余额与矿工证时保留这份手动查询结果，点击「重新查询」才从第一页更新。地址、数据源或所选能力变更后清空结果。分享地址页不会附带交易游标或待确认记录。

| 能力 | 私有 GET 路径 | 边界 |
| --- | --- | --- |
| `transactions` | `/address/{address}/txs/chain`，续页追加 `/{last_seen_txid}` | 每页 25 笔，满页时可以继续，恰好读完时下一页为空 |
| `utxos` | `/address/{address}/utxo` | 单次最多接受 1000 项，超出拒绝整页。逐项区分已确认和待确认，按 25 项本地翻页 |
| `mempool` | `/address/{address}/txs/mempool` | 最多 50 笔，达到上限时提示可能还有更多，按 25 笔本地翻页 |

每次先检查 `/block-height/0`、`/blocks/tip/height`、`/blocks/tip/hash` 和 `/block-height/{height}`，核对主网创世与索引链头，读取后再次核对链头哈希。响应限制 8 MiB，不跟随重定向，不自动重试。当前接口用实际请求确认是否支持，概览和健康检查均不依赖 Esplora。超时、限流、接口缺失或响应异常不会改用另一个来源。可稍后重试或切换到可信来源。

交易按当前地址脚本匹配输入的前序输出和本笔输出。收到包含找零，净变化等于收到减去花费。手续费为整笔交易费用，不能再次从净变化扣除。非创币交易缺失前序输出、金额不守恒或交易与地址无关时整页拒绝。同一结果中出现重复花费时提示冲突。仅已确认记录在来源支持 Bitcoin 浏览时提供带区块哈希的交易详情链接。

链头一致只能证明该来源在本次读取期间返回一致的标识。索引可能落后，待确认交易也可能被替换或移除。UTXO 的地址归属和完整性依赖配置的索引，未逐笔验证其对应交易或探测上游自行截断。页面不会将它们相加作为可花费余额，也不承诺检测不同查询间的全部替换或双花。

## 运维启用

默认关闭。按需在现有 Explorer 配置顶层添加以下节。矿工证、BH 和 Esplora 均可单独省略。

```json
{
  "bitcoin_addresses": {
    "miner_passes": true,
    "balance_history_url": "http://127.0.0.1:28010",
    "esplora": {
      "url": "http://127.0.0.1:3001",
      "transactions": true,
      "utxos": true,
      "mempool": true
    }
  }
}
```

Gateway 的 `esplora` 只连接已运行的 HTTP 服务。M5.7.5 起可[在 Server 上独立部署与检查](../products/esplora.md)，也可沿用现有服务。示例端口需要按实际监听修改。仅提供 Electrum TCP 的服务不能直接使用。省略整个子节即关闭，提供 `url` 后未写出的开关默认开启，至少保留一项。只需 UTXO 时将 `transactions` 和 `mempool` 都设为 `false`。

`rpc.mode=local-node` 要求 Esplora 为回环 HTTP，沿用私有 Unix 套接字中继。外部 RPC 模式要求 Esplora 为 HTTPS。地址只接受根路径或 `/api`，禁止用户名、密码、查询和片段。仅配置可信服务，该服务可以看到用户主动查询的地址。未向访客开放原始 Esplora 路径、广播交易或通用代理。

矿工证需要 `rpc.indexer_url`。本机模式使用私有回环 HTTP 和现有内部中继，外部 BH 使用 HTTPS。不要将 BH、Indexer 或 Esplora 端口公开。更新部署并执行 `down`、`prepare --replace`、`preflight`、`up`、`check` 后，另用已知地址核对每项启用能力、快照、分页和裁剪提示。回退至仅支持 BH 和矿工证的版本前先移除 `esplora`，更早版本需移除整个 `bitcoin_addresses` 节，不需重建索引。

### 发布后的只读核对

在明确指定的可信来源上使用已公开的 Bitcoin 主网样本。优先选一条拥有矿工证和近期余额变动的地址。下面的验收只在两个变量都设置时发出请求，会查询所有已声明的地址能力，包括将样本发送至该来源配置的 Esplora。遇到链头变化需重新运行。

```bash
EXPLORER_LIVE_ORIGIN='https://explorer.example.test' \
EXPLORER_LIVE_BTC_ADDRESS='<主网样本地址>' \
python3 -B tests/test_client_live.py LiveBitcoinAddress -v
```

BH 读取使用 `get_network_type`、`get_readiness`、`get_block_commit`、`get_address_balance`、`get_address_balance_timeseries` 和 `get_address_flow_buckets`。仅通过私网提供这些服务。客户端没有通用 BH 方法调用入口。按持有快照复查矿工证详情时，核对其持有人脚本与地址页一致。若来源没有保留可用的历史区间，测试仅检查余额，需另用有覆盖的样本核对图表。
