# M6.2a · 独立安装、升级与恢复

[管理架构](server-architecture.md) · [节点接入](server-connect.md) · [日常运维](../handbook/operations.md) · [开发计划](roadmap.md)

Linux 站点管理员可以在没有 USDBNode 管理程序的机器上部署 Explorer。沿用独立发布包和 `usdb-public` 兼容入口。发布安装脚本只切换工具版本。下面的命令负责一个站点的配置和 Compose 服务，使用现有操作账号执行。网页、BuckyOS 用户、公开 Gateway 均没有执行入口。

## 先检查，再执行

| 命令 | 默认行为 | 实际执行条件 |
|---|---|---|
| `server install` | 检查新站点，要求部署目录不存在，拒绝接管同名项目和已有数据卷 | 加本次 `--apply PLAN_ID` |
| `server upgrade` | 比较现有部署与目标配置和镜像，显示需要停止的服务 | 加本次 `--apply PLAN_ID` |
| `server backup` | 立即复制并复核当前部署目录，可在运行时执行 | 无需 Docker，不复制数据卷 |
| `server backups` | 列出同一部署目录的备份编号、版本和校验结果 | 离线读取，损坏项显示 `invalid` |
| `server restore --backup ID` | 核验相邻备份、原目录、数据卷和节点，允许当前目录已卸载 | 核对数据兼容后加 `--apply PLAN_ID --data-compatible` |
| `server uninstall` | 显示将停止的当前站点服务 | 加本次 `--apply PLAN_ID`，移除服务并把部署目录转为可恢复的备份 |

命令前缀为 `usdb-explorer`。自定义站点每次都指定同一个 `--state-dir`。默认目录为 `~/.config/usdb-public/default`，安装和升级默认读取 `~/.config/usdb-public/config.json`。计划在本机临时目录构建候选文件，读取 Docker 状态和上游。不会启动、停止或替换服务。若有多个站点，为它们分配不同部署 ID、目录和端口。不要并发使用其他工具改动同一 Compose 项目。

### 首次接入

先按[独立安装手册](../handbook/installation.md)安装工具。可用 `setup` 生成默认配置，也可用 `server connect` 生成草稿。以下以草稿为例，在目标主机检查访问策略和入口后执行。把示例中的 `PLAN_ID` 换成刚才返回的 `plan_id`，按报告 `required_flags` 补充确认参数。

```sh
usdb-explorer server install --config ~/.config/usdb-public/node-draft.json
usdb-explorer server install --config ~/.config/usdb-public/node-draft.json --apply PLAN_ID
usdb-explorer status
usdb-explorer check
```

部署不会覆盖运维源文件。保留这份草稿，后续升级继续用 `--config` 明确指定。已有部署且只想更换节点时使用 `upgrade`。只完成旧版 `prepare`、从未启动过且没有数据库卷的站点，先核对并用已有 `preflight`、`up` 流程首次启动。已运行过的站点卷丢失时应先找回原数据。首次启动若在回环中继检查时失败，可能留下仅用于通信的 `rpc-socket` 卷。重试允许复用这一卷，前提是没有其他卷且项目和卷名标签一致。

### 升级

