# M6.2b 从 BuckyOS 查看已有 Explorer Server

[产品边界](explorer-server.md) · [管理服务架构](server-architecture.md) · [接口](server-api.md) · [开发计划](roadmap.md)

`usdbexplorerserver` 是面向站点运营者的独立私有 App。一个包固定一个站点、一个 Zone 和一位 BNS 所有者。候选版本 `0.1.2` 可以查看七个管理页面、导出已脱敏的诊断报告和撤销自己的读取授权。网站、Gateway、索引、节点和维护命令仍在原主机运行。无需安装个人 Explorer、USDB Node 或 Wallet。

## 准备

- 使用支持容器和 Python 脚本的标准版 BuckyOS OOD。这个包不适用于仅提供 Deno 脚本运行时的 Lite 环境。
- 在已有站点上使用含 `server pair` 的 Linux CLI。站点、OOD 的脚本运行环境需支持 Linux、Python 3.11+、TLS 1.3 和 `/usr/bin/openssl`（本地按 OpenSSL 3 验证）。Worker 还要能使用私有持久目录 `BUCKYOS_DATA_DIR`、`memfd_create` 与 `/proc/self/fd`。两端保持时钟同步。
- 准备固定的两个不同 RFC 1918 IPv4 地址。`--host` 是站点主机实际监听的私网地址，`--peer` 是该主机看到的 OOD 出口地址。默认 TCP 28442，可用 `--port` 指定 1024～65535。防火墙仅允许指定来源，勿映射到公网。此版本不接受域名、回环、公网、IPv6 或浏览器临时选择目标。
- 核对 Zone 文档中的 `hostname` 和 `id`、所有者短名、App 的 HTTPS 入口以及实际容器出口。下文地址均为示例。每个站点使用单独的私有目录。不同站点不可共用配对记录或快照。

## 1. 在站点上准备只读服务

先初始化站点身份。已有配对目录时跳过此步，保留原有身份和授权。这里无需运行本机 Web 控制台 `server serve`。

```sh
usdb-explorer server pair init \
  --host 192.168.20.10 --peer 192.168.20.20 \
  --zone alice.example.test --zone-id did:bns:alice --owner alice
```

默认读取 `~/.local/state/usdb-explorer/server.json`。非默认快照在初始化时指定 `--snapshot`。自定义授权目录使用 `server pair --dir /private/instance init ...`，后续每个子命令都使用同一目录。初始化拒绝覆盖。

- **长期运行**　按[站点配对服务常驻运行](server-pair-service.md)安装、启动和检查采集器与读取服务。已安装的用户单元可独立于 SSH 会话常驻。非默认部署在 `service install` 中指定 `--state-dir`。
- **临时联调**　在两个终端分别运行以下命令。若已有采集器可复用，保持单写入者。非默认部署给 `collect` 指定 `--state-dir`，快照路径须与初始化一致。采集完成到下次完成的间隔需小于 120 秒。结束时停止两个前台进程。

```sh
usdb-explorer server collect --interval 60
usdb-explorer server pair serve
```

默认配对目录为 `~/.local/state/usdb-explorer/pair/`，权限 `0700`。仅将其中的 **`profile.json`** 经可信渠道交给构建者。该文件包含站点私网地址、专用 CA 公钥证书和目标身份，仍需按内部信息保管。不要复制整个目录、私钥、邀请、授权记录、快照或 Linux 部署配置。`init` 的标准输出也可作为同一份构建输入。

## 2. 构建面向该所有者的私有包

在本仓库根目录执行。设置 `PROFILE` 为上一步得到的文件路径，`TOOL` 为 Cookbook 本地检查工具的绝对路径。示例使用已安装的 BuckyOS CLI，输出目录必须尚不存在。

```bash
PROFILE="$HOME/private/profile.json"
TOOL="$HOME/work/buckyos-app-cookbook/tools/pikg-delivery/cli.mjs"
python3 -B deploy/buckyos-server/stage.py --profile "$PROFILE" dist/server-review
(
  cd dist/server-review || exit 1
  buckyos pikg build ./dapp_meta &&
  buckyos pikg pack ./dapp_dist &&
  buckyos pikg info ./dapp_dist/usdbexplorerserver-0.1.2.pikg &&
  node "$TOOL" check ./dapp_dist/usdbexplorerserver-0.1.2.pikg --config delivery.json
)
```

