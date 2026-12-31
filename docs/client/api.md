# 客户端读取契约 v1

[M0 评审](README.md) · [双部署架构](architecture.md) · [现有公共接口](../usdb-public-api.md) · [网络契约](../network-contract.md)

网站和 [BuckyOS 开发版](m2.md)共用十八项基础读取操作、五项可选的 [Bitcoin 主网读取操作](bitcoin.md#浏览与分享)和三项[地址读取操作](bitcoin-addresses.md)。区块、交易、块内交易、地址活动、账户排行、内部交易、Bitcoin 引用、候选矿工证和矿工证事件均可分页。单块经济报告通过经济页与[双链锚点页](dual-chain.md)按需读取。

## 数据源与网络

[发布目录](networks.md)按网络绑定来源 ID、经审核的来源 origin 与固定操作集。公共分享基址由部署者另行指定，不能从来源推导。链上查询只接受来源 ID。所有者通过独立的本地接口管理 App 自定义来源。网站使用同源入口，App 端由 Worker 映射远端。原型只有离线样本，未指定真实服务域名。运营地址、可用性和容量在接入前单独验收。

[测试网目录](../../explorer/networks/usdb-testnet-v1.json)与[固定上游契约](../../explorer/networks/usdb-testnet-v1.contract.json)是预期身份的依据。禁止从服务的第一次响应学习预期值。[overview.schema.json](overview.schema.json) 是测试网概览最小字段投影，用于样本验收，允许忽略其他字段。它不代替实际网络身份核验和跨字段检查。

| 预期字段 | 公开响应 | 判定 |
| --- | --- | --- |
| `bundle_id` | `network.bundle_id` | `usdb-testnet-v1` |
| `chain_id` | `network.chain_id` 和 `chain_id_hex` | 十进制字符串 `202610030` 和 `0xc13956e` 同时正确 |
| `genesis_block_hash` | `network.genesis_hash` | 比较目录中的完整 32 字节哈希，不能使用 genesis 文件摘要替代 |
| `btc_network_id` 与 `btc_index_origin_height` | `network.btc_network` 与 `btc_index_origin_height` | `btc-mainnet`、`963800`。USDB 测试网使用 BTC 主网状态 |
| `btc_activation_registry_id` | 矿工证 `external_state.activation_registry_id`，经济报告 `selector.activation_registry_id` | 概览不提供此字段，有对应状态才对照目录校验 |

身份一致仅表明接口声明与目录相符。[网关](../../gateway/main.go)会检查其链上游的 chain ID 与创世块。客户端不能由此宣称独立验证了共识、归档完整性或全网同步。`network.json`、图标与钱包字段是展示或钱包提示，不能动态授权新来源。主网须另有正式目录、网关和样本，测试网重置或创世变化视为新网络，按 `bundle_id + chain_id + genesis_hash` 隔离收藏和路由。

## 操作面

M3.4 的[个人收藏](m2.md#个人收藏)独立于下表。网站没有对应的服务端接口。App 只访问本地 Worker 的 `GET` 和 `PUT /client/v1/usdb-testnet-v1/favorites`，不经过远端网关。

M5.3 的[数据源管理](networks.md#app-自主数据源)只在 App 中开放。以下路径在 `/client/v1/usdb-testnet-v1/` 下，要求有效所有者会话、准确的 HTTPS Origin、同源请求、JSON 请求体、不超过 2048 字节和专用 `X-Explorer-CSRF`。接口不接受来源前缀、查询参数、任意方法或上游报头。

| 操作 | 请求 | 结果 |
| --- | --- | --- |
| `POST source-test` | 仅 `origin` | Worker 用固定的 `overview`、`blocks`、可选 `trends` 检测。对声明 `bitcoin_version=1` 的来源，可在时间预算内另查一次 `bitcoin/status`。返回网络身份、高度、能力、耗时、测试时间及同会话同地址的短时 `ticket` 和到期时间 `until` |
| `PUT source-settings` | `action=save`，`revision`、`id`、`label`、`origin`、`ticket`。新增时 `id=null` | 返回新目录。地址变化时替换 ID，重命名保留 ID |
| `PUT source-settings` | `action=prefer` 或 `remove`，`revision` 与 `id` | 更改实例默认来源或移除自定义来源。版本不匹配返回 `409 SOURCES_CONFLICT`，默认来源受保护 |

网站适配器调用下表中的同源 GET。App 调用同源 `GET /client/v1/usdb-testnet-v1/{operation}`，由 Worker 校验参数并重新构造上游请求，仅返回页面所需字段。禁止额外或重复参数。App 的 `overview.client_session` 包含 `network`、`expires_at`、`source_id`、`source`、`sources`（列出 `id`、`origin` 和自定义来源的 `label`）与 `public_base`（未配置为 `null`）。保留原 `GET /client/v1/session`，返回内置 `default` 与同一份目录，无须连接远端。元数据还包括 `preferred`、`source_revision`、`source_csrf` 和 `source_error`。私有存储异常时 `preferred` 为 `null`，提示手动选择。网站不需要也不读取会话元数据。带星号的接口以 Blockscout v9.0.2 源码与合成样本为基线。已有[实机记录](m1-4.md)覆盖部分接口，M3.3 新增的四项待读取真实测试网样本。

内置 `default` 沿用原路径。备用来源在网站使用 `/sources/{id}` 前缀，App 使用 `GET /client/v1/usdb-testnet-v1/sources/{id}/{operation}`。Worker 对来源 ID 做精确匹配，未知 ID 返回 `404 SOURCE_UNKNOWN`。仅下列链查询及双链扩展允许选择来源。局部路径不透传，未授权的请求不能取得目录。`favorites` 与 `session` 仍只有各自原路径。

| operation | 参数 | 上游路径与约束 | 页面 |
| --- | --- | --- | --- |
| `overview` | 无 | `/api/usdb/v1/overview` | 身份、链头、索引、矿工证能力 |
| `blocks` | 分页 | `/api/v2/blocks?type=block` | 最新区块 |
| `block` * | `ref` | `/api/v2/blocks/{ref}` | 高度或哈希详情 |
| `block-transactions` * | `ref`、分页 | `/api/v2/blocks/{ref}/transactions` | 块内交易 |
| `transactions` * | 分页 | `/api/v2/transactions?filter=validated` | 已打包交易 |
| `transaction` * | `hash` | `/api/v2/transactions/{hash}` | 金额、回执状态、费用 |
| `address` * | `address` | `/api/v2/addresses/{address}` | 余额 |
| `address-transactions` * | `address`、分页 | `/api/v2/addresses/{address}/transactions` | 地址活动 |
| `accounts` * | 分页 | `/api/v2/addresses/` | 账户排行，保留上游尾斜杠 |
| `internal-transactions` * | 分页 | `/api/v2/internal-transactions` | 全链内部调用 |
| `address-internal-transactions` * | `address`、分页 | `/api/v2/addresses/{address}/internal-transactions` | 指定地址参与的调用 |
| `transaction-internal-transactions` * | `hash`、分页 | `/api/v2/transactions/{hash}/internal-transactions` | 指定父交易中的调用 |
| `passes` | 可选 `height,state,cursor` | `/api/usdb/v1/passes` | 当前或历史标准候选集 |
| `pass` | `id`，可选 `height,state` | `/api/usdb/v1/passes/{id}` | 经济属性、铭文关系 |
| `trends` | 无 | `/api/usdb/v1/trends` | [最近最多 120 个连续区块](trends.md)及实际覆盖信息 |
| `economics` | `ref` | `/api/usdb/v1/blocks/{ref}/economics` | 绑定区块的经济报告 |

参数按操作独立校验。`block` 的 `ref` 允许规范无符号十进制 uint64 区块高度或小写 `0x` 加 64 位十六进制哈希。`block-transactions` 和 `economics` 只允许区块哈希。`address` 为 `0x` 加 40 位十六进制。`id` 为小写 64 位十六进制、`i` 和规范十进制 uint32 序号。十进制除零本身不得有前导零。按参数编码，禁止拼接原始查询串或服务返回的 URL。查询当前矿工证仅传 `id`，历史查询必须同时指定 `height` 和 `state`，分别为 uint32 BTC 高度及不带 `0x` 的 64 位小写系统状态 ID。客户端还须把返回的快照 ID 与所选区块核对。

### M3.1 与 M3.2 的页面绑定

客户端路由统一使用 `#/usdb-testnet-v1/` 前缀。以下参数仅用于选择和核验公开数据。

| 路由 | 绑定与核验 |
| --- | --- |
| `passes`、`passes/{height}` | 当前榜单可刷新。历史高度解析后固定为 `passes/{height}/{state}/{snapshot}/{btcHash}`。点击当前榜单的下一页或矿工证时，返回页也固定到原快照 |
| `pass/{id}`、`pass/{id}/{height}/{state}/{snapshot}/{btcHash}` | 单独输入 ID 查当前证。历史候选集、前序铭文和协作主证链接沿用原快照。展示 `raw_energy`、`collab_contribution`、`effective_energy`、等级、难度因子和贡献能量的协作证数量。能量均按 uint128 处理。缺少扩展数据时不补零 |
| `economics`、`economics/{height或hash}` | 入口只取概览，显式核验先按 Blockscout 区块详情定位哈希。历史查询和重试绑定哈希。页面退出前台后需手动重查 |

报告由网关对照规范区块核验，客户端再核对区块标识、父哈希、交易数、可用的矿工地址与 Gas 总量。核对 `issued_before_atoms + emission_atoms = issued_after_atoms`、矿工获得的增发和手续费分配总量。发行累计值不能用作流通量。

逐笔接受最多 2000 笔交易，每笔哈希唯一，状态为 0 或 1。核对 `gas_used × effective_gas_price_atoms = fee_atoms = miner_fee_atoms + dao_fee_atoms` 和两类分账的全块合计。`miner_only` 的 Dividend 费用为零，`miner_and_dividend` 要求 `feeSplitPolicyVersion=1` 且 Dividend 地址非零。报告缺少全部扩展字段时只展示旧汇总，部分缺失、核对冲突或不支持的版本不能展示为已核对。

### Bitcoin 主网浏览

以 `overview.bitcoin_version=1` 发现[Bitcoin v1](bitcoin.md)能力。字段缺失或未知时保留原有页面，不发送新请求。可独立于关联索引启用。字段、错误、缓存及游标规则见[接口与分页](bitcoin.md#接口与分页)和[响应 Schema](bitcoin.schema.json)。

| Worker 操作 | 参数 | Gateway 路径 | 内容 |
| --- | --- | --- | --- |
| `btc-stats` | 无 | `/api/usdb/v1/bitcoin/stats` | [网络统计](bitcoin.md#网络统计)，还须声明 `overview.bitcoin_stats_version=1` |
| `btc-status` | 无 | `/api/usdb/v1/bitcoin/status` | 规范链头、裁剪、交易索引 |
| `btc-blocks` | 可选 `cursor` | `/api/usdb/v1/bitcoin/blocks` | 每页 10 个区块头 |
| `btc-block` | `ref`，可选 `cursor` | `/api/usdb/v1/bitcoin/block/{ref}` | 区块和每页 25 个交易 ID |
| `btc-tx` | `ref`，可选 `block,cursor` | `/api/usdb/v1/bitcoin/transactions/{ref}` | 已确认交易，输入、输出各 25 条 |

### Bitcoin 地址

使用独立的 `overview.bitcoin_address_capabilities.version=1`。以下接口无需 `bitcoin_version`、区块浏览器索引或 USDB 关联索引。Worker 将地址从查询参数转到固定的路径段，其他参数保持同名。客户端和 Gateway 按 Bitcoin 主网校验地址及脚本哈希，Worker 校验地址格式、与请求的一致性及[响应结构](bitcoin-address.schema.json)。新来源探测只报告能力声明，不发出地址查询。

| Worker 操作 | 参数 | Gateway 路径 | 必需能力 |
| --- | --- | --- | --- |
| `btc-owner` | `address`，固定快照时加 `height,state`，续页再加 `cursor` | `/api/usdb/v1/bitcoin/addresses/{address}/passes` | `miner_passes` |
| `btc-balance` | `address` | `/api/usdb/v1/bitcoin/addresses/{address}/balance` | `balance` |
| `btc-history` | `address,height,commit,window` | `/api/usdb/v1/bitcoin/addresses/{address}/history` | `balance_history`，先从余额读取高度与提交 |
| `btc-address-txs` | `address`，可选 `cursor` | `/api/usdb/v1/bitcoin/addresses/{address}/transactions` | `transactions` |
| `btc-utxos` | `address` | `/api/usdb/v1/bitcoin/addresses/{address}/utxos` | `utxos` |
| `btc-mempool` | `address` | `/api/usdb/v1/bitcoin/addresses/{address}/mempool` | `mempool` |

[地址活动](bitcoin-addresses.md#m574-地址活动)返回 `kind`、主网 `genesis`、索引 `btc_height`、`bitcoin_hash` 及 `items`。每项含 `txid`、`confirmed`，仅已确认项有 `block_height` 和 `block_hash`。交易含字符串 `received_sat`、`spent_sat` 和整笔 `fee_sat`，未花费输出含 `vout` 和字符串 `value_sat`。已确认交易满 25 笔时 `next_cursor` 为 `{tip_hash}.{last_txid}`，两个分段各为 64 位小写十六进制。待确认交易达到 50 笔时 `limited=true`。未花费输出和待确认交易不接受续页参数。

`ADDRESS_INDEX_UNSUPPORTED` 表示上游缺少接口，`ADDRESS_INDEX_UNAVAILABLE` 表示暂不可用，`ADDRESS_INDEX_LIMIT` 表示超出大小或输出数量限制。`ADDRESS_SPEND_CONFLICT` 表示同页重复花费同一输出。`STATE_CHANGED` 时丢弃游标重新开始。

### 双链查询与续页

[关联索引](anchor-index.md)提供以下两项扩展。未启用时概览没有 `anchors`，新版客户端仍提供原有 USDB 查询。已启用时概览包含索引状态、统计截止检查点、最近 selector、最近六组高度范围。可用时另有已核对的 BTC 哈希和 Bitcoin Core 链头。

| operation | 参数 | 上游路径 | 页面 |
| --- | --- | --- | --- |
| `bitcoin` | `ref`，可选 `cursor` | `/api/usdb/v1/bitcoin/blocks/{ref}` | BTC 区块与 USDB 引用 |
| `history` | `id,height,state`，可选 `cursor` | `/api/usdb/v1/passes/{id}/history` | 矿工证事件 |

BTC 首次定位使用 uint32 高度或无前缀的 64 位小写哈希，续页仅用哈希。游标为完整 USDB 检查点哈希、点号和上一页末行的 USDB 高度。事件页沿用矿工证的高度、系统状态、快照和 BTC 哈希，前两者传入查询，后两者在客户端验证。事件游标为最多五位的十进制页号。每页最多 25 行。禁止混用两种游标。状态冲突后清空该页并从第一页重新核对。

### M3.3 账户排行与内部交易

账户排行页面 `accounts` 读取[账户列表投影](https://github.com/blockscout/blockscout/blob/v9.0.2/apps/block_scout_web/lib/block_scout_web/views/api/v2/address_view.ex#L90-L96)。按索引余额降序、同额按地址字节升序，忽略大小写比较地址。仅使用 `hash`、`coin_balance`、`transactions_count`、`is_contract`。交易数为空时显示未知，零值保留。列表随索引变化，不展示法币估值、总供应量或持仓占比。

[账户续页](https://github.com/blockscout/blockscout/blob/v9.0.2/apps/block_scout_web/lib/block_scout_web/chain.ex#L747-L757)中的 `hash` 是地址。[地址控制器](https://github.com/blockscout/blockscout/blob/v9.0.2/apps/block_scout_web/lib/block_scout_web/controllers/api/v2/address_controller.ex#L985-L1006)允许 `transactions_count` 为空，查询编码为空串。兼容[网关测试样本](../../gateway/explorer_test.go)中没有这个键的格式。地址类端点的 [items_count 范围](https://github.com/blockscout/blockscout/blob/v9.0.2/apps/block_scout_web/lib/block_scout_web/schemas/api/v2/general.ex#L568-L574)为 1 到 50。验证本页长度或连续累计值，连续浏览的排名偏移量独立保存在当前页的 `history.state` 中。直接打开续页只显示页内序号。

内部交易页面有 `internal-transactions`、`address/{address}/internal-transactions` 和 `transaction/{hash}/internal-transactions` 三种范围。后两者先读取对象，核对地址属于调用方、目标或新合约，或核对父交易的哈希、区块与已知的块内位置。待打包时不请求追踪数据。全链和地址按区块高度、交易序号、调用序号降序，单笔交易按[调用序号升序](https://github.com/blockscout/blockscout/blob/v9.0.2/apps/explorer/lib/explorer/chain/internal_transaction.ex#L628-L642)。

[调用记录](https://github.com/blockscout/blockscout/blob/v9.0.2/apps/block_scout_web/lib/block_scout_web/views/api/v2/internal_transaction_view.ex#L30-L56)以 `transaction_hash + index` 区分。同一交易可有多条记录。`transaction_index` 为块内交易序号，`block_index` 为块内调用序号，`gas_limit` 为上限。调用值和执行结果分别展示，不作为净转账或手续费统计。单笔交易视图在父交易失败时明确提示回滚。缺少块内交易序号时保留未知，仍核对区块高度、同一交易的调用序号及游标前进方向。Worker 丢弃原始错误文本及附加元数据。[上游全链列表](https://github.com/blockscout/blockscout/blob/v9.0.2/apps/block_scout_web/lib/block_scout_web/controllers/api/v2/internal_transaction_controller.ex#L29-L65)在索引准备期间可能返回空列表。页面只说明本次查询结果，不能据此断定没有调用。

### Blockscout 续页

按 [v9.0.2 通用续页实现](https://github.com/blockscout/blockscout/blob/v9.0.2/apps/block_scout_web/lib/block_scout_web/chain.ex#L804-L824)和[地址交易契约](https://github.com/blockscout/blockscout/blob/v9.0.2/apps/block_scout_web/lib/block_scout_web/controllers/api/v2/address_controller.ex#L316-L333)分组。首屏不带续页参数，后续页重新构造完整键集，禁止继承服务返回的路径、过滤器或身份参数。

| 操作 | 允许的续页键 |
| --- | --- |
| `blocks` | `block_number, items_count` |
| `accounts` | `hash, fetched_coin_balance, transactions_count, items_count`，也支持不含 `transactions_count` 的旧样本 |
| `internal-transactions`、`address-internal-transactions`、`transaction-internal-transactions` | `block_number, transaction_index, index, items_count` |
| `transactions`、`block-transactions` | `block_number, index, items_count` |
| `address-transactions` | `block_number, index, items_count, hash, inserted_at, value, fee` |

`items_count` 必须大于零。仅地址活动中的待打包位置允许空区块号和序号。时间使用带 Z 的 UTC，金额按 uint256 精确处理。区块和全链交易列表的固定过滤分别为 `type=block`、`filter=validated`。详情页的续页始终携带原地址或区块哈希。仅当本标签页记录了前页时提供「上一页」，直接打开续页链接仍可回到第一页。

`/rpc` 允许广播签名交易，App 不代理 RPC。`/api/faucet/v1/claims` 的 POST 受来源和限额约束，App 不代理领取、补款或管理。私有 Indexer、管理 API、`/socket`、任意 Blockscout 路径均不在读取范围内。详情见[现有前端](../../frontend/README.md)、[网关分类](../../gateway/explorer.go)和[水龙头](../faucet-api.md)。

## 解析与刷新

1. **先核对概览**。外层 `schema_version` 必须为 `usdb-explorer-public:v1`。`updated_at` 是 UTC 采样时间，`chain.timestamp` 是块时间秒数字符串。可选服务失败时单独降级。未知主版本、来源身份冲突或身份校验不可用时阻断该来源，旧值不能继续呈现为已确认。
2. **判定索引**。`explorer.status=ready` 时取 `height/hash`。同高同哈希表示该次采样追上链头。低于链头时按 [M5.2](m5.md) 在卡片显示差值，连续大幅落后才在相关页面提示。若概览里的索引高于链头，或 App 的概览请求返回 `RECHECK_HEAD`，立即补查一次概览。仍高于链头时撤下结果并退避。同高不同哈希立即撤下相关结果，重验后仍冲突则阻断展示。`empty` 表示尚无索引，`unavailable` 表示无法读取。`/api/v2` 不自带网络身份，限定同一来源，核对可比高度上的区块哈希和详情标识，无法核实时标明未核对。
3. **判定矿工证**。`indexer.status=ready`、`query_ready` 与 `consensus_ready` 都为真且有 `btc_height` 才可查询。`btc_stable_height` 可空，未知时不得用其他高度替代。`syncing` 或 `unavailable` 只关闭受影响功能。BTC 高度是 uint32，不能与 USDB 高度相减。
4. **精确值**。USDB 高度、时间、能量、总数和 atoms 以规范十进制字符串进入领域层，检验范围后用整数运算，1 USDB = 10¹⁸ atoms。对 Blockscout 的 JSON 数字在解码之前做无损处理，拒绝已失去精度的数据。缺失、空值、空列表、零余额、合约创建时的空接收方分别呈现。交易执行状态与已打包、已确认分开。
5. **搜索**。完整地址查地址，十进制高度查区块，铭文 ID 查矿工证。32 字节哈希在预算内同时查交易、区块，按响应标识核对，两个有效结果分别展示。只有两个明确的未找到才报告无匹配。任一超时、索引不足或未支持，说明仍有未覆盖结果。禁止将任意输入作为路径透传。
6. **分页**。Blockscout 使用 `items/next_page_params`，只允许对应资源已审计的续页键、类型和长度，禁止覆盖固定过滤条件。账户与调用列表均核对页末记录与续页键，冲突时撤下该页。矿工证列表每页最多 25 条，`total` 和能量均为字符串。首屏保留 `external_state`，之后带 BTC `height`、不带 `0x` 的 `state=system_state_id` 与不透明 `cursor`（最多 4096 字节）。`state` 依赖 `height`，`cursor` 依赖两者。详情沿用高度和状态，禁止带游标。快照标识、BTC 哈希、注册表或状态改变时丢弃对应分页。客户端只对 `uip-0006:effective-energy-desc-pass-id-asc:v1` 的活跃标准证显示排名。检查页内唯一性、顺序和本地连续翻页的边界。游标限定可打印的非空 ASCII 字符，按参数编码后总查询长度不超过 5000 字节。
7. **区块经济**。使用详情哈希读取，响应的 `economics.schema_version` 为 `usdb-block-economics:v1`，外层无 `updated_at`。核对 `block_hash/block_number`。`verified` 时才显示 `amounts.emission_atoms`、`fees_atoms`、`miner_fees_atoms` 和 `dao_fees_atoms`。矿工证链接携带 `selector.pass_id`、`btc_height` 与 `system_state_id`。`genesis_not_applicable` 显示不适用。`usdb_semantics` 标为 `not_qualified` 的奖励、供应和手续费分配不显示，不重算共识公式，也不由单块推导全网供应。
8. **请求预算**。公共网关当前并发上限为 8，USDB 读取总时限 12 秒，概览中的可选 Indexer 限时 4 秒。没有标签页偏好时，App 先从本机取一次 `session` 确定来源。首页先取一次概览再并行读取两组列表，通常共三次链数据请求。首页及区块列表第一页出现列表首项高于概览索引且与链头高度不同时，可再取概览，与前述倒挂检查共享每轮一次的补查额度。匹配链头高度和哈希时可更新已显示的索引，暂缺对应检查点时保留已核实高度并显示「采样更新中」。不重复读取列表和历史数据。单个请求超时为 15 秒，上轮完成后通常约 15 秒刷新。Bitcoin v1 浏览页间隔约 60 秒，频道首页在概览后并行请求状态和区块头，网络统计、区块或交易详情只增加一次对应查询。概览或详情暂不可达时按错误分类退避，最长约 120 秒。单个列表失败可保留其他数据并在下轮刷新时重试。停止后台轮询。锚点页与单块经济页依次取概览、区块、经济报告与历史证，最多四次请求，不轮询也不在恢复前台时自动重放。创世块跳过后两步。矿工证索引未就绪时跳过最后一步。

## 失败映射

| 观察 | UI 与处理 |
| --- | --- |
| App 401 / 403 | 清除受保护视图。提示重新登录或无权限，禁止切到访客入口 |
| 身份不符或 `CHAIN_IDENTITY_UNAVAILABLE` | 分别说明身份冲突或无法确认，暂停该来源 |
| 400 / 明确 404 | 纠正格式 / 仅说明该来源当前未找到，保留索引进度 |
| 409 `STATE_CHANGED` | 撤下历史证和 BTC 哈希，保留单独核对成功的报告，提示手动重查 |
| 409 `BLOCK_NOT_CANONICAL` | 撤下报告并提示用户按高度重新定位规范块 |
| 429、`BUSY`、超时 | 显示受限或暂不可达与重试入口，避免多个组件各自立即重试 |
| `INDEXER_*`、`HISTORY_UNAVAILABLE` | 区分同步、未配置、版本、身份和历史缺失，保留独立链查询 |
| `ECONOMICS_NODE_UPGRADE_REQUIRED` | 详情可读，提示数据源尚不支持区块经济 |
| 502、非 JSON、错标识、超限、未知版本 | 丢弃该响应。只展示受控错误说明，不输出原始上游内容 |

现有 USDB 错误在 `error.code` 中。Blockscout 和代理错误可能是不同 JSON 或纯文本。M2 Worker 将失败归一为 `{ "error": { "code": "...", "retryable": false } }` 和相应 HTTP 状态。浏览器与 Worker 共同执行身份、对象绑定和能力判断，不因 App 登录成功跳过来源校验。
