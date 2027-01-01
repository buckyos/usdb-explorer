# 站点配对服务常驻运行

[Server App 配对](server-pairing.md) · [服务架构](server-architecture.md) · [站点维护](server-lifecycle.md) · [验收计划](roadmap.md)

适用于有 systemd 用户管理器的 Linux 站点。采集器定期生成脱敏快照，读取服务通过私网 TLS 把快照提供给已批准的 OOD。两项服务使用同一个普通用户。它们与访客网站、公开 Gateway 和 BuckyOS App 各自独立启停。

## 部署前

1. 用站点运维账号登录。确认 `systemctl --user` 可用，用户服务环境能运行 Docker CLI 和 Compose，主机重启后能访问安装包、用户目录和已准备的站点。不要用 `sudo usdb-explorer`。未使用 systemd 的主机仍可[前台运行](server-pairing.md#1-在站点上准备只读服务)。
2. 核对 `usdb-explorer version` 与 `usdb-explorer server pair service --help`。旧版 v0.2.15 没有这些命令。可从独立的新版本目录使用 CLI 管理已通过检查的旧站点。无需为配对重新准备或重启网站。
3. 首次使用先按[配对指南](server-pairing.md#1-在站点上准备只读服务)执行一次 `pair init`。已有身份时沿用原目录、地址、快照和 profile。每个站点单独分配这些路径和监听端口。仅对预设的 OOD 出口开放私网 TCP 端口，默认 28442。
4. 切换前停止同一快照的前台采集和同一地址的读取进程。检查系统中是否有其他计划任务会重新启动它们。保留部署目录、私钥、授权库和审计文件。

## 安装和启动

以下命令使用默认配对目录 `~/.local/state/usdb-explorer/pair`、快照 `~/.local/state/usdb-explorer/server.json` 和部署目录 `~/.config/usdb-public/default`。自定义配对目录时，每条命令都把 `--dir /absolute/pair` 放在 `pair` 之后、`service` 之前。

```sh
usdb-explorer server pair service install
usdb-explorer server pair service install --apply PLAN_ID
usdb-explorer server pair service start
usdb-explorer server pair service status
```

先核对预览中的站点、部署目录、快照、采集间隔、目标版本和两个单元名称。将 `PLAN_ID` 替换为本次返回的 `plan_id`。非默认站点在两条 `install` 命令中都添加 `--state-dir /absolute/site`。采集完成后默认等 60 秒，`--interval` 可设为 30～90 秒。慢探测也占用时间，若两次成功采集相隔超过 120 秒，远端会暂时拒绝读取。

预览不创建文件。应用时重新核对计划，写入用户级单元并重载用户管理器，初始状态为已安装、已停止、未自启。重复相同配置返回 `unchanged`。`start` 在当前用户会话内启动两项服务，等待首次快照和监听就绪。未开启驻留时，最后一次退出 SSH 可能同时结束用户管理器。

### 无需登录自动运行

```sh
usdb-explorer server pair service enable
usdb-explorer server pair service status
```

`enable` 会启动服务并设置自启。若返回 `LINGER_REQUIRED`，先评估账户影响。驻留会让**这个用户的整个 systemd 用户管理器**在开机时启动并在退出登录后继续运行，可能同时影响其他服务。接受该影响时执行一次下方命令。

```sh
usdb-explorer server pair service enable --enable-linger
```

该选项调用 `loginctl`，不会请求 sudo。若系统策略拒绝，请由管理员核对目标账号并按本机策略启用驻留，再重试 `enable`。即使后续启动失败，已经启用的账户驻留也会保留。停用、卸载配对服务同样保留驻留，避免影响其他用户服务。

### 如何看状态

| 字段 | 判断方式 |
|---|---|
| `installed`、`installed_tool`、`update_available` | 单元和安装记录是否存在、当前绑定的 CLI 版本、调用的 CLI 是否与绑定版本或目录不同 |
| `ready` | 两项服务在运行，有有效的身份、来源匹配且未过期的快照。还需在 OOD 验证实际网络和授权 |
| `startup_enabled`、`linger`、`persistent` | 两项都启用自启且 `linger=yes` 时 `persistent=true`。手动 `stop` 后也可保持该值 |
| `units.collector`、`units.reader` | 分别显示实际单元名、加载和自启状态、运行子状态、主进程 PID、结果与重启次数 |
| `snapshot.state`、`age_seconds`、`health` | 区分快照缺失、无效、过期或新鲜。新鲜快照也可以报告站点故障，此时配对服务仍可正常读取 |
| `identity.state`、`expires_at` | 取服务证书与专用 CA 的较早到期时间，单位 Unix 秒。剩余 30 天内提示 `expiring`，提前按[轮换流程](server-pairing.md#4-撤权故障与轮换)处理 |

服务常驻不会续期、恢复或批准任何授权。按[两端确认流程](server-pairing.md#3-由两端确认授权)邀请并核对指纹。`pair list` 查看授权，`pair audit` 查看审计事件，`pair revoke GRANT_ID` 立即撤权。

## 启停、升级和撤回

| 操作 | 效果 |
|---|---|
| `service start` / `service restart` | 启动或重启两项服务，保留原自启策略和授权 |
| `service stop` | 本次停止，保留自启。下次用户管理器启动时可再次运行 |
| `service disable` | 停止并禁用这两个单元的自启。不会停止网站、Docker 或 OOD App |
| `service install` | 安装或更新已停用的两个单元。已安装时默认沿用之前的部署路径和采集间隔 |
| `service uninstall` | 预览移除已停用的两个单元和管理记录。应用后保留站点绑定、配对材料、授权、审计和快照 |

升级 CLI 后，单元仍指向原安装目录和 Python。请保留原版本并记下 `status` 中的自启策略。运行中即可从新 CLI 预览 `install`，核对新旧版本、目录和间隔。`disable_required=true` 时先执行 `disable`，再使用同一份计划应用 `install`，最后按原策略执行 `start` 或 `enable`。确认新快照和 App 读取成功后再清理旧版本。回退时用原 CLI 重复同一流程。若要调整间隔，同样先停用，再在预览与应用时都指定 `--interval`。无需为此更换 App 包。

永久撤回访问时先逐条撤权，再执行以下命令。

```sh
usdb-explorer server pair service disable
usdb-explorer server pair service uninstall
usdb-explorer server pair service uninstall --apply PLAN_ID
usdb-explorer server pair service status
```

重装时仍核对首次确认的配对身份、部署路径、项目、网络、链 ID 和创世哈希。更换站点或重置链请创建新配对目录、独立快照和新私有包，重新审批。不要复制旧授权库到新站点。

## 故障处置

- 使用 `status` 返回的 `unit_names`，将下方占位符换为实际名称。日志仅在站点查看，分享前脱敏。
- `USER_MANAGER_UNAVAILABLE` 时使用目标账号的正常登录会话核对用户总线。`UNIT_CONFLICT`、`UNIT_DRIFT` 或 `RELOAD_REQUIRED` 时，先用 `systemctl --user cat UNIT` 核对单元来源、额外配置与文件变化。工具拒绝接管其他单元。确认归属后再恢复原文件或重载。
- 启动失败时检查私网地址是否已配置、端口和快照是否被占用、证书与时钟、部署目录和用户环境。自动启动后异常退出会在 15 秒后重试。修复前可用 `disable` 停止重试。手动启动失败会尝试停止本次新增的进程，设置自启失败会尝试撤回新增的自启链接。操作报错后重新检查两项状态。
- `SITE_MISMATCH` 时核对原站点和链身份。快照过期或来源不匹配时先查采集日志，不要手工编辑快照或校验文件。安装或更新时重载失败会尝试恢复原文件。供电中断、文件系统故障或用户总线失联时需逐项复核。

```sh
journalctl --user -u COLLECTOR_UNIT -u READER_UNIT -n 80 --no-pager
```

## 验收边界

`python3 -B tests/test_server_pair_service.py` 使用临时目录和模拟用户管理器，测试安装、升级、启停、驻留授权、回滚和卸载。回环测试运行独立采集和 TLS 读取进程，使用模拟站点、真实就绪通知和 Worker 客户端验证读取、替换快照拒绝、进程重启和撤权。设置 `EXPLORER_VERIFY_SYSTEMD=1` 可在已安装 systemd-analyze 的环境中额外校验生成的单元。设置 `EXPLORER_PAIR_LONG_RUN=1` 会使用 30 秒间隔连续读取到下一轮快照。可用 `EXPLORER_SERVICE_PYTHON` 指定两个服务进程的 Python，测试客户端需支持 `memfd_create`。

### 2027-01-01 常驻服务实机验收

在既有 v0.2.15 站点旁使用独立开发版 CLI，复用[首次配对验收](server-pairing.md#验收记录)的站点身份、快照位置和 OOD 私有 App 0.1.0。没有重新准备站点、替换容器、重装 App 或启动 electrs。

- 按预览安装，重复安装返回 `unchanged`。普通用户启用驻留返回 `LINGER_NOT_ENABLED`，管理员确认账户影响并启用驻留后，普通用户执行 `enable` 成功。两项服务均为 active 和 enabled，`persistent=true`。站点另行配置了限定 OOD 来源的主机防火墙，CLI 不管理该规则。
- 用独立临时客户端验证待审批时无法读取、邀请不能重放。分别终止读取和采集主进程，systemd 在约 16 秒和 22 秒后恢复对应服务，原客户端继续读取。只停采集器，超过 120 秒后收到 `SNAPSHOT_STALE`，恢复采集后取得新快照。停用再启用两项服务后授权保留。撤销临时授权后旧证书无法读取快照。
- 从真实 Desktop 配对，核对完整客户端指纹后批准 30 天的 `explorer.snapshot.read`。七页渲染、两次自动刷新和重新打开均通过。索引从落后一个区块追平，哈希一致。连续十轮采集间隔约 64～67 秒，站点健康。匿名 HTTPS 请求没有取得站点数据。普通登录会话已注销，保留一条只读授权。

原主机还有其他 SSH 会话。最后一次退出登录、整机重启、授权自然到期和卸载重装后的恢复仍待实测。
