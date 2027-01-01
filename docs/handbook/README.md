# USDB Explorer 用户与运维手册

普通使用者从网络运维方取得浏览器地址即可使用，不需要安装节点或 Docker。
部署人员使用发布包中的 `usdb-explorer` 管理浏览器、公共 RPC 网关和可选内置 Nginx。

| 目标 | 阅读入口 |
| --- | --- |
| 安装、升级、查看差异、备份、恢复与卸载 | [Server 独立维护](../products/server-lifecycle.md) |
| 用 BuckyOS 所有者身份查看已有站点、审批和撤权 | [Server App 配对](../products/server-pairing.md) |
| 让配对服务在退出 SSH 后继续运行、升级或停用 | [站点配对服务常驻运行](../products/server-pair-service.md) |
| 部署前检查节点、生成私有配置草稿 | [节点接入向导与能力发现](../products/server-connect.md) |
| 运行 Server 本机只读控制台、采集诊断或体验演示 | [私有管理服务](../products/server-architecture.md) |
| 安装后交互配置节点连接、Nginx 与水龙头，或修改已有配置 | [交互式 setup](setup.md) |
| 查看网络概览、查询矿工证、接入 BTC 索引器 | [USDB 专页](usdb-pages.md) |
| 安装或接入可选 Esplora 地址索引，选择 Light / Full 和设置磁盘保护 | [Esplora 运维](../products/esplora.md) |
| 核验区块奖励、手续费分账与历史矿工证 | [区块经济明细与验收](block-economics.md) |
| 领取测试币、启用水龙头、矿工补款与恢复 | [测试网水龙头](faucet.md) |
| 查区块、交易、地址，理解空链和数据延迟 | [使用浏览器](using-explorer.md) |
| 安装 Explorer、连接同机节点、配置局域网或公网入口 | [安装与接入](installation.md) |
| 将废弃的 testnet-v0 Explorer 重置为 testnet-v1 | [网络重置部署](network-reset.md) |
| 理解 local-node/bundled、外部 Nginx、端口映射、域名和 HTTPS | [部署模式与访问地址](networking.md) |
| 使用已有域名证书将 HTTP 迁移到 HTTPS，验证入口并续期 | [内置 Nginx HTTPS 操作指南](https.md) |
| 判断预检结果、检查服务、升级和备份 | [日常运维](operations.md) |
| 查看工具版本、已准备部署版本及容器状态，排查升级未应用 | [版本与状态诊断](operations.md#日常观察) |
| 预检失败、check 超时、页面空白或数据不更新 | [故障排查](troubleshooting.md) |

## 版本与验证范围

本手册由 Explorer 仓库维护，跟随 Explorer `vX.Y.Z` 发版；节点的 `rN` 版本独立维护。
本次对照已发布 **v0.2.4**，并描述本分支尚未发布的检查输出改进：

| 功能 | 版本范围 |
| --- | --- |
| testnet-v1 网络契约、默认配置与钱包 chain ID | 本分支新增，需包含此更新的 release；旧 v0 部署需重置 |
| 同机部署、内置 Nginx、`configure --local-node` | v0.2.3 起 |
| 可重复运行的 `setup`：连接、HTTP/HTTPS 入口与水龙头配置 | 本分支新增，需后续 release |
| 默认 `check` 对比上游、本机、LAN 和公布入口，分别报告结果 | v0.2.7 之后新增，需包含此改动的 release |
| 首节点 genesis 阶段启动、`--auto-samples` | v0.2.4 起 |
| USDB 网络概览、矿工证列表与历史查询 | 本分支新增，需后续 release |
| USDB 区块经济明细、逐块重放核验 | 本分支新增；需同时升级 USDB-chain 与 Explorer |
| 可选水龙头、持久额度与矿工账户一次性补款 | 本分支新增，需后续 release；默认关闭 |
| 人类可读的 preflight/check 结果、`--json`、`check --url` | 本分支新增；安装包含此变更的后续 release 后使用 |

运行 `usdb-explorer preflight --help`、`usdb-explorer check --help` 核对已安装命令。
v0.2.4 默认输出 JSON，尚无后两种参数；旧版排错可使用本手册中的 curl 方法。
本次 v0.2.4 现场验证覆盖 genesis 上游、本机 HTTP 页面和区块/交易 API；不代表完成公网访问、
有交易链上的全历史回放、重组恢复、钱包广播或主网验收。

## 项目与文档边界

Explorer 负责浏览器、公共网关及其数据库。USDB 节点负责同步、挖矿、archive 和私有 tracing。
两者可在同一台服务器部署，但安装、升级、停止和版本选择是独立的。

- 节点安装和维护见 [USDB handbook](https://github.com/buckyos/usdb/blob/master/doc/handbook/README.md)。
- 上游查询模式见 [archive 与私有 tracing](https://github.com/buckyos/usdb/blob/master/doc/publish/usdb-node-query-mode.md)。
- 完整参数、外部 Nginx、TLS 和部署文件参考见 [部署参考](../../explorer/README.md)。
- 构建、tag 和 Publish 见 [发布与迁移](../release-and-migration.md)。

本目录是 Explorer 用户和运维操作的主要文档；USDB handbook 提供入口和节点侧准备说明，
不复制一套 Explorer 安装命令。查历史版本时使用对应 release tag 下的手册。

所有命令使用原安装账号执行。`usdb-public` 是兼容命令，默认目录仍使用 `usdb-public` 名称，
不要为了更名迁移或删除现有配置、凭据和数据库卷。
