# USDB 网络概览与矿工证

[返回手册首页](README.md) · [使用浏览器](using-explorer.md) · [部署模式](networking.md)

本页对应本分支新增功能，需安装包含此变更的后续 release；已发布的 v0.2.4 不包含这些页面。
升级会替换 frontend 和 gateway，不要求重建 Explorer 数据库或重置 USDB 网络。

## 网络概览

左侧 **USDB → Network overview**（`/usdb`）分别显示：

| 指标 | 含义 |
| --- | --- |
| USDB chain head | 所连接 USDB 节点观察到的最新区块 |
| Explorer indexed height | Blockscout 已索引区块高度；与上述节点高度比较显示索引差距 |
| Miner Pass index | usdb-indexer 已提交的 BTC 高度及查询就绪状态 |
| Bitcoin stable target | balance-history 暴露给索引器的 BTC 稳定高度 |

USDB 高度和 BTC 高度属于两条链，不能互相比较。页面每 15 秒刷新一次；失败时保留上次成功数据，
明确标注不是新结果。这些指标描述当前 Explorer 的数据源，不证明全网已经同步。

下方提供 Chain ID、币种、公共 RPC、genesis 和最新区块哈希，可点击 **Add network to wallet**
请求钱包添加网络，也可手动复制参数。私有 read/trace/indexer URL 不会作为公开网络资料返回。
此操作不请求私钥、签名或转账。

自动添加网络需要钱包接受公开的 RPC 和 Explorer 地址。MetaMask 要求这些公网地址使用
**HTTPS**；`http://localhost` 和 `http://127.0.0.1` 是本机开发例外，普通局域网 IP 或测试网域名
不属于例外。HTTP 入口仍可浏览区块和 USDB 页面，但不能据此认为钱包自动添加也能成功。

