"use strict";
const $ = id => document.getElementById(id);
const paired = document.documentElement.dataset.mode === "paired";
const demo = document.documentElement.dataset.mode === "demo";
const connecting = document.documentElement.dataset.mode === "connect";
const api = "/api/server/v1/snapshot";
const pages = {
  overview: ["概览", "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z"],
  node: ["节点连接", "M9 3h6v5H9z M3 16h6v5H3z M15 16h6v5h-6z M12 8v4 M6 16v-4h12v4"],
  data: ["数据服务", "M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0v12a8 3 0 0 0 16 0V6 M4 12a8 3 0 0 0 16 0"],
  site: ["网站与域名", "M3 12a9 9 0 1 1 18 0 9 9 0 1 1-18 0h18 M12 3c-5 5-5 13 0 18 5-5 5-13 0-18"],
  rpc: ["公共 RPC", "M7 7l-5 5 5 5 M17 7l5 5-5 5 M14 4l-4 16"],
  faucet: ["水龙头", "M12 2C9 7 5 10 5 14a7 7 0 0 0 14 0c0-4-4-7-7-12Z M9 14a3 3 0 0 0 3 3"],
  system: ["系统管理", "M3 7h4 M11 7h10 M3 17h10 M17 17h4 M7 4h4v6H7z M13 14h4v6h-4z"],
};
const paths = {
  shield: "M12 2l8 3v6q0 7-8 11-8-4-8-11V5z M8 12l3 3 5-6",
  arrow: "M5 12h14m-6-6 6 6-6 6", refresh: "M20 5v6h-6 M20 11a8 8 0 1 0-1 5",
  download: "M12 3v12m-5-5 5 5 5-5 M4 15v5h16v-5",
};
const health = {
  healthy: ["站点运行正常", "good"], degraded: ["部分服务需要关注", "warn"],
  failed: ["关键检查异常", "bad"], stale: ["快照已过期", "warn"], unprepared: ["尚未准备站点", "muted"],
};
const issues = {
  invalid: ["无法验证站点部署文件，请检查部署目录和清单。", "system"],
  changed: ["采集期间部署已变更，已丢弃本次观察。", "system"],
  check_missing: ["未获得入口检查结果，请核对采集环境。", "rpc"],
  upstream_failed: ["上游预检失败，入口检查已跳过。", "node"],
  visitor_failed: ["本站访问公布入口失败，请从外网复核。", "site"],
  local_failed: ["本机入口检查存在失败项。", "rpc"],
  containers: ["有服务未就绪或容器状态不可用。", "data"],
  overview_missing: ["未获得身份匹配的 Gateway 概览。", "node"],
  fork: ["同高度区块哈希不同，请复核链身份和索引。", "node"],
  index_gap: ["链头与索引高度差较大或索引高度缺失。", "data"],
  indexer: ["USDB Indexer 尚未就绪。", "node"],
  anchors: ["双链关联索引尚未就绪。", "data"],
  bitcoin_reads: ["Bitcoin 上游或本站地址查询能力需要核对。", "data"],
  esplora: ["可选 Esplora 来源检查未通过。", "data"],
  faucet: ["水龙头状态或链上余额需要核对。", "faucet"],
  stale: ["采集已超过两分钟。以下为历史数据，请检查采集进程。", "system"],
  unprepared: ["请先使用 usdb-explorer setup 和 prepare 准备站点。", "system"],
};
const serviceLabels = {gateway:"Gateway", backend:"Blockscout 后端", frontend:"Blockscout 前端", postgres:"PostgreSQL",
  redis:"Redis", proxy:"Nginx", faucet:"水龙头", "rpc-host":"RPC Host", "rpc-relay":"RPC Relay"};
