# USDB 四产品协作基线

这份文档可独立转发给 USDB、USDB Node、Explorer 与钱包开发者。[私有管理服务](server-architecture.md)和[访客子域](server-visitor-live.md)已完成主流程联调。下一轮建议并行推进 [Bitcoin 浏览和 r32 节点解耦](r32-bitcoin-and-ord.md)。完整 BTC 地址索引和独立域名各自排期。下表区分已有实现与拟交付边界，产品拆分不要求同时迁移仓库、安装入口或现网服务。

| 产品 | 面向谁，解决什么问题 | 归属和现状 | 不可引入的依赖 |
|---|---|---|---|
| USDB Node | 节点所有者部署、同步、监控和管理节点，按需挖矿 | `buckyos/usdb` 提供节点与 Linux 部署，`buckyos/usdb-node` 提供私有管理控制台。保留独立安装与原生 App 两条路径 | 节点启动、共识、出块和基础同步不应等待站点、Esplora 或钱包 |
| [USDB Explorer Server](explorer-server.md) | 运营者自建数据源、网站、受限 RPC，可选水龙头和 BTC 地址索引 | `buckyos/usdb-explorer` Linux 服务独立运行，已有本机只读控制台、[接入向导](server-connect.md)和[独立维护](server-lifecycle.md)，可通过[独立 BuckyOS Server App](server-pairing.md)配对只读查看 | 无需用户安装个人浏览器或钱包。可选索引故障不得拖垮主服务 |
| USDB Explorer | 访客或个人浏览双链、搜索、收藏、比较和分享 | 同仓共享界面。网站由 Server 托管，也可经独立 OOD 访客应用提供只读入口，个人 App 经私有 Worker 读选定数据源，现有私包仍有身份限制 | 不要求本机部署节点或索引，不连 Core、管理口、Esplora 或 Ord，不持有签名权 |
| [USDB Wallet](wallet.md) | 持有人管理 BTC 和 USDB 账户、铸造及跟踪矿工证 | 拟独立交付，先复用现有钱包连接与铸造草稿经验。可选私有 Ord 归 Wallet 管理 | 无需运行公开网站，不向 Server/Node 管理端上传助记词、私钥或提供通用签名接口 |

## 运行时依赖

箭头从调用方指向提供方。虚线表示可选。部署在同一 OOD 也要分开身份、权限、状态目录和升级周期。

```mermaid
flowchart TD
  Web[网站访客] --> S[Explorer Server 公开入口]
  Web -.-> Guest[OOD 访客网站]
  Guest --> S
  App[Explorer 个人 App] --> Worker[私有 Worker]
  Worker --> S
  Worker -.->|其他 Zone| Guest
  S --> GW[Gateway / Blockscout]
  GW --> Chain[USDB Chain 私网 RPC]
  GW -.-> Index[USDB Indexer 只读查询]
  GW -.-> BTC[Bitcoin Core 受限读取]
  GW -.-> BH
  GW -.-> E[Server 可选 Esplora]
  E --> BTC
  Admin[Server 私有控制台] --> Snap[本机只读快照]
  Collector[Server 采集器] --> Snap
  Collector --> S
  Node[USDB Node 私有控制台] --> N[节点管理服务]
  N --> Chain
  N --> Index
  N --> BTC
  Index --> BH[Balance History]
  BH --> BTC
  Wallet[USDB Wallet] -.-> S
  Wallet -.-> P[自有节点授权接口]
  P --> Index
  P --> Chain
  Wallet -.-> O[Wallet 可选 Ord]
  O --> BTC
  Wallet --> Signer[用户确认与外部签名钱包]
```

图中表示能力归属，不要求今天已开放跨容器端口。链事实由节点产生，Server 负责查询、缓存与公开策略，App 负责个人体验，Wallet 负责交易意图、确认和签名交互。Esplora 只补地址活动。Ord 只补铭文和聪的定位及钱包所需索引。两者不能互相作为矿工证有效性的依据。

