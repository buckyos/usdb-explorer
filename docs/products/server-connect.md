# M6.1d · 节点接入向导与能力发现

[管理架构](server-architecture.md) · [私有接口](server-api.md) · [CLI 配置](../handbook/setup.md) · [开发计划](roadmap.md)

## 运营者流程

首次部署、迁移节点或排查历史能力时，在运行 Explorer Server 的主机执行。开发树内可将 `usdb-explorer` 替换为 `./explorer/usdb-explorer`。不要求本机安装 USDBNode 管理 App、Bitcoin Core、Ord 或 electrs。

```sh
usdb-explorer server connect
```

1. 在 http://127.0.0.1:28043/ 输入本次启动口令。远程运维可使用 SSH 本地端口转发。只读控制台继续使用 28042，可同时运行。管理入口均不加入公网代理。
2. 选择同机或私网节点，填写读取 RPC。追踪和广播留空时沿用读取地址。已有独立路径和参考节点可以分别调整。参考节点用于核对检查点。保留源文件中的固定历史高度和交易样本。
3. 按需填写 Indexer 和余额历史 BH。清空表示关闭，已有双链关联或矿工证查询时必须保留 Indexer。Core 仅可选择启动时已经绑定的来源。取消勾选会从本次草稿移除 Core，并关闭由其提供的 BTC 浏览能力。其他设置如 Esplora 地址由原配置保留，切换模式时须符合新模式的协议要求。
4. 点击“检查能力”发起只读请求。主链检查失败、目标超出允许范围、确认网络不符或同一稳定高度的 BTC 哈希不同时，请返回修正或移除可选来源。可选来源未就绪、裁剪、能力不足或暂缺样本时，确认限制后可继续。确认仅接受现有观察结果，不修复节点或自动关闭服务。
5. 核对接入地址并保存。默认只新建 `~/.config/usdb-public/node-draft.json`，权限 `0600`，保留部署 ID、网络、现有站点入口、策略和原始配置。输出已存在时用 `--output` 选择新文件。退出后按 Ctrl+C 结束接入进程。草稿包含内网端点及可能的凭据文件路径，应留在受保护的运维目录。

启动参数 `--config` 指定源文件。未指定时依次选用默认运维配置、已核验的 `--state-dir` 部署配置、随包示例。若来源与已有部署身份不一致，须改用匹配的配置与状态目录。新站点沿用示例的回环入口。首次接入 Bitcoin Core 时由运营者在终端绑定专用账号文件与地址，页面不接受凭据、文件路径或新的 Core 地址。

```sh
usdb-explorer server connect --bitcoin-url http://127.0.0.1:8332 \
  --bitcoin-auth-file "$HOME/.config/usdb-public/bitcoin.auth" \
  --output "$HOME/.config/usdb-public/node-btc.json"
```

已有部署的 Core 账号可从源配置沿用。请按[最小方法集](../client/bitcoin.md)授权，确保采集用户与容器能够读取文件，勿使用钱包账户或管理口令。需要变更时同时指定这两个参数。

### 无界面的部署前检查

```sh
usdb-explorer server discover --config "$HOME/.config/usdb-public/node-draft.json"
```

输出 `usdb-explorer-node-discovery:v1` JSON，无端点、原始错误、交易 ID、Core 凭据和文件路径。`ready` 为当前启用项样本通过，`limited` 需阅读各项限制，两者退出 0。`blocked` 退出 1。配置文件无效时返回 `INVALID_CONFIG`。自动化应同时检查状态和要求的单项，不能仅靠退出码判断可选功能。未配置的能力不参与健康计算。

接入检查不会部署站点。新站可用 `server install --config <草稿>` 预览，已有站点用 `server upgrade --config <草稿>` 比较变更，详见[独立维护流程](server-lifecycle.md)。也可选择下列手动步骤。确认后按[安装手册](../handbook/README.md)使用 `prepare --config <草稿>`，或在已有部署的维护窗口中使用 `down` 和 `prepare --replace --config <草稿>`，再执行 `preflight`、`up`、`check`。先核对入口和数据目录。若将草稿作为新的运维配置，请在后续命令中继续明确指定，向导不会替换默认源文件。

### 体验演示

`usdb-explorer server demo` 的“节点连接”页面提供相同的操作步骤。演示只在页面内计算示例结果，不访问填写的地址或写入文件。选择“局部异常”可体验受限能力确认。

## 最小节点契约 v1

固定读取随包 [网络清单](../../explorer/networks/usdb-testnet-v1.json) 与 [RPC 契约](../../explorer/networks/usdb-testnet-v1.contract.json)。当前为 `usdb-testnet-v1`，锚定 Bitcoin 主网。未引入 USDBNode 管理 RPC、管理令牌或代码依赖。检查与公开 Gateway 能力分别验收。

