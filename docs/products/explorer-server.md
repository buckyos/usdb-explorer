# USDBExplorerServer 产品设计

[四产品边界](README.md) · [开发与验收计划](roadmap.md) · [可选索引运维](esplora.md)

## 使用场景

运营者可以只提供内网查询、发布完整公共站点，或把同一个站点交给其他 OOD 上的 Explorer 使用。保留现有 Linux CLI、独立版本和配置文件。后续 Server App 为同一套部署逻辑提供私有管理界面。个人 App 与管理界面独立安装，网站访客无需注册。

| 管理界面 | 运营者需要完成的操作 |
|---|---|
| 接入节点 | 选择本机或远程私有上游，核对网络、创世、区块锚点和历史样本，说明缺少的权限与可用范围 |
| 站点 | 选择内网或域名，预览公开页面，展示 HTTPS、反代、访问地址、可信代理与入口自检 |
| 数据服务 | 分开展示节点链头、可查询高度、追赶速度、索引磁盘及失败原因。独立开关矿工证查询、地址历史、UTXO、内存池和测试网水龙头 |
| 发布与维护 | 展示生效配置与待应用差异、预算预检、停机范围、升级和回退顺序。管理界面只接受获授权的操作 |
| 诊断 | 分开检查上游、本站、访客路径和个人 Worker，导出脱敏报告。不能用回环通过代替公网验收 |

## 进程、数据与失效范围

- 主服务沿用 Nginx、Gateway、Blockscout 前后端、PostgreSQL 和 Redis。展示与查询不应拥有节点管理权。归档查询需具备历史状态和 tracing 能力，既有裁剪节点可能需要重新同步。逐项核验，不能通过安装 Server 自动补全。
- Gateway 通过已有协议读取 USDB 数据，直接调用可选 Esplora HTTP。可接已有实例或同机独立部署 Blockstream electrs。索引有自己的配置、卷、CPU、内存和磁盘预算。未安装时功能隐藏或解释，追赶或断线时保留其他查询，恢复后重新取快照。详见[地址页契约](../client/bitcoin-addresses.md)。
- 公共 RPC 与只读 API 分开限流和审计。`/rpc` 的发送能力保留现行白名单边界，不转发任意方法。水龙头仅测试网按需启用，密钥和额度独立。所有管理、充值和手动转账接口只对运营者开放。
- 不托管个人收藏、Wallet 私钥、Ord 钱包或通用 Bitcoin RPC。公开页面无权访问私有 Worker。官方站点和自建站点走相同 API，能力与当前高度以选中数据源为准。

## 接入与域名演进

1. **Linux / OOD 同机过渡**　让独立 Server 沿用 `ingress.mode=external` 和 `client_preview=true`，前端、Gateway、水龙头上游仅回环可达（默认 28080、28081、28083）。专用 Nginx 在独立地址终止 TLS，复用现有路由与限流。与 OOD 共用 443 时须先确定唯一监听者及按域名分流方式。禁止两个入口抢占同一监听地址。
2. **BuckyOS 原生托管目标**　参考[企业部署](https://github.com/buckyos/buckyos/blob/main/sdk/zh_CN/enterprise/deploy.md)。公网 DNS 直接指向 OOD 入口，路由器开放 TCP 443，按域名分流至本地服务，不依赖外部中转。若使用本机 cyfs-gateway，只给指定站点开放匿名路由，保留 Zone 和 SSO 所需路径。先在隔离域名验证代理链、客户端 IP、证书续期与匿名访问。管理 Zone 可另用 `usdb-infra.buckyos.org`。多容器生命周期跟踪 [BuckyOS #981](https://github.com/buckyos/buckyos/issues/981)，未验收前保留独立 Linux 部署。
3. **兼容切换**　沿用 `/network.json`、`/api/usdb/v1/`、`/api/v2/`、`/rpc` 与可选 `/usdb/faucet`。以 `/explorer/` 为新版入口，保留 `/usdb` 与原有详情链接。仅在新旧入口、静态资源和外部客户端通过后调整首页。旧客户端仍可使用原域名与接口，切换失败可退回旧入口。

公网开放前验收 DNS、IPv4/IPv6、Host、TLS SNI、证书链、来源限流和跨域策略。禁用不可信代理头，压测地址扫描对预算的影响。域名、默认网络和镜像资格需单独审批，文档中的候选地址不写入发布配置。