1. 先记录 `version` 和 `status`，核对发布说明与数据库迁移风险。使用目标发布版的安装脚本更新工具，原站点可以继续运行。使用同一实例原有源配置。只在同一网络内升级。网络重置走[独立流程](../handbook/network-reset.md)。
2. 对准备目录执行 `server backup`。把源文件、证书和外部凭据按原运维方案单独保护。准备 PostgreSQL 一致性备份或停写快照、backend-data、已启用的 anchor-data 和 faucet-data。确认备份可以恢复。水龙头要求钱包和出款账本一致，详见[水龙头备份](../handbook/faucet.md#部署升级和备份)。
3. 运行计划，确认停机范围、站点版本、资源预算、能力限制和字段差异。在维护窗口应用。若备份需要先执行 `down`，在停站后重新生成计划。

```sh
usdb-explorer server backup
usdb-explorer server upgrade
usdb-explorer server upgrade --apply PLAN_ID
```

- `changes` 展示修改的字段。对地址和路径只展示字段名，请在可信终端直接核对运维源文件和生效配置。`changed_images` 为镜像引用变化的服务。开发树本地构建的标签可能不变。`image_qualified=false` 是现有测试网镜像资格提示。
- `upstream=limited` 时先用 `server discover` 查看限制，接受后追加 `--accept-limited`。主链错误或确认网络不符会阻断。沿用[接入向导的私网和 TLS 限制](server-connect.md)，不改动原有低层命令的网络策略。
- PostgreSQL 或后端镜像改变、工具降级、无法判断版本顺序或恢复备份时，核对目标版本能否打开当前数据后追加 `--data-compatible`。该参数是管理员确认，不能检测或撤销数据库迁移。
- 计划标识用于核对操作、目录、Docker Engine、部署清单、配置、版本、镜像、运行服务、卷和能力状态，不能代替主机授权。执行会重新生成计划。链头自然增长不会使计划失效。若检查内容变化，请重新审核。

### 卸载与恢复

```sh
usdb-explorer server uninstall
usdb-explorer server uninstall --apply PLAN_ID
usdb-explorer server backups
usdb-explorer server restore --backup BACKUP_ID
usdb-explorer server restore --backup BACKUP_ID --apply PLAN_ID --data-compatible
```

卸载仅停止并移除本项目容器和 Compose 网络，保留工具、源配置、私有备份和所有命名卷。不会停止节点、独立 Esplora 或外部反代。外部域名入口由运营者另行维护。

备份编号对应 `<state-dir>.backup-<编号>`，兼容旧版 `prepare --replace`。其中包括生效配置、数据库凭据、镜像锁、Compose 文件和清单。备份与原部署按同等敏感度保管，另做异机备份。校验基于本机可信目录内的文件摘要，不接受从其他站点复制来的任意备份路径。

恢复会复用备份中的镜像和配置，保留原备份。若当前目录存在，会先校验同一部署、链身份和凭据，并在切换时留下当前版本的备份。只允许目标所需的持久卷已存在且标签匹配。缺卷、凭据冲突、部署目录损坏时停止，先查明原因并恢复必要的数据。换机、异路径恢复和损坏目录的人工处理见[独立恢复说明](../../explorer/README.md#6-独立升级停止与恢复)。恢复不切换工具版本，后续升级前请复核运维源文件。

## 如何判断是否恢复成功

维护命令向标准输出写一份 `usdb-explorer-maintenance:v1` JSON。`stage` 指示检查或执行阶段。退出码 0 表示所请求阶段完成。`planned` 只表示预览，`started` 表示容器启动完成，另看 `site_check` 与 `paths`。索引追赶或 NAT 回环异常时，站点检查可能失败，命令会返回 1。不要据此反复升级。先运行 `status` 和 `check`，再从外部核对实际访客地址。

| 结果 | 下一步 |
|---|---|
| `blocked` 或镜像拉取失败 | 检查失败阶段，原站点仍未切换。发布镜像在停站前拉取，开发树构建在切换后执行 |
| `rollback=previous_started` | 数据服务启动前失败，已恢复原目录并重新启动原服务。复核 `status` 和 `check` |
| `previous_stopped` / `not_installed` | 原站原本停机或仅部分运行时保留停机，首次安装失败时撤下候选目录。排查后重试 |
| `manual_review` | 停止或清理结果不确定。核对容器归属、部署清单、卷和日志，确认没有服务仍在使用待替换目录 |
| `data_review_required` | 已尝试启动数据服务，可能已写入或迁移。保留当前部署及备份，先检查日志和数据兼容性，必要时停写并恢复匹配的卷，再选择备份恢复 |
| `site_check=CHECK_FAILED` / `unavailable` | 容器已启动，站点未通过检查或缺少证据。查看分路径结果，不自动回退镜像 |

执行记录保存在同级的 `.<目录名>.maintenance.jsonl`，权限 `0600`，记录阶段、版本、计划和备份编号。发生断电或进程被强制终止时，通过记录、`status` 和 `server backups` 核对最后一次切换。计划中的备份编号不代表备份已经生成，须以实际校验为准。

## 验收范围

回归覆盖模拟 Docker Engine、回环 RPC、真实 Compose 离线配置解析、两套临时发布包的安装和升级、失败回退与卸载恢复。另用 `v0.2.15` 标签源码生成启用水龙头的旧部署，模拟升级后恢复，逐项核对旧部署清单和凭据。没有启动真实数据容器。独立站点的真实升级、数据库一致性恢复、真实节点与外网检查仍需单独验收。