核对包摘要、`did:bns:usdbexplorerserver.alice`、单个 `script` 子包、空权限和禁用访客的 `www`。只通过可信交付渠道将通过检查的包安装在预定 OOD。示例是未签名开发包。`--require-signed` 只要求交付检查验证签名，签名操作需另行完成。更新已安装包前同步调整 [App 版本](../../deploy/buckyos-server/app.json)和[包文件名](../../deploy/buckyos-server/pikg.json)。个人浏览器包独立构建。

## 3. 由两端确认授权

1. 所有者登录 BuckyOS，在 Desktop 打开 **USDB Explorer Server**。核对站点地址和所有者。站点管理员运行 `usdb-explorer server pair list`，通过独立可信渠道核对页面的 Server CA SHA-256 与 `ca_sha256`。
2. 站点管理员在私有终端运行 `usdb-explorer server pair invite --hours 24`。邀请仅能使用一次，10 分钟内有效。批准后的时长默认 24 小时，可选 1～720 小时。将 `invitation` 私下交给所有者，避免在命令行参数、URL、截图或工单中出现。
3. 所有者在 App 输入邀请码，提交后进入“等待站点批准”。Worker 在本地生成密钥，站点签发待批准的客户端证书。此时不能读取快照。
4. 站点管理员再次运行 `usdb-explorer server pair list`。核对 `pending` 的编号、时长以及 App 显示的**客户端**证书 SHA-256 全部 64 位。核对一致后执行下方命令，将两个占位符换成实际值。指纹取自 App，避免直接从站点列表自动批准。申请等待超过 10 分钟需重新邀请。

```sh
usdb-explorer server pair approve GRANT_ID --fingerprint CLIENT_SHA256
```

App 每 4 秒检查待审批状态，通过后每 15 秒更新。进入“系统管理”查看授权到期时间、编号和指纹。诊断导出仅包含快照与诊断结果，仍涉及站点地址、版本、容量和领取摘要。浏览器隐藏页面时清除已显示数据，恢复可见后重新核验。已下载的报告不会随撤权删除。

## 4. 撤权、故障与轮换

```sh
usdb-explorer server pair list
usdb-explorer server pair revoke GRANT_ID
usdb-explorer server pair audit
```

- 站点可撤销邀请、申请或有效授权。App 可取消申请或在“系统管理”断开并撤销自己的授权。站点每次读取重新检查授权，撤权后拒绝后续读取。页面在下一次检查时清空，授权或会话到期也会清空。停止读取服务只中断连接，**不会撤销已有授权**。卸载、迁移或遗失设备时先在站点撤权。
- 记录最多 64 项，满时优先复用已过期或撤销的记录空间。审计保留最近 512 条事件，含快照读取、审批、到期和撤权，属于本机运维记录。密集读取会挤出旧事件。切勿以旧授权库覆盖当前文件，避免恢复已撤销的访问。
- 邀请提交结果不确定时先刷新 App 并执行 `list`。若申请已生成但客户端私钥丢失，撤销原编号再发新邀请。指纹不匹配时停止审批并撤销。远端不可达时可直接在站点终端撤权。
- 快照不可读或超期时检查采集进程、时钟、文件归属与 `0600` 权限。验证失败时不会显示旧数据。登录失败应核对所有者、目标实例、verify-hub 和 Zone。连接失败时检查容器出口地址、监听地址、证书和防火墙。时钟回退须先校时，勿重建授权库绕过检查。
- 同一份 profile 和同一应用数据目录可在重启后延续有效授权。客户端证书有效期 32 天，授权最多 30 天，按较早边界停止。服务证书有效期 365 天，专用 CA 730 天。到期前或地址、身份、快照绑定变化时，在新目录重新初始化、核对 profile、换包和重新审批。撤销旧授权并停掉旧监听。若私钥或目录泄露，应立即停用旧身份并重新配对。当前没有自动续期。

## 验收记录

`python3 -B tests/test_server_pair.py` 使用临时 CA、模拟 verify-hub、回环 TLS 和合成快照。设置 `EXPLORER_CHROMIUM` 并使用装有 Playwright 的 Python 可加跑浏览器验收。测试仅在进程内用回环地址替换私网地址集合。打包检查另用私网示例 profile。