const states = {
  PASSED:["通过","good"], FAILED:["失败","bad"], SKIPPED:["已跳过"], NOT_RUN:["未执行"],
  passed:["通过","good"], pending_no_transaction_sample:["待交易样本","info"], genesis_only:["仅创世块"],
  running:["运行中","good"], created:["已创建"], exited:["已退出","bad"], restarting:["重启中","warn"],
  paused:["已暂停","warn"], dead:["异常","bad"], removing:["移除中"], missing:["未发现","bad"],
  OK:["通过","good"], TIP_CHANGED:["链头变化","warn"], ESPLORA_WRONG_NETWORK:["网络不符","bad"],
  backfilling:["回填中","warn"], rechecking:["复核中","warn"],
  healthy:["健康","good"], unhealthy:["不健康","bad"], starting:["启动中","warn"], none:["未设探针"],
  limited:["范围受限","warn"], disabled:["未接入"], ready:["就绪","good"], syncing:["同步中","warn"], unavailable:["不可用","bad"],
  INSUFFICIENT_FUNDS:["余额不足","warn"], DAILY_BUDGET_EXHAUSTED:["预算用完","warn"], STARTING:["启动中","warn"],
  queued:["排队中"], pending:["已提交"], confirming:["确认中"], confirmed:["已确认","good"], failed:["失败","bad"],
};
let token = "", current = null, loading = false, generation = 0;
const esc = value => String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
const icon = key => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${pages[key]?.[1] || paths[key]}"/></svg>`;
const link = (key, label = "查看详情") => `<a href="#${key}">${label}${icon("arrow")}</a>`;
const pill = (label, color = "") => `<span class="pill ${color}">${label}</span>`;
const state = value => pill(...(states[value] || ["未观测"]));
const num = value => value == null ? "—" : value.toLocaleString("zh-CN");
const time = value => new Date(value * 1000).toLocaleString("zh-CN", {hour12:false});
const ms = value => value == null ? "—" : num(value) + " ms";

