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

先确认使用 [Blockstream electrs new-index](https://github.com/Blockstream/electrs/tree/251e99dbc49be93ca61fbc2541d7219374a3cf80) 的 [Esplora HTTP API](https://github.com/Blockstream/esplora/blob/master/API.md)。只需要索引后端，无需安装 Esplora Web 或 USDBNode。仅支持 Electrum TCP 的服务不能直接使用。

| `image` 配置 | `esplora install` 行为 |
|---|---|
| `"build"` | 使用发布包内的 [Dockerfile](../../explorer/assets/Dockerfile.electrs)，通过 Buildx 在本机构建并加载 Linux amd64 镜像。固定 Rust、Debian 基础镜像摘要和 electrs 源码提交，Cargo 使用 `--locked`。构建上下文仅含 Dockerfile |
| `"registry.example.org/usdb/electrs@sha256:…"` | 拉取指定的完整仓库摘要并核对。要求镜像兼容 `/usr/local/bin/electrs`、`/bin/sh`、`stat -f -c '%a %S'`、`timeout -k` 和 `sleep`，支持非 root 用户运行 |
| `"sha256:…"` | 复用本机已构建的完整镜像 ID。检查 ID、源码标签与版本。只在本机使用，不能当成仓库摘要分发 |

构建时需要网络和 Docker 存储空间，最长等待两小时。构建和拉取均不会推送镜像。构建结果以本机 ID 写入 `runtime/config.json` 与 Compose，禁止自动拉取同名镜像，运维源配置保持原样。`up` 再次核对本机 ID 和来源标签。标签用于核对误配，不提供签名保证。基础镜像和源码已固定，系统包下载仍依赖构建时的软件源。正式站点需独立审查和扫描，主站镜像报告未覆盖可选 electrs。

- 本机 Linux rootful Docker Engine 和 Compose，使用非 root 运维用户。容器沿用该用户 UID/GID，以 host 网络访问本机 Core，服务和指标只监听 IPv4 回环。镜像可以访问主机回环服务，不能使用来源未知的镜像。请勿映射 3001、4224、Core RPC 或 Electrum TCP 到公网。
- Bitcoin 主网 Core 必须已完成同步、未裁剪、区块与头高度一致、`getchainstates` 仅一个已验证状态。选择 `--jsonrpc-import` 从 RPC 读取历史，不挂载节点数据目录，无需为此单独变更 txindex。不要为省资源改动其他消费者依赖的节点配置。
- 为索引单独提供受限的 Core RPC 账户。凭据文件由当前运维用户拥有，权限 0600，内容为单行 `用户名:密码`，无结尾换行。使用稳定的绝对路径，只读挂载到 `/auth/.cookie`。不要复用管理员账户或轮换的节点 cookie。预检读取 `getblockchaininfo`、`getblockhash`、`getchainstates`。索引进程还需要[该版 daemon](https://github.com/Blockstream/electrs/blob/251e99dbc49be93ca61fbc2541d7219374a3cf80/src/daemon.rs) 的握手、网络、区块、交易、内存池和费率等读取权限。按版本验证 `uptime`、`getnetworkinfo`、`getbestblockhash`、`getblockheader`、`getblock`、`getrawtransaction`、`getrawmempool`、`estimatesmartfee` 等。禁止钱包、管理、写入和广播权限。预检通过无法保证全部运行时授权齐全。
- 建议独立文件系统或配额，与 Core、BH、归档及 PostgreSQL 隔离。预算应覆盖历史索引、压实峰值、未来增长与保留空间。`min_free_gib` 同时用于安装、启动和运行期保护。独立评估 Docker 构建缓存和镜像层所在分区，索引保护无法限制构建过程。CPU、内存和 I/O 需给核心节点留足余量，容器内存检查不包含宿主机原生进程。

### 模式与存储

- **Light**　新建个人实例和开发机测试建议选 `"mode": "light"`。使用 [上游 Light Mode](https://github.com/Blockstream/electrs/blob/251e99dbc49be93ca61fbc2541d7219374a3cf80/README.md#light-mode)，仍遍历完整历史，按需从 Core 读取原始交易和区块信息。留意 RPC 负载与查询延时。
- **Full**　`"mode": "full"` 适合评估高查询量站点。省略 `mode` 沿用 Full。禁止在同一目录原地切换模式，即使使用 `--replace` 也会拒绝。先另建目录，若并行运行须另选 HTTP 和指标端口，待验证后切换 Gateway。恢复时切回原来源。
- `min_free_gib` 表示希望为文件系统保留的可用空间，单位 GiB。安装前后和启动前检查，余量小于或等于阈值均拒绝。运行期由[容器内脚本](../../explorer/assets/guard-electrs.sh)先检查再启动 electrs，此后每约 5 秒检查一次 `/data`。不依赖终端、定时任务或 Docker 套接字。触发时仅停止该索引，先发 TERM，最多等待约 90 秒再强制终止。关闭自动重启，保留全部索引数据。
- 检查与停止之间仍可能继续写入，其他进程也会占用磁盘。请按峰值写入和停止耗时预留额外空间。共享盘应设置配额或独立文件系统，保留监控，不以定时检查代替硬性上限。

### 准备与启动

默认配置 `~/.config/usdb-public/esplora.json`。示例选择 Light 并在本机构建。请按实际情况替换认证路径和资源预算，端口需互不冲突。

```json
{
  "image": "build",
  "mode": "light",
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
index=/mnt/explorer-data/usdb-esplora-light
usdb-explorer esplora install --state-dir "$index"
usdb-explorer esplora up --state-dir "$index"
usdb-explorer esplora status --state-dir "$index"
usdb-explorer esplora check --state-dir "$index"
```

选定已挂载的磁盘及其下尚不存在的专用子目录。省略 `--state-dir` 时默认写入 `~/.config/usdb-public/esplora`，注意该盘容量。`runtime/` 保存配置、Compose 和校验清单，`index/` 保存独立索引。`install` 成功返回 `INSTALLED`，只安装镜像和生成部署文件。使用固定仓库摘要或本机 ID 时，也可选择 `prepare` 离线生成部署文件。两者均不会启动索引。`up` 检查 Docker 内存预算和 Core 状态，`START_REQUESTED` 只表示已提交启动。容器不自动重启，机器重启或故障后检查资源再执行 `esplora up`。

`status` 读取容器状态、磁盘分配和回环指标。索引初建期间 HTTP 地址服务可能仍未开放，按 [electrs 的进度指标](https://github.com/Blockstream/electrs/blob/251e99dbc49be93ca61fbc2541d7219374a3cf80/src/new_index/schema.rs) 观察 `initial_sync_height`、`initial_sync_progress_pct` 及进程内存。指标缺失时不推断进度。`check` 核对索引与 Core 同高度哈希，追赶期间显示 `CATCHING_UP`，同高不一致为 `CORE_BLOCK_MISMATCH`。遇到 `TIP_CHANGED` 稍后复核。旧分支清理异常时检查 `STALE_CLEANUP_PENDING`。确认通过后按 A 绑定主站。主站使用固定的内存预留时需计入新容器，或检查 `other_services_memory_gib=auto` 的实际结果。

### 保护触发与恢复

`esplora status` 的 `mode`、`disk_guard`、`reserve_bytes`、`free_bytes` 分别表示准备的模式、保护配置、预留量和当前空间。`guard_stop=true` 时查看 `exit_codes`。退出码 75 表示达到磁盘阈值，76 表示容量读取失败或超时。请在执行 `down` 移除容器前记录状态。旧部署 `disk_guard=false` 可正常查看、停止，重新启动前先 `down` 再 `prepare --replace` 或 `install --replace`，保持 Full 模式。运行中的旧容器不会因升级 CLI 自动获得保护。

1. 先核对索引目录的挂载、磁盘余量和容器退出原因。容量不足时扩容或释放无关空间，禁止清理 Bitcoin、BH 和索引目录。
2. 余量恢复且预留充足后，手动执行 `usdb-explorer esplora up --state-dir "$index"`。若因存储故障强制停止，先确认文件系统恢复可写，复核索引启动日志。
3. 用 `status`、`measure --phase catchup` 与 `check` 核对恢复进度，再从网站发起查询。索引停用时，其他查询仍由主站提供。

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
2. 更换凭据或资源时先 `esplora down`，修改源文件，再用相同目录 `esplora install --replace` 和 `esplora up`。希望避免重复构建时使用之前记录的本机镜像 ID。保留旧 `runtime.backup-*` 与整个索引。跨 electrs 版本需先核对数据库格式，不兼容时另建目录并切换来源，禁止直接降级打开新版数据。
3. 移除功能或回退旧 CLI 时先在主站删除 `bitcoin_addresses.esplora` 并按 A 重新应用。更早版本可能需要移除整个 `bitcoin_addresses`。用支持此功能的 CLI 单独停止自建索引，保留原目录再切换版本。外部已有服务不由本工具停用。无删卷命令，禁止对共享节点执行清理。

| 验收项 | 本地证据 | 实机待补 |
|---|---|---|
| 禁用、仅 UTXO、三项、故障与恢复 | 临时 HTTP、实际 Nginx、Worker 与 Chromium 的双入口测试 | 真实站点、独立 Worker、OOD 桌面与独立窗口 |
| 独立安装、锁定、重配和停止 | Compose 配置解析、模拟镜像安装、实际保护脚本与临时子进程、目录留存测试 | 构建审查镜像、真实启动、升级和旧版本回退，核对核心卷 |
| 初建、追赶、旧高度换块 | 模拟 Core 和 electrs，检查进度、余量、磁盘增量与故障计数 | 真正 BTC 主网索引资源曲线、可核验重组证据及追赶耗时 |
| 查询与隔离 | 模拟 UTXO 网关延时、地址契约和主站回归 | 真实样本完整度、限流与耗时、USDB 节点同步及资源对照 |

每次记录 Server / App / Core / electrs 版本、镜像摘要、宿主资源、网络和区块身份、开关、起止 UTC 时间、采样报告和恢复结果。报告中不包含凭据、完整地址列表或私有配置。

## M5.7.5a 本地测试和独立镜像检查

`python3 -B tests/test_esplora.py` 使用临时文件、实际保护脚本、模拟容量读数与临时子进程，验证安装、模式隔离、退出码与恢复。Docker 调用使用模拟结果，另用本机 Compose 解析生成的配置。

有可用 Docker 且允许构建时可运行 `EXPLORER_BUILD_ELECTRS=1 python3 -B tests/test_esplora_image.py -v`，也可单独触发 [Optional Esplora image check](../../.github/workflows/esplora-image.yml)。该检查会下载依赖并在本机留下镜像和构建缓存。用临时配置安装、容器断网执行 `electrs --help`，再用极高阈值验证保护脚本拒绝启动。无需节点、真实凭据和主网数据，不执行镜像推送。独立检查通过后再进行 [M5.7.5b 和 M5.7.5c](roadmap.md) 的真实验收。