本地已验证独立脚本启动、所有者与实例隔离、邀请码防重放、真实 TLS 双向认证、审批、主机和 Worker 重启、过期、撤权、只读页面及私有包结构。离线检查使用 BuckyOS CLI 的 Node 启动器和 Cookbook。示例包使用临时 CA，不用于实机安装。

### 2027-01-01 既有站点与标准 OOD 联调

在运行 `usdb-testnet-v1` 的 Linux 站点旁独立运行 `5a1c532` 的采集器和私网读取服务。原站点保持 `v0.2.15`，未替换安装、重新准备部署、调整公开入口或重启站点容器。旧版 CLI 本身没有 `server pair`。本次结果适用于已核对的部署清单与数据来源。

| 检查 | 实测结果 |
|---|---|
| 私网链路 | OOD 出口与预设来源相符，TLS 1.3 验证专用 CA 与站点地址。无客户端证书时快照返回 401。单独使用脚本子包客户端核对指纹后读取，主动断开后持原证书无法再读 |
| 首次安装 | 使用该站点的 profile 单独制作未签名 `0.1.0` 开发包。BuckyOS CLI `0.7.235` 与 Cookbook 校验摘要、目标身份和唯一 `script` 子包，`FRESH_INSTALL` 后状态为 `running`，私有入口，额外权限为空 |
| 真实登录 | OOD 本机 Chromium 经 HTTPS 进入 Desktop，所有者 SSO 成功。使用一次性邀请，对照页面、Worker 与站点完整证书指纹后审批。桌面内嵌页逐项检查七个页面的选中状态和内容，独立窗口也读到同一授权及快照 |
| 快照 | USDB 链头与索引同为 #486054，9 个服务运行，水龙头 ready，上游、LAN 和配置入口通过。站点绑定特定内网地址，回环项按配置跳过。未验证公网访问、交易追踪完整性或可选索引 |
| 重启与撤权 | 仅重启本次安装的 App，重启后授权编号、客户端证书指纹和快照读取保持有效。站点撤权后约 15 秒内观察到界面清空，再次请求为未配对。匿名 HTTPS 请求返回 302，未取得站点数据 |
| 收尾 | 站点审计确认两条测试授权均已撤销。临时采集和读取进程已停，私网监听关闭。原站点 9 个容器仍在运行。OOD 保留未配对的 Server App，个人 Explorer 和 USDBNode 仍为原私有部署 |

**复测注意事项**　该主机未启用用户会话驻留。以 `systemd-run --user` 启动后，最后一条 SSH 会话退出会连带停掉临时单元。短期联调保持会话，完成后核对授权、停止本次单元并确认端口关闭。再次测试同一包时，使用原专用目录、同一快照路径和身份启动两个服务，重新发出邀请，不要重新初始化 CA。

**尚未实测**　持其他真实账号或跨产品会话访问的拒绝结果、断网恢复、长时间自然到期、卸载及重装留存。非所有者和目标实例不匹配的拒绝已有本地回归。M6.2c 另行验收 OOD 原生托管和自定义域名。

### 2027-01-01 私有 App 升级至 0.1.1

在原 OOD 上沿用同一份站点 profile，私有未签名包由 0.1.0 升至 0.1.1。临时交付脚本使用所有者的终端登录和独立写入确认。网关登记的 SHA-256 为 `f0954240ec0206101afb4cb41aa75016af2e1c2b8066087167ca9f1bc1a07290`，运行容器中 13 个脚本与静态文件的摘要均与候选包输入一致。未新增权限。

- 通过真实 Desktop 打开七页。确认原读取授权编号、证书指纹及到期时间不变。打开交易追踪说明，跨三轮自动刷新并收到更新的快照，关闭后恢复原按钮焦点，重新打开应用后仍可读取。
- 最后一次验收样本的 USDB 链头与索引同为 488893，同高哈希相符。站点运行 9 项服务，原有 3 条容器探针。主机 LAN 和公布入口均通过。普通交付会话和 Desktop 会话已注销，隔离浏览器已关闭，临时会话目录已移除。
- [节点连接、探针覆盖与接入步骤](server-observations.md)沿用现有快照和权限。未切换节点或升级访客站点。候选域名仅用于[离线演练](server-visitor-preview.md)。
