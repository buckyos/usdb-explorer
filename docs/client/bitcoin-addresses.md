# M5.7 · Bitcoin 地址与 USDB 矿工证

网站和 BuckyOS App 共用一张 Bitcoin 主网地址页。用户可以从搜索、交易输出和矿工证进入，先看地址在什么高度有多少余额、持有哪些矿工证，再按需查看余额变化。USDB 测试网 v1 使用 Bitcoin 主网地址。

## 依赖和故障边界

```text
网站 ──────────────────┐
App → 私有 Worker ──────┴→ 所选 Explorer Gateway
                           ├─ Bitcoin Core              区块、交易与网络统计
                           ├─ USDB Indexer              矿工证持有关系
                           ├─ Balance History (BH)      稳定余额、历史和资金流
                           └─ Esplora 兼容服务（后续）   地址交易、UTXO 和未确认活动
```

Gateway 直接调用所需的私有服务。Indexer 保留现有的 BH 依赖，禁止通过 Indexer 转发 Esplora 请求。节点同步、出块、共识、Indexer 数据库及其就绪条件均无需变更。每个选配来源单独限并发、限时和校验身份。概览只公布配置能力，探测不触发地址查询。故障只影响相应面板。禁止把地址自动发到公共服务或其他已保存来源。

## 接口及阶段验收

所有读取都走 `GET /api/usdb/v1/`。旧站没有 `overview.bitcoin_address_capabilities` 时客户端仍能显示地址和能力说明。版本 1 独立声明 `miner_passes`、`balance`、`balance_history`、`transactions`、`utxos`、`mempool`。后三项本轮固定关闭。用户看到的“未提供”“正在同步”“历史已裁剪”“查询失败”和成功返回的零值必须能区分。

1. **M5.7.1 地址入口**。校验 Base58Check 的主网 P2PKH / P2SH 以及 bc1 的 SegWit 校验和、版本和长度。保留 Base58 大小写，统一全大写 SegWit。Gateway 根据标准输出脚本计算 Electrum 顺序的脚本哈希用于上游查询，网站和 App 独立计算并核对。拒绝混合大小写、错误网络、裸脚本和任意参数。旧来源无需 Core 或新接口即可打开地址页。
2. **M5.7.2 矿工证**。`bitcoin/addresses/{address}/passes` 读取 `get_owner_passes_at_height`，固定高度和系统状态，每页 10 条，按最近事件降序。续页必须携带 `height`、`state` 和 `cursor`。前后核对历史快照、区块哈希和重组代次，核对每条记录的持有脚本。矿工证详情和地址之间沿用同一快照。分别展示该高度的持有数量和此前是否曾有效持有。奖励地址、Leader 绑定或一次转账均不能证明持有关系。
3. **M5.7.3 BH**。`bitcoin/addresses/{address}/balance` 返回稳定高度、哈希、提交、余额及可查询边界。`bitcoin/addresses/{address}/history` 以 `height`、`commit` 固定同一视图，`window` 限 144 或 1008 块，最多 24 桶。使用半开区间，起点受历史下限限制。核对桶边界、流量、变化次数、余额连续性和期末值。流入和流出分别累计各块净增加和净减少，不能据此推算逐笔交易额或可花费余额。金额以十进制 sat 字符串传递。BH 与矿工证各自标明高度，不冒充实时链头。
4. **M5.7.4 可选完整索引**。Gateway 添加独立 Esplora HTTP 适配器，按接口探测能力，核对主网和链头，限制翻页、响应大小、超时与重试。区分已确认、未确认及冲突。只提供 Electrum 协议的服务需要对应适配器。BH 的单个 outpoint 查询无法枚举地址 UTXO。
5. **M5.7.5 部署与验收**。分开测量索引初建、追赶、重组、磁盘增长和查询延时。覆盖未安装、单项开启、服务中断、恢复和旧版本回退。验收网站、OOD、独立 Worker 与真实 USDB 节点。索引独立存储，卸载不动核心卷。

### 持有人地址的证据和降级

当前 Indexer 的 `get_pass_economic_profile` 返回 `owner_script_hash`，`owner_btc_addr` 可以为空。两项能力都启用时，Gateway 在单证详情中可用 BH 的 `resolve_script_hashes` 补全一个地址，限定 500 毫秒。只采纳主网中状态为 `found_base` 或 `found_overlay` 的标准地址，重新编码后必须匹配持有人脚本。注册表缺失、覆盖不全、返回冲突、繁忙或超时均保留原详情及脚本哈希。已知地址仍可独立向 Indexer 查询持有关系。

地址页进入时读取余额和持有关系，前台约 60 秒刷新。经矿工证或翻页进入时只固定持有快照，余额独立标注 BH 稳定高度。窗口只在本地切换，不写入公开链接。每个来源各有两个并发名额，每次查询最多 7 秒。`ADDRESS_DISABLED` 表示未开启，`BALANCE_NOT_READY` 表示服务暂未就绪，`BALANCE_PRUNED` 表示保留边界已不覆盖请求，`STATE_CHANGED` 要求重新获取快照。完整请求、参数和数据类型见[客户端契约](api.md#bitcoin-地址)和[响应 Schema](bitcoin-address.schema.json)。

## 运维启用

默认关闭。按需在现有 Explorer 配置顶层添加以下节。两项均可单独省略。

```json
{
  "bitcoin_addresses": {
    "miner_passes": true,
    "balance_history_url": "http://127.0.0.1:28010"
  }
}
```

矿工证需要 `rpc.indexer_url`。本机模式使用私有回环 HTTP 和现有内部中继，外部 BH 使用 HTTPS。不要将 BH 或 Indexer 端口公开。更新部署并执行 `down`、`prepare --replace`、`preflight`、`up`、`check` 后，另用已知地址核对每项启用能力、快照、分页和裁剪提示。回退旧配置解析器前移除新增节，不需重建索引。

### 发布后的只读核对

在明确指定的可信来源上使用已公开的 Bitcoin 主网样本。优先选一条拥有矿工证和近期余额变动的地址。下面的验收只在两个变量都设置时发出请求，可分别验证只启用矿工证、只启用余额及两者同时启用的来源。

```bash
EXPLORER_LIVE_ORIGIN='https://explorer.example.test' \
EXPLORER_LIVE_BTC_ADDRESS='<主网样本地址>' \
python3 -B tests/test_client_live.py LiveBitcoinAddress -v
```

实际读取使用 `get_network_type`、`get_readiness`、`get_block_commit`、`get_address_balance`、`get_address_balance_timeseries` 和 `get_address_flow_buckets`。仅通过私网提供这些服务。客户端没有通用 BH 方法调用入口。按持有快照复查矿工证详情时，核对其持有人脚本与地址页一致。若来源没有保留可用的历史区间，测试仅检查余额，需另用有覆盖的样本核对图表。
