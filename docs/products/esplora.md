# M5.7.5 · Esplora 独立运维与验收

[四产品分工](README.md) · [Server 设计](explorer-server.md) · [地址查询与开关](../client/bitcoin-addresses.md#运维启用)

**默认关闭。** 不需要地址活动时无需安装。已有 Esplora HTTP 服务走路径 A。同机自建走路径 B，准备好后再做 A。主站 `up`、`down`、`check` 都不会启停或等待该索引。所有 `esplora` 子命令在 Server 所在的 Linux 机器运行。使用独立 Compose 项目，不修改 Node、Core 或 USDB Indexer。

## A · 连接并验证现有服务

在主站配置的 `bitcoin_addresses` 下合并以下字段。示例仅开启 UTXO。保留其他已配置来源，未显式填写的三个开关默认开启。

```json
{
  "esplora": {
    "url": "http://127.0.0.1:3001",
    "transactions": false,
    "utxos": true,
    "mempool": false
  }
}
```

本机节点模式只允许回环 HTTP，外部模式使用可信 HTTPS 根或 `/api`。主站现有部署按 `down`、`prepare --replace`、`preflight`、`up`、`check` 顺序应用。只做来源核对可直接运行下面命令，不需要 Docker 或 Core 凭据。

```bash
gateway="$HOME/.config/usdb-public/default"
usdb-explorer esplora status --gateway-state-dir "$gateway"
usdb-explorer esplora check --gateway-state-dir "$gateway"
usdb-explorer esplora measure --gateway-state-dir "$gateway" --phase steady --samples 12 --interval 5
```

这里读取已准备的 Gateway 配置，直接连接其上游。`DISABLED` 表示该来源未配置。`CONFIGURED` 列出选项。`check` 核对主网创世、非零高度及链头自洽，拒绝重定向，不向上游发送地址。无法证明与独立 Core 同步，也不经过 Gateway 的私有中继。最终须再做下方的地址实测。

## B · 新建本机服务

### 镜像与前置条件

使用经过审查的 [Blockstream electrs new-index 源码版本](https://github.com/Blockstream/electrs/tree/251e99dbc49be93ca61fbc2541d7219374a3cf80)，需提供 `/usr/local/bin/electrs` 与 [Esplora HTTP API](https://github.com/Blockstream/esplora/blob/master/API.md)。仅支持 Electrum TCP 的镜像无法替代。仓库提供[独立 Dockerfile](../../deploy/esplora/Dockerfile)。官方主站发布物未捆绑、扫描或批准该可选镜像。下面是构建模板，需在受信构建环境自行指定已审查的 Rust Bookworm、Debian Bookworm slim 基础镜像（含完整 sha256）和目标仓库。构建后的镜像需独立扫描、验证来源与许可并取得仓库 digest。

```bash
docker build --build-arg RUST_IMAGE="$RUST_IMAGE" --build-arg RUNTIME_IMAGE="$RUNTIME_IMAGE" \
  -t "$ELECTRS_IMAGE" deploy/esplora
```

- 本机 Linux rootful Docker Engine 和 Compose，使用非 root 运维用户。容器沿用该用户 UID/GID，以 host 网络访问本机 Core，服务和指标只监听 IPv4 回环。镜像可以访问主机回环服务，不能使用来源未知的镜像。请勿映射 3001、4224、Core RPC 或 Electrum TCP 到公网。
- Bitcoin 主网 Core 必须已完成同步、未裁剪、区块与头高度一致、`getchainstates` 仅一个已验证状态。选择 `--jsonrpc-import` 从 RPC 读取历史，不挂载节点数据目录，无需为此单独变更 txindex。不要为省资源改动其他消费者依赖的节点配置。
- 为索引单独提供受限的 Core RPC 账户。凭据文件由当前运维用户拥有，权限 0600，内容为单行 `用户名:密码`，无结尾换行。使用稳定的绝对路径，只读挂载到 `/auth/.cookie`。不要复用管理员账户或轮换的节点 cookie。预检读取 `getblockchaininfo`、`getblockhash`、`getchainstates`。索引进程还需要[该版 daemon](https://github.com/Blockstream/electrs/blob/251e99dbc49be93ca61fbc2541d7219374a3cf80/src/daemon.rs) 的握手、网络、区块、交易、内存池和费率等读取权限。按版本验证 `uptime`、`getnetworkinfo`、`getbestblockhash`、`getblockheader`、`getblock`、`getrawtransaction`、`getrawmempool`、`estimatesmartfee` 等。禁止钱包、管理、写入和广播权限。预检通过无法保证全部运行时授权齐全。
- 建议独立文件系统或配额，与 Core、BH、归档及 PostgreSQL 隔离。预算应覆盖历史索引、压实峰值、未来增长与保留空间。`min_free_gib` 只做启动门槛和观测告警，不是配额或容量估算。务必另设持续监控，余量不足及时停用。CPU、内存和 I/O 需给核心节点留足余量，容器内存检查不包含宿主机原生进程。

### 准备与启动

默认配置 `~/.config/usdb-public/esplora.json`。下面数值仅示例，须替换镜像、认证路径和资源预算，端口需互不冲突。

```json
{
  "image": "registry.example.org/usdb/electrs@sha256:<实际的64位十六进制摘要>",
  "url": "http://127.0.0.1:3001",
  "metrics_url": "http://127.0.0.1:4224",
  "bitcoin_url": "http://127.0.0.1:8332",
  "auth_file": "/home/usdb/.config/usdb-public/electrs.auth",
  "memory_gib": 8,
  "cpus": 2,
  "min_free_gib": 500
}
```

```bash
index=/mnt/explorer-data/usdb-esplora
usdb-explorer esplora prepare --state-dir "$index"
usdb-explorer esplora up --state-dir "$index"
usdb-explorer esplora status --state-dir "$index"
usdb-explorer esplora check --state-dir "$index"
```

选定已挂载的磁盘及其下尚不存在的专用子目录。省略 `--state-dir` 时默认写入 `~/.config/usdb-public/esplora`，注意该盘容量。`runtime/` 保存配置、Compose 和校验清单，`index/` 保存独立索引。`prepare` 不启动服务。`up` 检查 Docker 内存预算和 Core 状态，`START_REQUESTED` 只表示已提交启动。容器不自动重启，机器重启或故障后检查资源再执行 `esplora up`。

`status` 读取容器状态、磁盘分配和回环指标。索引初建期间 HTTP 地址服务可能仍未开放，按 [electrs 的进度指标](https://github.com/Blockstream/electrs/blob/251e99dbc49be93ca61fbc2541d7219374a3cf80/src/new_index/schema.rs) 观察 `initial_sync_height`、`initial_sync_progress_pct` 及进程内存。指标缺失时不推断进度。`check` 核对索引与 Core 同高度哈希，追赶期间显示 `CATCHING_UP`，同高不一致为 `CORE_BLOCK_MISMATCH`。遇到 `TIP_CHANGED` 稍后复核。旧分支清理异常时检查 `STALE_CLEANUP_PENDING`。确认通过后按 A 绑定主站。主站使用固定的内存预留时需计入新容器，或检查 `other_services_memory_gib=auto` 的实际结果。

## 采样与实机记录

```bash
usdb-explorer esplora measure --state-dir "$index" --phase bootstrap --samples 60 --interval 60
usdb-explorer esplora measure --state-dir "$index" --phase catchup --samples 20 --interval 15
usdb-explorer esplora measure --state-dir "$index" --phase reorg --samples 20 --interval 15
usdb-explorer esplora measure --state-dir "$index" --phase steady --samples 30 --interval 10
```

在各相应阶段分别运行，保存 stdout JSON。`--phase` 是操作者标签，不触发重组、断网或强制重建。每组 2–1440 次，两次探测间等待 1–3600 秒。`first_ok_ms` 从本轮开始计时，`failures` 保留未通过次数，`probe_p95_ms` 只统计成功的链头探测。`previous_blocks_replaced` 只计入相邻可读快照中旧高度换哈希，不能单独证明真实重组，降高另记 `height_regressed`。托管模式记录首末 `du` 分配量差 `growth_bytes`、文件系统余量、采样 RSS 峰值与每次高度差。采样不可用时缺字段，不折算为零。`measure` 和 `check` 按最后一次检查结果及采样期间磁盘阈值返回退出码。恢复后可返回 0，验收还需核对中途失败。

另外在代码仓库运行下列端到端只读测试。只使用允许发送给目标服务的公开样本。会经 Gateway 和实际配置的 Esplora 查询地址。每项已声明能力逐次校验首页响应，间隔至少一秒，每项 1–100 次，输出成功查询的 P95 与最大耗时。失败则测试中止，保留失败结果并另跑一轮。

```bash
EXPLORER_LIVE_ORIGIN='https://explorer.example.test' \
EXPLORER_LIVE_BTC_ADDRESS='<公开主网地址>' \
EXPLORER_LIVE_ACTIVITY_SAMPLES=20 \
python3 -B tests/test_client_live.py LiveBitcoinAddress -v
```

## 停用、升级和回退

1. 故障演练在隔离测试环境中仅运行 `usdb-explorer esplora down --state-dir "$index"`，检查主站与 Node 保持运行。期间应只有地址活动不可用。执行 `esplora up`、`esplora check`，待追平后在原窗口重新查询。
2. 更换凭据或资源时先 `esplora down`，修改源文件，再用相同目录 `esplora prepare --replace` 和 `esplora up`。保留旧 `runtime.backup-*` 与整个索引。跨 electrs 版本需先核对数据库格式，不兼容时另建目录并切换来源，禁止直接降级打开新版数据。
3. 移除功能或回退旧 CLI 时先在主站删除 `bitcoin_addresses.esplora` 并按 A 重新应用。更早版本可能需要移除整个 `bitcoin_addresses`。用支持此功能的 CLI 单独停止自建索引，保留原目录再切换版本。外部已有服务不由本工具停用。无删卷命令，禁止对共享节点执行清理。

| 验收项 | 本地证据 | 实机待补 |
|---|---|---|
| 禁用、仅 UTXO、三项、故障与恢复 | 临时 HTTP、实际 Nginx、Worker 与 Chromium 的双入口测试 | 真实站点、独立 Worker、OOD 桌面与独立窗口 |
| 独立安装、锁定、重配和停止 | Compose 配置解析、模拟 Docker 调用与目录留存测试 | 构建审查镜像、真实启动、升级和旧版本回退，核对核心卷 |
| 初建、追赶、旧高度换块 | 模拟 Core 和 electrs，检查进度、余量、磁盘增量与故障计数 | 真正 BTC 主网索引资源曲线、可核验重组证据及追赶耗时 |
| 查询与隔离 | 模拟 UTXO 网关延时、地址契约和主站回归 | 真实样本完整度、限流与耗时、USDB 节点同步及资源对照 |

每次记录 Server / App / Core / electrs 版本、镜像摘要、宿主资源、网络和区块身份、开关、起止 UTC 时间、采样报告和恢复结果。报告中不包含凭据、完整地址列表或私有配置。
