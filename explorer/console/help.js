"use strict";

// Stable topic keys are local to the client. No links or HTML come from the snapshot.
function guide(title,source) {
  return [title,source,
    "在支持接入向导的站点主机上运行 usdb-explorer server connect（0.2.15 需先升级）。按终端提示打开本机向导，检查能力后保存草稿。",
    "已有站点用 usdb-explorer server upgrade --config <草稿路径> 预览。核对差异后另行确认应用。管理端不会代为写入。"];
}
const topics = {
  "guide.local": guide("同机接入","选择同机节点，填写站点主机上的回环 RPC。按需接入 Indexer、Core 和 BH。"),
  "guide.private": guide("私网接入","选择私网节点，使用受限内网地址。仅允许站点访问，远端 Core 和 BH 必须使用 HTTPS。应用后还需确认容器可达。"),
  "node.mode": ["节点接入方式", "同机指 Explorer 站点与 USDB 节点在同一台主机。管理端可以在另一台 OOD 上。",
    "站点上报的是 RPC 接入模式，不包含节点的私网地址。外部模式也可能使用私网代理。",
    "切换节点需要在站点主机上生成配置草稿。只读授权无法更改连接。"],
  "node.indexer": ["USDB Indexer", "为站点提供 BTC 索引进度、稳定高度和双链数据。",
    "接入取自站点配置，就绪状态与高度来自 Gateway 概览。稳定高度是 Indexer 认可的稳定边界。",
    "同步中可先观察高度是否推进。缺少样本时检查 Indexer 和 Gateway 的连接。"],
  "node.bitcoin": ["Bitcoin Core", "直连可支持 BTC 区块、交易、网络统计和锚点核验。按功能选用。",
    "这里只看站点有无直接来源。Indexer 有 BTC 高度，也无法证明站点可以直连 Core。",
    "需要时用专用只读账号在站点向导中检查同步、裁剪和交易索引。跨机连接使用受限私网和 HTTPS。"],
  "node.bh": ["余额历史 BH", "Balance History 为 BTC 地址提供稳定余额、历史和资金流数据。",
    "接入取自站点配置。读取检查另核对主网、稳定区块及提交，旧版采集器可能只报告配置。",
    "需要时在站点向导里检查稳定高度、历史范围和区块哈希。跨机连接使用受限私网和 HTTPS。"],
  "upstream.status": ["上游预检", "检查站点所依赖的 USDB RPC 能否提供查询和交易追踪。",
    "核对网络身份、创世块、同步标记和可用样本。预检耗时只覆盖本次检查。",
    "失败时先在站点终端运行 usdb-explorer preflight。即使预检通过，也应分别查看访客入口和索引进度。"],
  "upstream.checkpoint": ["检查点", "用于比较不同访问路径在同一高度的区块哈希。",
    "预检选定一个高度，入口检查再与它对照。概览链头来自另一次采样，可能已经前进。",
    "高度不同可等待下次采样。同高哈希不一致时，核对网络、上游与索引所在分支。"],
  "upstream.history": ["历史状态", "检查较早区块上的余额、合约代码和调用结果。",
    "按指定高度取样，默认从链头回退 256 块，最低到创世块。通过只证明样本可查。",
    "仅创世块时等链推进。需要验证更早的历史时，在站点上指定历史高度并重新预检。"],
  "upstream.trace": ["交易追踪", "内部交易等详情依赖节点执行 callTracer。",
    "优先使用指定交易，否则从最近 32 块取样。待样本表示尚未验证已打包交易的回执与追踪执行。",
    "等待交易打包后重查，或在站点配置 rpc.transaction 指向较早的规范链交易，再重新准备站点。"],
  "service.process": ["进程状态", "表示采集时 Docker 看到的容器状态。",
    "运行中只说明容器进程存在。重启中、已退出和未观测需要分别排查。",
    "先核对容器日志和采集器的 Docker 访问权限，再看容器健康检查和业务结果。"],
  "service.health": ["容器健康检查", "由 Docker 定期在容器内执行，检查进程响应或依赖就绪情况。",
    "覆盖数只统计返回健康、不健康或启动中的容器。未设探针表示运行中没有健康检查结果，旧部署可能尚未包含探针。未知状态不计入覆盖。",
    "先看业务结果和容器日志。新增探针需升级站点镜像并重新准备部署。仅升级管理端不会更改容器。"],
  "service.business": ["业务观察", "复用这次站点采集的跨服务结果。各项独立取样，无法据此定位某个容器的故障。",
    "Gateway 核对概览网络身份，后端比较索引与链头，Nginx 行引用公布入口，水龙头参考状态与链上余额。其他服务没有独立业务样本。",
    "入口异常请查看公共 RPC 分项。余额未取得时检查水龙头上游。外网可达性需要另行验证。"],
  "data.match": ["区块哈希", "比较 USDB 链头和 Blockscout 可查询的最新区块。",
    "只有高度相同才比较哈希。采样时可能刚好产生新区块。",
    "连续落后请核对后端索引进度。同高不一致请检查链分支，避免继续依赖异常索引。"],
  "data.reads": ["Bitcoin 读取范围", "双链关联和持证取自 Indexer。稳定余额和区块净变化由 BH 提供。",
    "上游检查验证就绪与数据范围，本站配置表示选择的来源，本站网关列取自同一份身份匹配的概览。旧快照没有提供的项会留空。",
    "访客网站独立决定开放范围。请从访客域名查询一份公开样本，核对持证与两个历史窗口。"],
  "data.anchors": ["双链关联", "按区块将 USDB 与 Bitcoin 的锚点关联起来。",
    "站点启用后，由 Gateway 报告可用状态与覆盖到的 USDB 高度。",
    "回填或复核时观察覆盖进度。如果停滞，检查 Indexer 和锚点数据源。"],
  "data.esplora": ["Esplora 来源", "提供 BTC 地址相关的扩展查询。",
    "采集器检查来源的网络和链头一致性。结果只覆盖本次取样。",
    "未接入时可继续使用其他数据。需要该功能时，在来源主机检查索引与 Core 的同步进度。"],
};

