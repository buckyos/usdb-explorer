# USDBExplorerServer 管理服务架构

[产品设计](explorer-server.md) · [API 契约](server-api.md) · [M6 计划](roadmap.md)

## M6.1 本机模式

```mermaid
flowchart LR
  A[站点管理员] -->|回环 HTTP + 临时口令| W[私有管理 Web / API]
  W -->|只读| S[本机快照 v1]
  C[定时或一次性采集] -->|原子替换| S
  C -->|现有 CLI| D[部署清单 / 容器状态 / 入口检查]
  C -->|只读 overview| G[Gateway]
  C -.->|已配置来源检查| E
  V[访客 / 个人 App] -->|公开入口| G
  G -->|既有数据接口| N[USDB / Indexer / Bitcoin / BH]
  G -.-> E[可选 Esplora]
```

- 采集器由能够运行现有 CLI 的运营者启动。采集前后核对部署，限制子命令、超时、结果字段和条数。水龙头和 Esplora 仅启用时分别调用 `faucet status --limit 5` 和 `esplora check --gateway-state-dir`。后者只校验所配置地址的网络和链头，不启动容器或建库。某个来源无数据时保留其他证据。周期由上次采集结束后起算，同一进程不重叠运行。每个快照只运行一个写入者。
- 网页进程只消费指定快照。部署时可通过专用用户只读挂载快照目录，保留原文件权限和 UID 映射。普通同用户运行提供进程职责分离，操作系统权限仍相同。网页不需要 Docker socket、节点 RPC 凭据、配置文件、写入权限或链上密钥。
- 两者均为按需运行的附加命令。`up` 不自动启用管理服务，服务退出不影响网站。管理路径不加入公开 Nginx、Gateway、个人 Worker 或 BuckyOS 域名路由。后续远程授权单独设计，禁止直接对外代理本机 API。

## M6.1d 接入进程

[节点接入向导与能力发现](server-connect.md)独立于现有采集器和快照 Web 服务。采用新端口、新口令和独立输出文件，不能访问站点管理操作。它只读已有源配置与部署清单，按需访问所选数据端点。绑定 Core 凭据由启动终端负责，提交草稿后沿用既有 CLI 的部署流程。检查结果不写入运行快照，避免把候选节点当成当前站点。

## 本地操作

在安装包里运行 `usdb-explorer`，源码树可用 `./explorer/usdb-explorer`。先试用独立演示，在浏览器打开 http://127.0.0.1:28042/ 。演示无需口令，只加载内置样本。先按 Ctrl+C 退出，再用同一端口启动真实服务。

```sh
usdb-explorer server demo
```

在目标站点运行一次采集，或持续更新。首次测试任选一条。完整检查会访问已配置的上游与本站，按实际负载选择周期。允许 30～86400 秒，两次采集之间超过 120 秒时控制台会提示快照过期。

```sh
usdb-explorer server collect
usdb-explorer server collect --interval 60
```

在另一个交互终端启动管理服务。浏览器使用启动终端显示的随机口令，刷新整个页面或退出后需重新输入。页面可见时每 30 秒刷新，右上角也可手动刷新，二者仅读取最新文件。停止服务即撤销本次口令，重新启动生成新口令。远程运维可通过 SSH 本地转发同一个端口，在自己的浏览器打开上述回环地址。

```sh
usdb-explorer server serve
```

- `collect --state-dir` 沿用站点目录，默认读取 CLI 的默认部署。`collect` 和 `serve` 的 `--snapshot` 默认为 `~/.local/state/usdb-explorer/server.json`。多实例应分别使用专用私有目录和 `--port`。不要将快照放在公开站点目录或打包进静态资源。
- 未准备先用 `usdb-explorer setup`、`prepare` 处理部署。显示过期或缺失时先检查采集进程、目录、时钟与最后更新时间。采集器拒绝覆盖不符合契约的文件。遇到旧格式或损坏文件时，核对原文件后改用新的专用快照路径，同时调整两个命令。诊断报告仅含快照字段，仍应按内部运维资料处理。
- 撤回仅需停止两条命令并按需移除专用快照。无需更改既有站点、节点或 Esplora 数据。本机阶段不包含服务常驻安装、远程配对、真实公网站点或 OOD 冷安装验收。

## 本地验收

- `python3 -B tests/test_server_console.py` 覆盖回环 RPC、临时部署、模拟 Compose、入口失败、来源身份、可选索引、领取字段过滤、快照时效、部署变更和管理 API 隔离。运行时设置 `EXPLORER_CHROMIUM` 指向 Chromium，使用已安装 Playwright 的 Python 可同时执行浏览器验收。设置 `EXPLORER_SCREENSHOTS` 保存概览、降级和手机宽度截图。
- `python3 -B tests/test_public_services.py` 校验解包后可在未准备的目录外采集，并核对网页资源与随包版本。另用临时包、伪终端和空部署路径实测两轮周期采集，重启管理进程后旧口令返回 401，新口令可用。
- 本阶段未验证真实容器负载、长期运行、站点公网可用性或 BuckyOS 授权。已知边界是探测耗时只能反映本次检查，来源配置不证明同步进度。采集快照和导出报告均为诊断用途，不能作为自动执行升级、恢复或资金操作的授权依据。