| 组件 | 只读调用与校验 | 能得出的结论 |
|---|---|---|
| USDB | 复用 `preflight`。逐端核对 `eth_chainId`、`net_version`、创世哈希、`eth_syncing`，对齐参考链或读取端检查点，完成后复核 | 访问路径在所取样本一致。广播端只核对身份和检查点，不发送交易 |
| 历史状态 | `eth_getBalance`、`eth_getCode`、`eth_call`。显式指定高度或默认链头减 256，最低 0 | 样本高度可查询。仅创世标记 `genesis_only`，不推断全量归档 |
| tracing | 优先使用固定交易，否则最近 32 块中取样。验证规范链、回执、`debug_traceTransaction` 和 `debug_traceBlockByNumber` 的 `callTracer` 结果 | 没有交易仍检查方法可用性，标记 `pending_no_transaction_sample`。缺少 tracing 或历史状态则阻断 |
| USDB Indexer | `get_rpc_info` 要求服务名 `usdb-indexer`、API 1.0.0、与 Gateway 一致的经济视图和排序、分页上限至少 25、四项历史与经济能力、Bitcoin 主网及相同激活注册表。`get_readiness` 返回查询和共识就绪及同步高度 | 显示同步与稳定高度。服务版本或功能不符时单独提示 |
| Balance History | `get_network_type`、`get_readiness`、`get_block_commit(stable_height)`。检查主网、服务名、稳定高度、哈希、承诺和余额及历史下界 | 按稳定高度核验。仅提供保留边界，不认证任意地址历史 |
| Bitcoin Core | `getblockchaininfo`、`getblockhash`、`getblockheader`，检查主网创世、IBD、非零区块、头块一致性及规范链。启用 BTC 浏览时附加 `getindexinfo("txindex")` | 裁剪或交易索引受限时保留可用能力。仅锚点用途不要求 txindex |
| BTC 与 BH | 同时配置且具备可比较样本时，再取 `getblockhash(BH 稳定高度)` 对比已核验的 BTC 哈希 | 高度不同不直接判分叉。Core 尚未追上时提示等待，哈希冲突时先复核，不写草稿 |

同机仅支持 `http://127.0.0.1`、`http://[::1]`、`http://localhost`。外部来源仅允许 RFC 1918 和 IPv6 ULA，域名需要 HTTPS 且本次解析全部命中这些范围。外部 Core 和 BH 必须使用 HTTPS。禁止 URL 用户信息、查询串和片段。仅使用运营者授权的地址，直接连接固定的解析结果，保留原始 Host 和 TLS 证书验证，禁用环境代理与重定向。此限制仅覆盖新接入和探测命令，不重写旧站的运行时策略。实际部署后应从容器网络重新检查 DNS 与权限。

### 私网代理与历史余额

Blockscout 通过追踪入口回填历史余额。若 `trace_url` 与 `read_url` 分开，需在追踪入口允许 `eth_getBalance` 和客户端使用的 JSON-RPC 批量请求，逐项检查方法白名单。只给追踪方法放行会导致余额回填失败。两个入口共用时复用读取结果。分开时，预检按同一地址和历史高度比较两边的余额，拒绝权限不足、格式错误或不一致的结果。单次预检无法证明整个归档区间和所有批量请求可用。

## 验收边界

`python3 -B tests/test_server_connect.py` 使用独立回环样本验证主链、Indexer、BH、Core、配置隔离与认证。设置 `EXPLORER_CHROMIUM` 并使用安装 Playwright 的 Python 可覆盖桌面、手机宽度、失败后重试、能力限制确认与生成草稿。真实节点联调需分别记录链身份、历史与交易样本、各来源高度和容器内可达性。独立实验链与临时测试网分开记录，未通过清单核验的网络不得复用相同部署。

## 跨机私网验收

2027-01-01 UTC，使用正式 v0.2.17 工具包。三个角色分别为测试网源节点、运行隔离站点的实验链主机和作为访客的 OOD。既有站点仍使用原上游。此项验证站点连接远端节点，与管理 App 配对站点的授权分开。

| 检查 | 实测结果 |
| --- | --- |
| 错误网络 | 实验链 `202612294` 与测试网 `202610030` 的创世哈希不同。发现、安装预览均报告 `CHAIN_MISMATCH`，未创建部署或卷 |
| 接入向导 | 未登录返回 401。能力受限时须确认才能生成权限 0600 的草稿，拒绝覆盖已有文件 |
| 访问范围 | 源节点只对站点主机提供临时白名单代理，Indexer 仅开放身份与就绪查询。站点临时 HTTP 入口只允许 OOD。分别从 OOD 直连上游及从源节点访问访客入口，均被拒绝 |
| 能力 | 历史状态通过。自动窗口没有已上链交易，显示 limited。指定高度 154417 的真实交易后，回执、交易和整块 callTracer 通过，发现结果 ready。Indexer 同步与稳定高度均为 982635 |
| 访客 | 回环与配置入口的 RPC、索引 API、规范链均通过。OOD 在中断前后各核对首页、链 ID、概览、区块和水龙头状态，五项均为 HTTP 200。链头 489348 和 489362 的区块哈希分别与上游一致，水龙头关闭 |
| 断线与恢复 | 仅停临时上游代理，采集报告 `RPC_CONNECTION_REFUSED`、概览不可用，此时六个容器仍健康。恢复代理后下一轮自动恢复，六个容器均未重启 |

临时部署预算 6 GiB，使用独立卷，未启用水龙头、electrs 或可选的 Bitcoin Core、Balance History 接入。v0.2.17 预检通过后，曾观测到追踪代理拒绝历史余额请求（HTTP 403）。补齐该方法后观察到历史索引推进至 478771～489361，未等待全量回填。在同一隔离环境复测了待发布的预检改动，缺少该权限时在历史阶段报告 `RPC_AUTH`，恢复权限后通过。

验收后按安装清单卸载临时站点，清理三个卷、网络、两个临时监听和工作目录。两台主机原有节点、原站点的容器标识与启动时间未变，既有配对服务保持运行。
