# M6.2c.1 · OOD 访客域名隔离演练

[开发计划](roadmap.md) · [私有 Server App](server-pairing.md) · [个人 Explorer](../client/README.md)

本页保留隔离演练时的现场记录。后续独立访客应用的搭建和实测见 [M6.2c 访客网站](server-visitor-live.md)。

## 结论与边界

建议复用已有 OOD 演练一个独立访客域名。将访客路由与私有管理 App 分开，访客只访问独立的只读服务，管理端继续校验所有者和站点证书。先做专用访客入口，再考虑节点与站点多容器托管。

```text
匿名访客或其他 Zone 的个人 Explorer
  → 精确域名的 HTTPS 入口
  → 独立访客服务（固定读取、字段筛选、限流）
  → Explorer 站点的访客 API

本 Zone 所有者 → Desktop → 私有 Server App → 双向 TLS → 站点快照
```

本次只实现演练脚本。站点原版页面和网络元数据含内网地址，直接代理会把错误的图标、钱包 RPC 和分享链接交给外部用户。演练先取真实公开数据，再由隔离网关回放，首页只显示区块高度。没有在现网新增路由、部署完整网页、替换证书或对外提供申请与广播。

## 2027-01-01 UTC 实测

- 现有 Zone 的单级候选子域可通过证书校验。演练后用相同 SNI 直连 OOD 的线上 443，首页和概览仍为 403。没有实测异地访问或独立域名续期。
- OOD 通过 LAN 从现有站点取得概览和最新区块页。复用个人 Worker 的字段校验与筛选，仅保留网络身份、链头、索引、Indexer 和区块页。样本没有旧站点的钱包地址或身份头。最后一轮链头与索引均为 488954，同高哈希一致。
- 使用同一台 OOD 安装的 CYFS Gateway 二进制，在无网络容器内新建独立回环监听。控制端口也在容器内。临时测试证书限定精确域名。该版本使用 `hosts`、`identity_manager` 和域名目录下的 `server.fullchain.pem`、`server.private.pem`。仅配置旧示例的 `certs` 无法完成握手。
- GET 仅开放 `/`、`/api/usdb/v1/overview`、`/api/v2/blocks?type=block`。14 项错误域名、额外参数、方法、管理接口、RPC 和领取请求均在转发前被拒绝。Cookie、Authorization 与测试列出的其他身份头均未到达后端。访客服务演示全局 30 秒 8 次预算，第 9 次返回 429。该预算用于验证错误传递，生产限流策略另定。
- 使用个人 Worker 的 `source_manager.probe` 和真实 TLS 客户端。仅在测试进程内将目标域名解析结果指向回环，使用临时信任根，保留 SNI、证书、网络身份和哈希验证。同 Zone 子域仍被 `SOURCE_DENIED` 拒绝。模拟其他 Zone 的来源策略检查通过，未安装到第二个 Zone 或切换真实用户的来源。可选趋势接口不在演练范围。

## 复现

[演练脚本](../../tests/preview_gateway.py) 不随 App 和 Linux 站点包发布。在本仓库根目录执行。需要已审核的本机 CYFS Gateway 可执行文件和本地已有的 Python 3.12+ 镜像，容器需有 OpenSSL 命令。按所在环境指定可执行文件与镜像，非 root 用户需能读取映射文件。实际 OOD 复用已有基础镜像并只读挂载独立 Python 运行时。以下示例使用镜像内置 Python。

```bash
set -eu
umask 077
: "${EXPLORER_LAN_ORIGIN:?set the authorized LAN Explorer origin}"
: "${CYFS_GATEWAY:?set the absolute path to the reviewed gateway executable}"
: "${PYTHON_IMAGE:?set the local Python image pinned by digest}"
test "$(id -u)" != 0
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
cp --parents tests/preview_gateway.py tests/common/explorer_client.py \
  worker/{source,source_manager,private_store,owner_session}.py \
  docs/client/overview.schema.json explorer/networks/usdb-testnet-v1.json "$stage/"
python3 -B tests/preview_gateway.py --capture "$EXPLORER_LAN_ORIGIN" >"$stage/sample.json"
docker run --rm -i --pull=never --network=none --read-only --user "$(id -u):$(id -g)" \
  --cap-drop=ALL --security-opt=no-new-privileges --memory=400m --cpus=1 --pids-limit=128 \
  --tmpfs /tmp:rw,noexec,nosuid,size=48m \
  --tmpfs "/opt/buckyos:rw,noexec,nosuid,size=48m,uid=$(id -u),gid=$(id -g)" \
  -v "$stage:/code:ro" -v "$CYFS_GATEWAY:/gateway:ro" -w /tmp \
  -e HOME=/tmp -e BUCKYOS_ROOT=/opt/buckyos --entrypoint python3 "$PYTHON_IMAGE" \
  -B /code/tests/preview_gateway.py --replay /gateway --hostname explorer.demo.example.test \
  <"$stage/sample.json"
```

只接受明确指定的内网或回环 IP 来源和受支持的端口。采样跨区块导致高度不一致时，重新取一对样本。离线演练要求只有回环网卡，使用新建的临时文件系统。不要挂载现有 Zone 的配置、身份、私钥、会话、Docker 套接字或站点数据目录。测试配置不应并入线上网关。

## 下一步

1. 在独立实例配置准确的 HTTPS 对外地址，校验完整网页、静态资源、浏览路径、分享和钱包元数据。未提供 RPC 时不展示可用的添加钱包入口。站点间使用受限加密链路，明文 LAN 仅用于此次受控采样。
2. 优先验证平台支持的独立访客 App 或精确域名路由，保留私有 App 的 `allow_guest=false`。只允许指定路径与参数，由访客服务重新构造读取请求，禁止通用反代。校验请求源、真实速率限制和过载行为，明确停用单条入口的步骤。
3. 单独确认公网范围后再开通。用外部客户端及另一 Zone 支持自定义来源的个人 Explorer 验证添加、探测、切换和恢复。同 Zone 的保护规则保留。另测 Desktop、SSO、现有应用及入口回退。
4. 使用独立域名前分别核对 DNS、证书签发和续期、入站端口与流量归属。Zone 子域的成功不能证明任意自定义域名都能接入。多容器调度、公开 RPC、水龙头和 electrs 分别验收。