包含钱包提示改进的版本，会在发现公开 HTTP 地址时直接说明 HTTPS 要求并暂停 Overview 的
自动添加按钮，保留网络参数供查看。底部原有的添加钱包按钮使用相同检查。管理员应按
[HTTPS 配置指南](networking.md#内置-nginx-提供-https)配置实际的 TLS 入口、证书和公布 URL，再应用配置；
只把地址文字改成 `https://` 或反复点击按钮不能完成这一步。

| 钱包提示 | 含义与处理 |
| --- | --- |
| `HTTPS public RPC URL` / `HTTPS public Explorer URL` | 公布的公网地址仍是 HTTP；联系管理员配置 HTTPS |
| `No compatible wallet was detected` | 在启用钱包的浏览器中打开页面，或进入钱包自身的网络设置 |
| `Waiting for wallet…` | 请求已发出，打开钱包查看；当前按钮暂时不可重复提交 |
| `cancelled in your wallet` | 钱包报告用户取消；需要时可重新发起 |
| `already pending` | 钱包仍有待处理请求；先在钱包中确认或拒绝该请求 |
| `does not support automatic network setup` | 钱包不支持此接口；换用兼容钱包或使用钱包的网络设置 |
| `not authorized` | 检查钱包对当前网站的连接权限 |
| `disconnected` | 检查钱包连接状态和公共 RPC 的可达性 |
| `rejected the network settings` | 钱包拒绝网络参数；与管理员核对 RPC URL、Chain ID 和币种 |
| `could not complete the network request` | 未能确定具体原因；查看钱包内的提示，持续失败时联系管理员 |

成功提示表示网络已在钱包中可用；Overview 不替用户切换网络，需要在钱包内自行选择。
手动添加也受钱包自身的地址校验约束，不能保证绕过 HTTPS 要求。

## USDB 图标与钱包元数据

桌面和手机导航使用 `/assets/usdb/explorer.svg`。标签页、收藏夹、Apple／Android 快捷方式
和默认分享预览使用同款 Explorer 图标。原生币与钱包网络元数据继续使用
`/assets/usdb/logo.png`。图标随前端镜像发布，无需额外端口或外部下载。

`/network.json` 的 `iconUrls` 和 Overview 的 `network.icon_urls` 使用配置的实际访问地址
（保留非标准端口）。两个添加钱包入口会传递图标 URL，但是否采用由钱包决定；这不等于
MetaMask 已收录 USDB 原生币图标。更新浏览器自身的 Logo 也不会修改已有钱包中的资产数据。

安装包含此变更的版本后，执行 `down`、`prepare --replace`、`preflight`、`up`、`check`
应用前端和公开元数据，保留已有配置、钱包及数据卷。若标签页仍显示旧图标，可刷新页面；
浏览器收藏夹和系统快捷方式可能还需要更新各自的缓存。

## 矿工证浏览与查询

**USDB → Miner Passes**（`/usdb/passes`）默认按有效能量降序、矿工证 ID 升序展示活跃 Standard
候选矿工证，每页 25 条。该顺序用于审计查看，不预测下一位出块者，也不是全部历史矿工证列表。

- 使用完整铭文 ID（64 位交易哈希加 `i` 和铭文序号）查询矿工证；Collab 和非活跃矿工证也通过 ID 查询。
- BTC height 留空时查询索引器最新可用状态，填写时查询指定历史高度。历史数据不可用会明确报错。
- 详情包括状态、类型、所有者脚本哈希和可用的 BTC 地址映射、USDB 奖励地址、铸造高度、原始/协作/有效能量、等级、难度系数，以及声明的 Leader 和前序矿工证。
- 能量按十进制整数原值显示，避免浏览器浮点数精度损失；难度系数单位为 bps（10000 bps = 1）。
- 每份结果显示 BTC 高度，展开可查看 BTC 区块哈希、snapshot ID、system state ID 和 registry ID。
  翻页、详情和关联链接保持同一高度及状态标识。查询结果不会在后台自动跳到新高度。
- BTC 重组或历史状态变化时会提示重新查询；点击 **Latest active passes** 开始新的查询。
  “No active standard passes”表示成功返回空列表，与索引器未就绪或连接失败不同。

这些是索引器的只读状态视图，不证明某张矿工证已被某个 USDB 区块采用，也不等于奖励到账验收。
实际区块采用的矿工证、奖励和手续费入账见 [区块经济明细与验收](block-economics.md)，独立按区块核验。
全网供应量仍未完成验收；不提供水龙头、铸造或签名功能。
当前 USDB 测试网的矿工证仍关联 **Bitcoin mainnet**；测试 USDB 不能支付 BTC 铭文手续费。

## 接入索引器

`rpc.mode=local-node` 默认读取 `http://127.0.0.1:28020`，对应 usdb-node 默认 Docker 的私有索引器
端口。Explorer 通过已有私有转发通道访问，无需开放新公网端口。改过该端口时：

```bash
usdb-explorer configure --local-node --indexer-url http://127.0.0.1:28020
usdb-explorer down
usdb-explorer prepare --replace
usdb-explorer preflight
usdb-explorer up
```

`--indexer-url` 不修改 USDB 节点配置；同机模式只接受 HTTP loopback。源 JSON 中设置
`rpc.indexer_url: null` 可停用矿工证数据源；菜单仍存在并显示未配置状态。

`rpc.mode=external` 没有默认索引器地址。管理员需在源配置 `rpc` 中新增实际私网
`indexer_url`，确保 gateway 容器可达，再按上述 down/prepare/up 流程应用。
不要把索引器端口映射到公网。缺少这个可选数据源不会放宽或改变完整 Explorer 的 archive/tracing 预检要求。

索引器必须支持 `get_rpc_info`、`get_readiness`、UIP-0006 v1 的候选集与矿工证详情、历史状态绑定和
`get_pass_snapshot`。gateway 核对 BTC 网络与冻结的 activation registry；不兼容或不匹配时不展示矿工证数据。

## 排错

| API 错误码 | 含义与处理 |
| --- | --- |
| `INDEXER_NOT_CONFIGURED` | external 部署尚未配置 `rpc.indexer_url`，或已显式停用 |
| `INDEXER_NOT_READY` | 查询/状态尚未就绪；检查节点索引进度、历史回填或重组恢复，不要当作空列表 |
| `INDEXER_INCOMPATIBLE` | 上游缺少对应查询接口或版本；核对并升级节点，不能仅靠升级前端修复 |
| `INDEXER_NETWORK_MISMATCH` | BTC 网络或 registry 不一致；检查是否连错节点/数据目录，禁止用关闭校验绕过 |
| `PASS_NOT_FOUND` | 该 ID 在指定 BTC 高度不存在；核对 ID 和铸造高度 |
| `HISTORY_UNAVAILABLE` | 指定历史状态未就绪或未保留；检查索引状态，或重新查询最新状态 |
| `STATE_CHANGED` | 状态或分页游标失效；使用 Latest active passes 重新开始 |
| `UPSTREAM_UNAVAILABLE` | 私网数据源不可达/超时/返回失败；检查源配置及容器可达性 |
| `CHAIN_IDENTITY_UNAVAILABLE` | USDB RPC 不可达或 chain ID/genesis 无法确认；先处理节点连接 |
| `INVALID_UPSTREAM_RESPONSE` | 上游结果不符合固定查询契约；记录时间及查询 ID，管理员核对节点版本 |

公开健康观察可用 `curl -fsS "$explorer_url/api/usdb/v1/overview"` 和
`curl -fsS "$explorer_url/api/usdb/v1/passes"`。不要将带凭据的私网配置贴到公开问题中。
`preflight`/`check` 继续检查完整 EVM 浏览器能力；矿工证页的就绪状态通过上述专用接口确认。

## SourceDAO 公开入口

每个网络共享一套公开 SourceDAO 网站和后台，独立部署与升级。Explorer 的网络概览提供入口，
不会在本机自动安装 DAO 服务，也不依赖矿工 control-plane 的初始化标记。

执行 `usdb-explorer setup`，填写 `Public SourceDAO site URL`；留空表示不展示，输入 `-` 移除已有入口。
也可在配置 JSON 顶层设置 `"sourcedao_url": "https://实际DAO域名"`。
编辑后按 setup 提示执行 down、prepare --replace、up，保留原有数据库和凭据。
网站登录和钱包交易在独立 DAO 网站进行；此链接不表示 Explorer 已验证网站健康状态。

DAO 运维步骤见 [SourceDAO 网站手册](https://github.com/buckyos/SourceDAOBackend/blob/main/doc/SiteHandbook.md)。
