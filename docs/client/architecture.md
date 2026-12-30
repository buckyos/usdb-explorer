# 双部署架构

[M0 评审](README.md) · [产品](product.md) · [双链浏览设计](dual-chain.md) · [接口](api.md) · [路线](delivery.md)

## 决策

在 `buckyos/usdb-explorer` 原仓库演进。自主实现一套 React + TypeScript + Vite 客户端，共用页面、样式、路由、精度处理、来源状态机和领域模型。继续使用现有 Explorer Gateway、Blockscout 后端与 USDB 特有接口。上游 Frontend 的构建和升级节奏与新客户端解耦。M0 采用无需编译的原型验证产品流程，模拟代码不进入正式产物。

```mermaid
flowchart LR
  subgraph site["公开网站"]
    web["共享客户端 · 访客"] -->|同源 GET| ingress["Explorer 入口"]
    web --> local["当前浏览器 · IndexedDB"]
    ingress --> gateway["Explorer Gateway"]
    legacy["现有 Blockscout 前端"] --> ingress
  end
  subgraph ood["BuckyOS · 单个 App"]
    app["共享客户端 · Desktop"] -->|同源查询、收藏与来源管理| worker["Python Worker"]
    worker -->|应用实例与用户| hub["verify-hub"]
    worker --> private["应用数据目录 · 所有者收藏与来源"]
  end
  worker -->|HTTPS 或指定内网 IP 的 HTTP 查询| ingress
  gateway --> indexed["Blockscout API 与索引库"]
  gateway --> usdb["USDB RPC 与私有 Indexer"]
  gateway --> stats["可选滚动统计 · 内存最多 120 块"]
  stats -->|串行核验| usdb
  gateway --> reverse["可选 SQLite 关联索引"]
  gateway --> browser["可选 Bitcoin v1 浏览接口"]
  browser --> core["私有 Bitcoin Core 只读入口"]
  reverse -.-> core
```

只有数据服务运营者需要维护链与索引。App 安装包包含本地页面和一个受限读取服务，不包含远端网页 iframe、链数据库或 USDBNode 管理服务。可在标准单容器模型验证，无需等待平台支持多容器。

## 仓库与构建边界

| 位置 | 归属 |
| --- | --- |
| `frontend/`、`gateway/`、`explorer/` | 已有 Blockscout 前端、公共网关与部署工具，保持现有默认值、命令、卷和镜像锁 |
| `docs/client/` | 当前产品基线、契约投影与离线原型，随源码评审 |
| `web/` | M1 新增共享界面、领域类型、网站与 App 读取适配器，分别注入受信任的宿主能力 |
| `worker/` | BuckyOS 入口、会话校验、固定读取操作、限额、权限隔离和 M3.4 私有收藏 |
| `frontend/Dockerfile`、`deploy/buckyos/` | 分别构建含可选预览的前端镜像及独立 App 的 PIKG 组装目录 |

两种入口从同一份锁定依赖和源版本构建，模式由构建或可信宿主决定，客户端 URL 参数不能切换鉴权策略。现有 [Blockscout 前端及 overlay](../../frontend/README.md) 保留上游固定版本与许可。新 UI 以公开契约和独立设计为输入，不搬运上游组件。复用仓库中的 USDB 原标志，发包时单列资产来源和第三方声明。构建和测试不得安装或导入相邻的 USDBNode、USDB、BuckyOS checkout。

## 网站请求

1. [M4 网站入口](m4.md)为可选的 `/explorer/`。静态资源限定在该路径下，保留原首页。浏览使用同源 `/api/usdb/v1/` 及 `/api/v2/`。仅在用户点击添加网络后，HTTPS 网站会读取 `/network.json`，并向同源 `/rpc` 发出链 ID 与创世块查询。
2. 新客户端用固定读取操作生成 URL。详情链接编码网络和对象，不含 API origin。仅精确匹配预览首页和静态资源，页面路由在哈希片段中，API 错误原样保留。现有 `/rpc`、`/network.json`、静态标志、钱包链接、`/usdb/*` 与 Blockscout 深链保持可用。
3. 只有关键页面、原链接兼容、负载和回滚演练通过后才考虑切换网站默认入口。回退只撤销新入口路由或恢复上一份静态资源，禁止触发链重建、重签名或索引迁移。

