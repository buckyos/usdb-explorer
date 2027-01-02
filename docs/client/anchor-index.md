# M1.3 双链关联索引

[双链浏览](dual-chain.md) · [读取契约](api.md) · [网站与 App 构建](m2.md) · [验收计划](delivery.md)

## 可以查询什么

| 数据源 | 首页与 Bitcoin 页 | BTC 区块反查 |
| --- | --- | --- |
| 旧网关，或未启用索引 | 保留区块、交易、地址、矿工证、BH 稳定高度与按需单块核对 | 不显示新入口 |
| 已启用，连接私有 USDB Indexer | USDB 回填进度、最近六组已引用高度、最近锚点与矿工证历史入口 | 可按 BTC 高度或已核对的哈希查看 USDB 引用。历史不足时显示原因 |
| 另接已同步 Bitcoin Core | 额外展示该主网节点的 BTC 链头 | 支持普通规范 BTC 区块的出块时间、交易数、确认数和父块。可区分范围内零引用 |

Bitcoin 页默认按 BTC 高度或 64 位无前缀哈希查引用。切换到「USDB 查锚点」可输入 USDB 高度或带 `0x` 的区块哈希。两种方式均可输入铭文 ID。从矿工证打开事件页时，历史截止位置固定为该证的查询快照。事件按 BTC 高度和事件 ID 倒序展示。独立客户端只读取 Explorer，不连接 Bitcoin Core、私有 Indexer 或节点控制服务。

## 未接入完整 BTC 浏览时

网站和个人 App 在 Bitcoin 关联页自动刷新概览。最近引用来自已回填的 USDB 区间，与最新已索引的 USDB 区块可能不同。分组数只计已覆盖区间。没有独立 Bitcoin 区块头时，找不到锚点不会显示为零引用。

点击「核对最新已索引区块」或「核对本块报告」会重读概览，再按本次索引中的固定哈希读取一个区块和经济报告。矿工证索引就绪时，客户端在同一历史快照读取出块矿工证，核对成功即可打开[持有人地址](bitcoin-addresses.md)。页面保持本次核对结果，刷新或离开再返回后恢复概览。定时刷新不会重放报告。BTC 引用高度与 BH 稳定高度的差值用于说明两次采样的相对位置，无法表示距 Bitcoin 主网链头的同步进度。

## 启用与关闭

该功能默认关闭，仅用于 `usdb-testnet-v1`。先使用包含本版 Gateway 的源码或发行包。保持原来的 `rpc`、`ingress` 和其余设置。在运维源配置 JSON 顶层增加以下字段即可启用基础索引。同机模式沿用本机 Indexer，外部模式必须提供 `rpc.indexer_url`。

```json
{
  "anchors": { "enabled": true }
}
```

可选的 Bitcoin Core 配置如下。示例端口仅代表预先准备好的本机回环入口，不能据此假定 USDBNode 已发布 BTC 端口。

```json
{
  "anchors": {
    "enabled": true,
    "bitcoin_url": "http://127.0.0.1:8332",
    "auth_file": "/srv/usdb-explorer/secrets/bitcoin.auth"
  }
}
```

- `local-node` 仅接受 HTTP 回环地址，沿用私有套接字中继。`external` 需提供网关容器可达的 HTTPS origin。两者均不接受路径、URL 凭据、查询参数和片段。若只有节点内部私网端口，可先仅启用基础索引。
- 由管理员单独提供一行 `用户名:密码` 格式的专用文件，使用绝对路径，限制宿主访问权限，并确保容器 UID/GID 65532 可读。仅使用锚点核验时，只给专用账号授权 `getblockchaininfo`、`getblockhash` 和 `getblockheader`。网关启动时读取该文件，凭据更新后重新创建网关容器。Compose 中只保存文件路径，不复制凭据到运维 JSON、App 或发布包。不要使用矿工私钥、节点管理口令或通用钱包账号。
- 启用后网关挂载单独的 `anchor-data:/data` 卷，不增加宿主监听。源配置修改后按现有流程在维护窗口执行 `usdb-explorer down`、`usdb-explorer prepare --replace`、`usdb-explorer up` 和 `usdb-explorer check`。首次部署按原流程 prepare。以上步骤未在真实节点执行。
- 在 `GET /api/usdb/v1/overview` 核对 `anchors.status`、`coverage.through` 和 `coverage.head`。常规 `check` 不验证完整回填或 BTC 绑定。数据源未提供 `anchors` 时检查配置、网关版本和是否已重建部署。旧客户端仍可忽略扩展字段。
- 关闭时移除整个 `anchors` 对象，按相同流程更新。回退旧版前先移除该对象，旧版拒绝未知配置。保留卷后可以继续核对与回填。网络不匹配时拒绝复用。不要清空 PostgreSQL、钱包或水龙头卷。