const metric = (title, value, note) => `<div><small>${title}</small><strong>${value}</strong><small>${note}</small></div>`;
const metrics = (...items) => `<section class="metrics">${items.join("")}</section>`;
const card = (title, body, more = "") => `<section><div class="heading"><h2>${title}</h2>${more}</div>${body}</section>`;
const list = rows => rows.map(([label, value]) => `<div class="row"><span>${label}</span><b>${value}</b></div>`).join("");
const pair = (a,b) => `<div class="pair">${a}${b}</div>`;
const hint = text => `<p class="hint">${text}</p>`;
const table = (cols, rows) => rows.length ? `<div class="scroll"><table><thead><tr>${cols.map(c=>`<th>${c}</th>`).join("")}</tr></thead>
  <tbody>${rows.map(row=>`<tr>${row.map(c=>`<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : hint("暂无观察记录");
const route = name => ({configured:"公布入口", loopback:"本机回环", lan:"局域网", "loopback-ipv6":"IPv6 回环",
  "host-ipv6":"IPv6 本机"}[name] || esc(name));
const siteOrigin = site => demo ? esc(site.origin) :
  `<a target="_blank" rel="noopener noreferrer" href="${esc(site.origin)}">${esc(site.origin)}${icon("arrow")}</a>`;

function alerts(active) {
  const priority = ["stale", "invalid", "changed", "upstream_failed", "visitor_failed", "fork", "unprepared"];
  const show = current.issues.filter(key => ["overview", "system"].includes(active)
    || issues[key][1] === active || priority.includes(key));
  const row = key => {
    const [label, page] = issues[key];
    return `<div class="alert">${label}${active === page ? "" : link(page, pages[page][0])}</div>`;
  };
  if (show.length <= 1 || active === "system") return show.map(row).join("");
  const top = priority.find(key => show.includes(key)) || show[0];
  return `<details class="notice"><summary>${issues[top][0]}<b>查看全部 ${show.length} 项</b></summary>
    ${show.map(row).join("")}</details>`;
}

function dashboard(doc) {
  const {site, overview:o, services, paths} = doc;
  const running = services.filter(s=>s.state === "running");
  const checked = paths.filter(r => r.status !== "SKIPPED");
  const [title, color] = health[current.health];
  const gap = o?.indexed == null ? "未取得可比高度" : o.head === o.indexed ? "与链头同高" :
    `${o.head > o.indexed ? "低于" : "高于"}链头 ${num(Math.abs(o.head-o.indexed))} 个区块`;
  return `<section class="hero"><div>${pill(site.network,"info")}<h2 class="${color}">${title}</h2>
    <div class="origin">${siteOrigin(site)}</div>${link("system","查看系统诊断")}</div></section>` +
    metrics(metric("USDB 链头",num(o?.head),"Gateway 概览"), metric("索引高度",num(o?.indexed),gap),
      metric("运行服务",services.some(s=>s.state !== "unknown") ? `${running.length} / ${services.length}` : "—","确认运行 / 预期服务"),
      metric("入口检查",checked.length ? `${checked.filter(r=>r.status==="PASSED").length} / ${checked.length}` : "—","通过 / 已检查")) +
    pair(card("核心服务", list(services.slice(0,5).map(s=>[serviceLabels[s.name],
      state(s.state === "running" && !["healthy","none"].includes(s.health) ? s.health : s.state)])),link("data","全部服务")),
      card("访问路径",list(paths.map(p=>[route(p.name),`${ms(p.duration_ms)} ${state(p.status)}`])) +
        hint("耗时包含整条路径的检查。从外网访问请另行验证。"),link("rpc","检查明细")));
}

function onboarding() {
  if (paired) return card("已接入的节点",hint("此处展示远端站点的节点检查结果。更换上游请在站点主机操作。"));
  const text = demo ? "使用合成样本预览接入流程。演示不会连接实际节点或写入文件。" :
    "在站点主机另开终端运行 usdb-explorer server connect，再按终端提示进入独立向导。";
  return card("接入节点",hint(text),demo ? '<button id="tryWizard" class="primary">体验接入向导</button>' : "");
}

function topology(site) {
  const step = (key, title, note) => `<div>${icon(key)}<div><strong>${title}</strong><small>${note}</small></div></div>`;
  const path = `<div class="topology">${step("overview",paired ? "OOD 管理端" : demo ? "演示控制台" : "本机控制台","只读快照")}
    ${icon("arrow")}${step("site","Explorer 站点",esc(site.origin))}
    ${icon("arrow")}${step("node","USDB 节点",site.rpc === "local-node" ? "与站点同机" : "外部 RPC")}</div>`;
  return card(fieldLabel("连接关系","node.mode"),path +
    `<div class="guides">在站点主机上更换来源${helpButton("guide.local","同机接入")}${helpButton("guide.private","私网接入")}</div>`,
    demo ? '<button id="tryWizard" class="primary">体验接入向导</button>' : "");
}

const optionalSource = active => active ? pill("已设来源","info") : pill("本站未接入 · 可选");
function connections({site, upstream:u, overview:o, bitcoin_reads:btc}) {
  const f = site.features;
  const legacy = /^v?0\.2\.15$/.test(site.release) && !f.bitcoin && !f.bh;
  return topology(site) + pair(card("USDB 上游",list([
    ["链 ID",site.chain_id],[fieldLabel("上游预检","upstream.status"),state(u?.status)],
    ...(u?.error ? [["错误类别",u.error]] : []),["预检耗时",ms(u?.duration_ms)],
    [fieldLabel("检查点","upstream.checkpoint"),num(u?.checkpoint)],
    [fieldLabel("历史状态","upstream.history"),u?.historical === "passed" ? pill("样本通过","good") : state(u?.historical)],
    [fieldLabel("交易追踪","upstream.trace"),state(u?.trace)]]) +
    hint(u?.trace === "pending_no_transaction_sample" ? "本次未找到已打包交易。等待交易打包后，再核验回执与追踪执行。" :
      "预检只验证本次样本。检查点与概览链头分别取样。")),
    card("Bitcoin 与双链数据",list([
      [fieldLabel("USDB Indexer","node.indexer"),optionalSource(f.indexer)],
      ["Indexer 状态",f.indexer ? state(o?.indexer) : "—"],["BTC 索引高度",num(o?.btc_height)],
      ["BTC 稳定高度",num(o?.btc_stable)],[fieldLabel("Bitcoin Core","node.bitcoin"),optionalSource(f.bitcoin)],
      [fieldLabel("余额历史 BH","node.bh"),optionalSource(f.bh)],
      ...(btc ? [["BH 读取检查",state(btc.bh)],["BH 稳定高度",num(btc.stable)]] : [])]) +
      hint("BTC 高度来自 Indexer。" + (legacy ? "站点 0.2.15 尚不支持直连 Core 和 BH。需要这两项能力时，请先升级站点。" :
        btc ? "Core 仅显示配置。BH 另核对稳定块与提交，查询范围见数据服务。" :
        "Core 和 BH 仅显示站点是否设置了来源，本次未单独检测。"))));
}

function business(doc,s) {
  if (s.state !== "running") return pill("暂无观察");
  const o = doc.overview;
  switch (s.name) {
    case "gateway": return o ? pill("概览身份通过","good") : pill("未取得概览","warn");
    case "backend": {
      if (o?.indexed == null) return pill("未取得高度","warn");
      if (o.match === "mismatch") return pill("同高哈希不符","bad");
      const gap = o.head - o.indexed;
      if (!gap) return o.match === "equal" ? pill("同高一致","good") : pill("哈希未比较");
      return pill(`${gap>0 ? "落后" : "高于链头"} ${num(Math.abs(gap))} 块`,Math.abs(gap)>1 ? "warn" : "");
    }
    case "proxy": {
      const visitor = doc.paths.find(p=>p.name==="configured");
      return visitor?.status === "PASSED" ? pill("入口通过","good") :
        visitor?.status === "FAILED" ? pill("入口失败","bad") : pill("入口未检查");
    }
    case "faucet": return doc.faucet?.status === "ready" && doc.faucet.balance == null ?
      pill("余额未取得","warn") : state(doc.faucet?.status);
    default: return pill("未单独检查");
  }
}

function serviceTable(doc) {
  const rows = doc.services;
  const covered = rows.filter(s=>["healthy","unhealthy","starting"].includes(s.health)).length;
  const tests = rows.map(s=>[serviceLabels[s.name],state(s.state),
    s.health === "none" && s.state !== "running" ? state("unknown") : state(s.health),business(doc,s)]);
  return card("容器与业务",`<div class="services">` +
    table(["服务",fieldLabel("进程状态","service.process"),fieldLabel("容器健康检查","service.health"),
      fieldLabel("业务观察","service.business")],tests) + "</div>" +
    hint("业务结果来自站点采样，可能涉及多个服务。未设探针的容器仍可正常提供服务。"),
    rows.length ? pill(`探针覆盖 ${covered} / ${rows.length}`,"info") : "");
}

function bitcoinCoverage({site, overview:o, bitcoin_reads:btc}) {
  const f = site.features;
  const present = flag => flag == null ? pill("未报告") : flag ? pill("已接入","info") : pill("未接入");
  const advertised = flag => flag == null ? pill("未验证") : flag ? pill("已声明","good") : pill("未声明");
  const rows = [["双链关联",state(btc?.indexer || o?.indexer),present(f.anchors),state(o?.anchors)],
    ["地址持证",state(btc?.indexer),present(btc?.enabled.miner_passes),advertised(btc?.gateway?.miner_passes)],
    ["稳定余额",state(btc?.bh),present(f.bh),advertised(btc?.gateway?.balance)],
    ["区块净变化",state(btc?.bh),present(f.bh),advertised(btc?.gateway?.balance_history)]];
  const bounds = btc?.stable == null ? "" : list([["BH 稳定高度",num(btc.stable)],
    ["余额起始高度",num(btc.balance_floor)],["历史起始高度",num(btc.history_floor)]]);
  return card(fieldLabel("Bitcoin 读取范围","data.reads"),
    table(["功能","上游检查","本站配置","本站网关"],rows) + bounds +
    hint("访客入口未验证。公开网站可以只开放部分能力，请在外部客户端核对。上游检查不会查询个人地址。"));
}

function dataPage(doc) {
  const {site, overview:o, esplora:e} = doc;
  return serviceTable(doc) + bitcoinCoverage(doc) + pair(card("Blockscout 索引",list([["USDB 链头",num(o?.head)],["可查询高度",num(o?.indexed)],
      [fieldLabel("区块哈希","data.match"),({equal:"同高一致", mismatch:"同高不一致",different_heights:"高度不同，未比较"})[o?.match] || "—"]])),
    card("扩展能力",list([[fieldLabel("双链关联","data.anchors"),site.features.anchors ? state(o?.anchors) : pill("未启用 · 可选")],
      ["关联覆盖至 USDB 高度",num(o?.through)],[fieldLabel("Esplora 来源","data.esplora"),site.features.esplora ? state(e?.status) : optionalSource(false)],
      ["Esplora BTC 高度",num(e?.height)]]) +
      hint("Esplora 检查核对来源的网络和链头一致性。与 Core 的同步情况需在托管实例单独验证。")));
}

function website({site, paths}) {
  return card("访客入口",list([["站点地址",siteOrigin(site)],["传输协议",site.origin.startsWith("https:") ? "HTTPS" : "HTTP"],
    ["反向代理",site.proxy==="bundled" ? "内置 Nginx" : "外部代理"],["暴露策略",site.exposure==="public" ? "公开" : "私有"],
    ["新版预览",site.features.preview ? pill("已启用","info") : pill("未启用")]])) +
    card("路径可达性",table(["访问路径","结果","检查耗时"],paths.map(p=>[route(p.name),state(p.status),ms(p.duration_ms)])) +
      hint("检查从部署主机发起。公网 DNS、端口映射和证书续期请分别验收。"),link("rpc","分项结果"));
}

function rpc({site, paths}) {
  return card("公共 RPC",list([["服务地址",esc(site.origin)+"/rpc"]]) +
    hint("RPC 探测核对 eth_chainId。API 探测区块列表。规范链检查使用上游检查点和可用交易样本。")) +
    card("分路径探测",table(["路径","RPC","索引 API","规范链","总耗时","首个错误"], paths.map(p=>[
      route(p.name),state(p.rpc),state(p.api),state(p.canonical),ms(p.duration_ms),p.error || "—"])) +
      hint("总耗时覆盖完整路径检查，包含可能的重试。当前未采集线上流量、配额和方法策略。"));
}

function faucet({site, faucet:f}) {
  if (!f) return card("测试网水龙头",hint(site.features.faucet ? "水龙头已配置，暂未获得运行数据。" : "此站点未启用测试网水龙头。"));
  return card("测试网水龙头",list([["服务状态",state(f.status)],["链上余额",f.balance == null ? "未取得" : f.balance+" USDB"],
    ["每日预算",f.daily_budget+" USDB"],["单次领取",f.claim_amount+" USDB"],["领取冷却",num(f.cooldown)+" 秒"]])) +
    card("最近领取",table(["提交时间","金额","状态"],f.claims.map(j=>[time(j.at),j.amount+" USDB",state(j.status)])) +
      hint("最多展示最近 5 笔，已隐藏领取地址与交易标识。"));
}

function system(doc) {
  return (paired ? grantCard() : "") + card("部署与资源", list([["采集工具",esc(doc.tool)],["已准备版本",esc(doc.site?.release || "—")],
    ["部署目录分区可用",doc.disk_free_bytes == null ? "—" : (doc.disk_free_bytes / 2**30).toFixed(1)+" GiB"],
    ["配置内存预算",doc.site ? num(doc.site.memory_gib)+" GiB" : "—"],["快照时间",time(doc.captured_at)],
    ["数据模式",demo ? "独立演示" : paired ? "远程只读" : "本机采集"]])) +
    (paired ? "" : card("安装与恢复",hint("在站点主机的终端中操作。以下安装和升级命令只生成计划，自定义部署请指定配置和状态目录。") +
      list([["新站预检","usdb-explorer server install"], ["升级预检","usdb-explorer server upgrade"],
        ["查看配置备份","usdb-explorer server backups"]]) +
      hint("维护前单独备份数据库和水龙头等数据卷。配置备份只包含当前部署文件和凭据。"))) +
    card("诊断报告",hint("下载当前只读快照和诊断结果。报告包含访客地址、网络、版本、容量和领取摘要，请仅向可信运维人员提供。") +
      `<button class="primary" id="download">${icon("download")}导出诊断 JSON</button>`);
}

const views = {overview:dashboard, node:connections, data:dataPage, site:website, rpc, faucet, system};
function render() {
  const key = Object.hasOwn(views, location.hash.slice(1)) ? location.hash.slice(1) : "overview";
  $("title").textContent = pages[key][0];
  document.title = pages[key][0] + " · USDB Explorer Server";
  document.querySelectorAll("nav a").forEach(a=>{
    if (a.hash === "#" + key) {
      if (!a.hasAttribute("aria-current")) a.scrollIntoView({block:"nearest",inline:"nearest"});
      a.setAttribute("aria-current","page");
    } else a.removeAttribute("aria-current");
  });
  if (!current) return;
  const doc = current.snapshot;
  $("time").textContent = "采集于 " + time(doc.captured_at);
  const focused = document.activeElement.id;
  const topic = document.activeElement.dataset.help;
  const expanded = document.querySelector(".notice[open]")?.dataset.page === key;
  const view = doc.site || key === "system" ? views[key](doc) : key === "node" ? onboarding() :
    card(health[current.health][0],hint("本次没有可展示的站点观察。") + link("system","查看部署与诊断"));
  $("content").classList.toggle("stale", current.health === "stale");
  $("content").innerHTML = alerts(key) + view;
  if (paired) bindGrant();
  $("tryWizard")?.addEventListener("click",()=>openWizard(demoOptions()));
  const details = document.querySelector(".notice");
  if (details) {
    details.dataset.page = key;
    details.open = expanded;
  }
  if (topic) document.querySelector(`button[data-help="${topic}"]`)?.focus({preventScroll:true});
  if (focused === "download") $("download")?.focus({preventScroll:true});
  $("download")?.addEventListener("click",()=>{
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(current,null,2)], {type:"application/json"}));
    a.download = `explorer-${current.mode}-${doc.captured_at}.json`;
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  });
}

function login(message = "") {
  closeHelp();
  closeWizard();
  generation++;
  token = "";
  current = null;
  loading = false;
  $("refresh").disabled = false;
  $("content").replaceChildren();
  $("time").textContent = "";
  $("app").hidden = true;
  $("auth").hidden = false;
  $("error").textContent = message;
  $("secret").value = "";
  $("secret").focus();
}

async function refresh() {
  if (loading || (!demo && !token)) return;
  loading = true;
  const request = ++generation;
  $("refresh").disabled = true;
  $("scenario").disabled = true;
  try {
    const response = await fetch(connecting ? connectApi : api + (demo ? "/" + $("scenario").value : ""), {
      headers:demo ? {} : {Authorization:"Bearer " + token}, cache:"no-store", redirect:"error", signal:AbortSignal.timeout(8000)
    });
    if (request !== generation) return;
    if (response.status === 401) return login("口令不正确或已失效，请检查启动终端。");
    if (!response.ok && (connecting || response.status !== 503)) throw new Error();
    const data = await response.json();
    if (request !== generation) return;
    $("auth").hidden = true;
    $("app").hidden = false;
    if (!response.ok) throw new Error();
    if (connecting) return openWizard(data);
    if (JSON.stringify(data) !== JSON.stringify(current) || !$("content").childElementCount) {
      current = data;
      render();
    }
  } catch {
    if (request !== generation) return;
    if (connecting || !$("auth").hidden) return login("无法连接本机管理服务，请检查后重试。");
    closeHelp();
    current = null;
    $("time").textContent = "";
    render();
    $("content").innerHTML = card("无法读取快照",hint("请检查管理服务、快照文件和权限，运行 usdb-explorer server collect 后刷新。"));
  } finally {
    if (request === generation) {
      loading = false;
      $("refresh").disabled = false;
      $("scenario").disabled = !$("wizard").hidden;
    }
  }
}

document.querySelector("nav").innerHTML = Object.entries(pages).map(([key,[name]])=>
  `<a href="#${key}">${icon(key)}${name}</a>`).join("");
$("shield").innerHTML = icon("shield");
$("refresh").innerHTML = icon("refresh") + "刷新";
$("demo").hidden = !demo;
$("logout").hidden = demo;
bindHelp();
if (paired) startPairing();
else {
  $("login").onsubmit = event => {
    event.preventDefault();
    if (loading) return;
    token = $("secret").value.trim();
    $("secret").value = "";
    refresh();
  };
  $("logout").onclick = ()=>login();
  $("scenario").onchange = refresh;
  $("refresh").onclick = refresh;
  window.addEventListener("hashchange",()=>{
    if (!connecting) { closeWizard(); render(); window.scrollTo(0,0); }
  });
  window.addEventListener("pagehide",()=>{ if (!demo) login(); });
  if (demo) refresh();
  else {
    if (connecting) {
      $("loginHint").textContent = "输入 server connect 启动终端中的临时口令，检查节点并生成独立配置草稿。";
      $("title").textContent = "节点接入向导";
      document.title = "节点接入 · USDB Explorer Server";
      document.querySelector(".foot").textContent = "本机接入 · 仅生成草稿";
      document.querySelector(".brand").removeAttribute("href");
    }
    login();
  }
  if (!demo && !connecting) {
    setInterval(()=>{if (!document.hidden) refresh();},30000);
    document.addEventListener("visibilitychange",()=>{if (!document.hidden) refresh();});
  }
}