## BuckyOS 请求

1. 参考 USDBNode 标准 Python 脚本 Worker 的交付模式。安装时提供本地静态资源及受控网络目录。启动、停止、升级或移除只影响 Explorer App。服务失联时仍可打开本地错误页。
2. Worker 校验预期 Host、运行时 Zone、应用 DID、完整实例 ID 及当前会话。通过平台 verify-hub 确认访问主体，直连端口同样校验，不信任浏览器自报身份。M2 先验证实例所有者登录，拒绝未授权主体。登录与续期使用平台能力，失败时停止请求、撤下内容，禁止回落到公开访问。Desktop 嵌入需单测允许的父页面和会话传递。
3. Worker 对远端只实现[读取操作表](api.md)。链上查询只能传来源 ID 与受限操作参数。内置来源与所有者保存的来源按 ID 合并。只有独立的[来源管理](networks.md#app-自主数据源)接口接受源站地址，禁止指定上游方法、任意路径、RPC 或透传报头。公网 IP 与所有域名强制 HTTPS，域名的全部解析结果须为可接受的公网 IP。仅显式配置的私网与回环 IP 允许 HTTP，直接连接数值地址。禁用重定向与环境代理。
4. 每次请求从零构造最小报头，绝不外传平台 Cookie、会话、用户标识、收藏、来源页或授权。只返回白名单 JSON 数据和受控错误，忽略上游 Cookie、重定向和可执行内容。限制响应体、并发、速率和耗时，日志只记录操作类型、来源 ID、状态和耗时。查询地址或哈希对提供数据的服务仍然可见。
5. App 无需 USDBNode 邀请、节点授权、机密、Docker socket 或管理端口。远端查询始终只读。M3.4 的[个人收藏](m2.md#个人收藏)与 M5.3 的[自主来源](networks.md#app-自主数据源)使用各自的 Worker 本地接口，要求同源与请求防伪检查。按 Zone、App 实例、所有者和网络身份分区，不持久化查询历史。

[统计与趋势](trends.md)与双链关联索引可以分别开启。采样只在远端 Gateway 进行。App 与网站只读取同一份受限数据，每次切换窗口或指标都在当前样本内完成。区块检查点失效时停止展示旧窗口。

## 一致性与故障

- 客户端用同一个领域读取接口访问网站和 App。先核验网络，再查列表。网站适配器直接调用现有接口，Worker 对其上游执行同等或更严格的检查。前端复用同一结果解析器。
- 每个查询周期固定网络身份、[来源 ID](networks.md) 和取消信号。App 另核验当前会话。Worker 按来源独立维护身份检查、链头和锁。来源、网络或用户变化立即中止旧请求，清除旧页游标与缓存，迟到的响应一律丢弃。区块数据绑定哈希，矿工证绑定完整历史状态，不能把两个来源的页面拼成同一快照。
- 仅在前台刷新，轻量查询采用约 15 秒轮询。上轮未完成时不重叠。概览后并行读取首屏两组列表。概览与列表采样不一致时，每轮最多补查一次概览。详情见 [M5 索引分级和采样规则](m5.md)。单块经济与历史证只在进入锚点页或手动重查时读取。页面转入后台后撤下锚点结果，回到前台由用户重新核对。退避、手动重试和重验规则见[接口契约](api.md)。不依赖当前未开放的 `/socket`。
- M1 不做离线链数据持久化。遵守 `Cache-Control: no-store`，静态资源按内容版本独立缓存。离线可展示本地页面与诊断，不保证链数据可用。只有一个公共来源时，网站与 App 有相同的数据可用性风险。备用源须独立验收身份、能力和健康度。

## 发布和回退

网站资源与 PIKG 独立发布，保留各自的版本、来源目录版本、最小契约、源码修订和产物摘要。兼容区间内允许任一入口独立升级。未知 schema 或来源身份变更时停止受影响查询并提示升级。PIKG 回退不得混用不同版本的私有数据格式，持久化前先设计兼容读取与回退测试。M0 没有创建新运行目录、配置项、监听端口或发布任务。