另需普通 BTC 区块与交易读取时，按 [Bitcoin v1 配置说明](bitcoin.md)显式启用 `bitcoin.enabled` 并调整专用权限。可复用此处的 Core 配置，不要配置两套来源。

## 一致性与成本

1. [索引器](../../gateway/anchors.go)使用既有读取契约的 `eth_getBlockByNumber(ref, false)`。响应可能含交易哈希列表，索引仅取头部字段，后台不执行区块经济重放。测试网 v1 的 UIP-0007 `extraData` 恰好 111 字节，按大端解析载荷版本 1、难度规则 1、BTC 高度、复用年龄、快照、系统状态、交易 ID 和铭文序号。创世块没有 selector。依据[固定网络版本](https://github.com/buckyos/usdb/blob/8d45b31f1bf43565579787069238d17c51e19aa1/docker/networks/testnet-v1/artifacts/usdb-chain-bootstrap-config.json)，复用上限为 6650。高度不得后退，同高要求身份相同且年龄连续。规则变更前需另行适配。
2. 单写入者按高度顺序扫描，从创世块之后开始。每批至多 64 个区块，约 4 秒后不再向该批增加读取。重新查询批尾哈希后，分支截断、新行与索引关联在一个 SQLite 事务内提交。末行即检查点。回填间隔 1 秒，追平后间隔 5 秒。出现分叉时查找共同祖先，回滚旧分支并续扫。概览使用内存摘要，超过 45 秒未更新则标为不可用。
3. [历史绑定](../../gateway/bitcoin.go)用 `get_state_ref_at_height` 钉住高度、系统状态、注册表及区块快照，校验快照、提交、作用域和版本集。多块共用一个 BTC 高度时只保存一个绑定。每轮优先核对最近锚点，再处理至多四个到期高度。旧缺口至少间隔一分钟重试，已核对的旧高度每小时起重新排队。可用时再与 Core 的规范哈希比较。相同 selector 突然指向新 BTC 哈希时保留首次哈希，撤销可用标记。原身份恢复后可重新核对。发布概览前再次确认最近的绑定仍然有效，避免后台较早的结果覆盖前台已发现的冲突。
4. [反查](../../gateway/anchor_api.go)从同一数据库快照取首末高度、计数和每页最多 25 条引用。续页用 BTC 哈希和原 USDB 检查点，新增区块不会挤动旧页。响应前重新核对 BTC 历史状态和 USDB 检查点，冲突返回 `STATE_CHANGED`。未完成回填时仅统计已覆盖前缀。历史不足时不以当前状态代填，也不返回零引用。仅核对区块头与历史状态，不代表已验证每个区块的交易、金额或共识。
5. 事件接口按当前目录的 BTC 起始高度至指定快照查询 `get_pass_history`。该上游接口不接收快照上下文，网关在前后读取相同状态引用并比较 `upstream_reorg_epoch`。未提供该计数时不开放事件结果。事件 ID、USDB 高度和计数均以十进制字符串传输。公开结果排除上游原始 owner 和 satpoint。普通 BTC 任意地址、UTXO、内存池及逐交易浏览不在本阶段范围内。

## 验收

- 在 `gateway/` 运行 `GOWORK=off go test -race ./...`，覆盖 10,000 行模拟索引、断点重开、同高替换、深度回滚、哈希冲突恢复、旧游标、缺口、节点同步和事件读取期间重组、前台发现冲突后延迟发布的后台查询结果。检查 `go vet ./...` 及 `CGO_ENABLED=0` 构建。
- 按 [M2 复核命令](m2.md)验证两个入口与本地包。测试仅使用隔离样本。若概览中的同一 USDB 区块与反查结果或单块报告的 selector 不一致，客户端撤下有冲突的关联，刷新后重新核对。部署渲染见 [public_services](../../tests/test_public_services.py)。完整 Nginx 容器联调依赖可用的 Docker 环境。
- [M1.4 联调](m1-4.md)已核对实际 USDB 区块、历史证、反查和网站时延。[M6.3 实机记录](../products/r32-bitcoin-and-ord.md#首次回填和增量核验)补充首次追平、SQLite 文件增长和增量引用的分页核验。独立 BTC 头、实际重组恢复与生产吞吐量仍待验收。