## 给各开发会话的接口约定

1. **Node → Server**　保留独立配置归档状态、历史交易及 tracing 的能力。新节点在首次同步前选择，旧节点先检查历史覆盖。删除一键安装中的捆绑步骤时仍要提供“作为浏览器数据源”的能力说明。Server 用私网服务身份分开获取 Chain、Bitcoin 与 USDB 只读数据，拒绝复用管理令牌或裸露节点管理 RPC。未提供的能力单独降级。
2. **Server → Explorer**　保持同源 `/api/usdb/v1/` 和 `/api/v2/` 兼容，沿用能力发现、可用高度和结果限制。个人 App 不需要知道后端索引实现。网络按链 ID、创世哈希、Bitcoin 网络及适用的协议版本共同校验。重置时新建网络配置，缓存、收藏、游标和分享链接不得静默串链。
3. **Node / Server → Wallet**　先定义版本化的铸造规则、锚点快照、来源核验和交易提交边界。公开读接口与授权提交分开。链上成功与矿工证有效分别确认。不得把管理控制台的私有执行接口接到公开网关。
4. **部署与发布**　四个产品各自声明支持的契约范围。只共享版本化接口、测试向量与视觉规范，不从相邻仓库读取源码构建。节点只负责自己的 Core、BH、Indexer、Chain 和挖矿数据。Server 管理站点、Blockscout 及可选 Esplora 的数据。Wallet 管理钱包私有状态与可选 Ord。卸载默认停服务并保留数据，迁移同一卷只能有一个写入方。

## 安装组合与站点

| 需求 | 安装组合 |
|---|---|
| 直接访问或个人收藏 | 网站零安装，或安装 Explorer 选择远程数据源 |
| 独立节点 / 矿工 | Node 即可。同步与管理不依赖其他三个产品 |
| 自建网站 / 官方数据源 | Server 接入符合能力要求的 Node，可跨机器。按需启用 Esplora |
| 使用钱包 | Wallet 加受信数据源和外部钱包。高级用户可授权自己的 Node，并自建 Ord |

当前访客站使用现有 Zone 子域的根路径 `/`，数据源填无路径的 HTTPS origin。[独立域名方案与管理员确认单](visitor-domains.md)暂缓实施。`https://usdb-testnet.buckyos.org` 为候选主域名，原规划的 `/explorer/` 兼容路径和 `testnet.buckyos.org` 别名尚未验收，API 不依赖跳转。测试链 `usdb-testnet-v1`（202610030）锚定 **Bitcoin 主网**，测试铸造也可能消耗真实 BTC。独立实验链不得冒充测试网。主网须另发网络配置和独立域名。

## 协作跟踪

| 责任方 | 近期决策或工作 | 关闭依据 |
|---|---|---|
| Node / 部署工具 | 确认归档、tracing、txindex、历史块保留及服务授权，解开旧 Ord 对资源阶段的影响 | 无站点、无 Ord 冷启动持续同步；消费者断开时仍能独立运维 |
| Explorer Server | 已验证[站点与 OOD 配对](server-pairing.md#验收记录)、[常驻服务](server-pair-service.md#2027-01-01-常驻服务实机验收)、[整站升级与九项探针](server-observations.md#实测范围)和[跨机私网接入](server-connect.md#跨机私网验收)。数据库恢复、整机重启和可选索引待验。[独立访客网站](server-visitor-live.md)已通过现有 Zone 的公网 HTTPS 验收。独立域名与整站原生托管待验 | [运维验收](esplora.md)与[里程碑](roadmap.md)中的实测记录 |
| Explorer | 新旧站点共存，个人 App 通用分发 | 无本机节点也能访问，两种入口故障提示一致 |
| Wallet / 协议 | W0 冻结证据和签名边界，W1 只读原型 | 不依赖生产授权的测试向量与回归结果 |

跨产品变动先更新本表与相应契约，再由各自仓库实现和验收。每次记录版本、网络身份、开关组合、证据与未通过项。