function helpButton(key, label = "") {
  const title = topics[key][0];
  return `<button type="button" data-help="${key}" aria-haspopup="dialog" aria-label="${label || title + "说明"}"
    class="${label ? "guide" : "info-button"}">${label || '<svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="8"/><path d="M10 9v5m0-8v.2"/></svg>'}</button>`;
}
const fieldLabel = (label,key) => `<span class="with-help">${label}${helpButton(key)}</span>`;
function closeHelp() {
  $("help").close();
}

function bindHelp() {
  const dialog = $("help");
  $("content").addEventListener("click",event=>{
    const key = event.target.closest("button[data-help]")?.dataset.help;
    if (!Object.hasOwn(topics,key)) return;
    const [title,meaning,evidence,action] = topics[key];
    $("helpTitle").textContent = title;
    const labels = key.startsWith("guide.") ? ["选择来源","检查并保存","预览变更"] : ["用途","本站如何判断","下一步"];
    const body = $("helpBody");
    body.replaceChildren();
    [meaning,evidence,action].forEach((text,i)=>{
      const heading = document.createElement("h3"), p = document.createElement("p");
      heading.textContent = labels[i];
      p.textContent = text;
      body.append(heading,p);
    });
    dialog.dataset.topic = key;
    dialog.showModal();
    dialog.scrollTop = 0;
  });
  $("dismiss").onclick = closeHelp;
  dialog.addEventListener("close",()=>{
    // Refresh can replace the original opener while the modal is open.
    if (!dialog.open) document.querySelector(`button[data-help="${dialog.dataset.topic}"]`)?.focus({preventScroll:true});
  });
  window.addEventListener("hashchange",closeHelp);
  window.addEventListener("pagehide",closeHelp);
}
