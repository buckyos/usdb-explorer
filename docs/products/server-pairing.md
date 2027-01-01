# M6.2b 从 BuckyOS 查看已有 Explorer Server

[产品边界](explorer-server.md) · [管理服务架构](server-architecture.md) · [接口](server-api.md) · [开发计划](roadmap.md)

`usdbexplorerserver` 是面向站点运营者的独立私有 App。一个包固定一个站点、一个 Zone 和一位 BNS 所有者。当前版本 `0.1.0` 可以查看七个管理页面、导出已脱敏的诊断报告和撤销自己的读取授权。网站、Gateway、索引、节点和维护命令仍在原主机运行。无需安装个人 Explorer、USDBNode 或 Wallet。

## 准备

- 使用支持容器和 Python 脚本的标准版 BuckyOS OOD。这个包不适用于仅提供 Deno 脚本运行时的 Lite 环境。
- 在已有站点上使用含 `server pair` 的 Linux CLI。站点、OOD 的脚本运行环境需支持 Linux、Python 3.11+、TLS 1.3 和 `/usr/bin/openssl`（本地按 OpenSSL 3 验证）。Worker 还要能使用私有持久目录 `BUCKYOS_DATA_DIR`、`memfd_create` 与 `/proc/self/fd`。两端保持时钟同步。
- 准备固定的两个不同 RFC 1918 IPv4 地址。`--host` 是站点主机实际监听的私网地址，`--peer` 是该主机看到的 OOD 出口地址。默认 TCP 28442，可用 `--port` 指定 1024～65535。防火墙仅允许指定来源，勿映射到公网。此版本不接受域名、回环、公网、IPv6 或浏览器临时选择目标。
- 核对 Zone 文档中的 `hostname` 和 `id`、所有者短名、App 的 HTTPS 入口以及实际容器出口。下文地址均为示例。每个站点使用单独的私有目录。不同站点不可共用配对记录或快照。

## 1. 在站点上准备只读服务

启动持续采集。已有采集器可复用，保持单写入者。采集完成到下次完成的间隔需小于 120 秒。

```sh
usdb-explorer server collect --interval 60
```

在第二个终端初始化一次并启动私网读取服务。这里不需要运行本机 Web 控制台 `server serve`。

```sh
usdb-explorer server pair init \
  --host 192.168.20.10 --peer 192.168.20.20 \
  --zone alice.example.test --zone-id did:bns:alice --owner alice
usdb-explorer server pair serve
```

默认读取 `~/.local/state/usdb-explorer/server.json`。非默认部署给 `collect` 指定 `--state-dir`，并给 `collect` 和 `pair init` 指定同一个 `--snapshot`。自定义授权目录使用 `server pair --dir /private/instance init ...`，后续每个子命令都使用同一目录。初始化拒绝覆盖。重启只运行 `serve`。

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
  buckyos pikg info ./dapp_dist/usdbexplorerserver-0.1.0.pikg &&
  node "$TOOL" check ./dapp_dist/usdbexplorerserver-0.1.0.pikg --config delivery.json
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

**待实机验收**　在隔离 OOD 确认脚本镜像提供 OpenSSL 和进程内证书加载能力，再验证标准安装、真实所有者 SSO、Desktop 与独立窗口、实际出口、真实站点快照、断连、重启持久化、撤权及卸载。复查匿名访客、非所有者、个人 Explorer 和 Node 身份均无法读取。M6.2c 另行验收 OOD 托管和自定义域名。
