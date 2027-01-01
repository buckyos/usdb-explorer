"use strict";
// Loaded alongside console.js. Only connect mode has access to the onboarding API.
const connectApi = "/api/server/v1/connect";
const stepLabels = ["连接节点", "核对能力", "生成草稿"];
const capabilities = {
  identity: ["USDB 网络身份", "链 ID、网络 ID、创世哈希、同步及各路径检查点"],
  history: ["历史状态", "余额、合约代码与 eth_call 取样"],
  trace: ["交易追踪", "交易回执和两种 callTracer 调用"],
  canonical: ["规范链复核", "复核采样期间的检查点和区块"],
  indexer: ["USDB Indexer", "网络、激活注册表、经济视图和查询就绪状态"],
  bh: ["Balance History", "主网、稳定高度、提交记录和可查询下界"],
  bitcoin: ["Bitcoin Core", "主网创世、同步、区块头和可用索引"],
  bitcoin_bh: ["Bitcoin 与 BH 一致性", "对比 Core 与 BH 在同一稳定高度的区块哈希"],
};
const remedy = {
  PRIVATE_ONLY:"外部地址需使用私网 IP，域名须通过 HTTPS 访问且只解析到私网。",
  LOCAL_ONLY:"同机模式只支持 HTTP 回环地址。",
  INVALID_ENDPOINT:"请检查地址和路径，移除用户信息、查询参数及片段。",
  INVALID_CONFIG:"配置与现有设置不兼容。请检查同机或外部模式、BH 和 Core 的协议，以及终端所选配置。",
  INVALID_FIELDS:"请核对地址和输入内容。",
  SOURCE_CHANGED:"部署或源配置已经变化。请重启接入向导，重新核对。",
  BUSY:"已有检查正在进行，请稍后再试。",
  RECHECK_REQUIRED:"本次结果已过期或已被更新。请返回重新检查。",
  OUTPUT_EXISTS:"目标文件已存在。请在终端使用 --output 指定新的文件。",
  UNSAFE_OUTPUT:"请检查输出目录的所有者和写权限。",
  INDEXER_REQUIRED:"现有双链关联或矿工证查询依赖 Indexer，请保留此来源。",
  CORE_PAIR_REQUIRED:"请从启动终端指定 Core 地址和专用凭据文件。",
  REVIEW_LIMITS:"请先核对并确认能力限制。",
  TRACING_UNAVAILABLE:"请检查节点私有 tracing 配置和代理方法权限。",
  TRACER_UNSUPPORTED:"节点需要支持 callTracer。",
  TRACING_TIMEOUT:"追踪超时，请检查节点负载后重试。",
  HISTORICAL_STATE_UNAVAILABLE:"该高度的历史状态不可用。请核对归档配置与已保留的历史范围。",
  CHAIN_MISMATCH:"链 ID、网络 ID 或创世哈希不匹配，请检查各条上游路径。",
  CHAIN_SYNCING:"节点尚未同步完成，请等待同步后重试。",
  CHECKPOINT_MISMATCH:"检查点不可用或不同路径的区块哈希不一致，请核对来源后重试。",
  INDEXER_NETWORK:"Bitcoin 网络或激活注册表不匹配。",
  INDEXER_INCOMPATIBLE:"请核对 Indexer 版本、功能与经济视图。",
  BH_NETWORK:"余额历史服务需要连接 Bitcoin 主网。",
  BH_CHANGED:"区块承诺已变化，请重新检查。",
  BTC_NETWORK:"Bitcoin Core 网络或创世哈希不匹配。",
  BTC_HEADER:"请检查 Bitcoin 区块头及其确认状态。",
  BTC_BEHIND_BH:"Core 尚未到达 BH 的稳定高度，请等待同步完成。",
  BTC_BH_MISMATCH:"Core 与 BH 的区块哈希不同，请核对稳定高度并重新检查。",
  BTC_CHANGED:"Bitcoin 链头已变化，请重试。",
  CORE_AUTH_FILE:"请核对专用凭据文件格式和读取权限。",
  RPC_AUTH:"服务拒绝访问，请检查私网授权。",
  RPC_TLS:"TLS 验证失败，请核对主机名与证书。",
  RPC_TIMEOUT:"探测超时，请检查负载或网络后重试。",
  RPC_CONNECTION_REFUSED:"连接被拒绝，请核对监听地址和端口。",
  RPC_DNS:"地址解析失败，请核对内网 DNS。",
  SAMPLE_ABOVE_HEAD:"固定历史样本高于链头，请检查源配置。",
};
let wizardSession = null;

function demoOptions() {
  return {network:"usdb-testnet-v1",chain_id:202610030,deployment_id:"explorer-demo",existing:false,core_bound:true,
    fields:{mode:"local-node",read_url:"http://127.0.0.1:8545",trace_url:"",broadcast_url:"",reference_url:"",
      indexer_url:"http://127.0.0.1:28020",balance_history_url:"http://127.0.0.1:28010",bitcoin:true}};
}

function demoResult(fields) {
  const limited = $("scenario").value === "degraded";
  const checks = {identity:{status:"passed"}, history:{status:"passed",height:479656},
    trace:{status:limited?"pending_no_transaction_sample":"passed"},canonical:{status:"passed",height:479912},
    indexer:fields.indexer_url?{status:limited?"syncing":"passed",height:964285,stable:964279}:{status:"disabled"},
    bh:fields.balance_history_url?{status:"passed",height:964279,balance_floor:963800,history_floor:963800}:{status:"disabled"},
    bitcoin:fields.bitcoin?{status:"passed",height:964285,pruned:false,txindex:"ready"}:{status:"disabled"}};
  if (fields.bitcoin && fields.balance_history_url) checks.bitcoin_bh={status:"passed",height:964279};
  return {status:limited?"limited":"ready",checks};
}

function closeWizard() {
  wizardSession = null;
  $("wizard").hidden = true;
  $("wizard").replaceChildren();
  $("content").hidden = connecting;
  $("refresh").hidden = connecting;
  $("scenario").disabled = false;
  if (demo) $("title").textContent = pages.node[0];
}

function openWizard(options) {
  $("content").hidden = true;
  $("wizard").hidden = false;
  $("refresh").hidden = true;
  $("scenario").disabled = true;
  $("title").textContent = "节点接入向导";
  const session = {options,fields:{...options.fields}};
  wizardSession = session;
  wizardStep(session,0);
}

function stepNav(step) {
  return stepLabels.map((name,i)=>`<li ${step===i?'aria-current="step"':""} class="${step>i?"done":""}">
    <span>${step>i?"✓":i+1}</span>${name}</li>`).join("");
}

function wizardStep(session, step) {
  const {options:o,fields:f,result} = session;
  const nav = `<ol class="steps">${stepNav(step)}</ol>`;
  if (connecting) document.querySelector("nav").innerHTML = nav;
  const intro = `<div class="wiz-top"><div>${pill(esc(o.network),"info")}<span>链 ID ${o.chain_id}</span></div>
    ${demo?'<button id="dismiss">关闭演示</button>':pill(o.existing?"已有部署":"新建部署")}</div>`;
  const footer = `<div id="wizError" role="alert" hidden></div>`;
  const buttons = (next,back=true) => `<div class="wiz-buttons">${back?'<button id="back" type="button">上一步</button>':""}
    ${next?`<button id="next" class="primary" type="submit">${next}${icon("arrow")}</button>`:""}</div>`;
  let html;
  if (step===0) {
    const field = (name,title,placeholder,required=false) => `<label class="field">${title}
      <input name="${name}" type="url" value="${esc(f[name])}" placeholder="${placeholder}" maxlength="512"
        ${required?"required":""} autocomplete="off" spellcheck="false"></label>`;
    const mode = (key,title,text) => `<label class="mode"><input type="radio" name="mode" value="${key}" ${f.mode===key?"checked":""}>
      <span><b>${title}</b><small>${text}</small></span></label>`;
    const advanced = f.trace_url || f.broadcast_url || f.reference_url;
    html = card("选择连接方式",
      `<div class="mode-grid">${mode("local-node","同机节点","通过回环地址访问") }${mode("external","私网节点","连接另一台主机")}</div>
      <p id="modeHint" class="hint"></p>
      ${field("read_url","USDB 读取 RPC","http://127.0.0.1:8545",true)}
      <details class="advanced" ${advanced?"open":""}><summary>独立追踪、广播与参考路径</summary>
        ${field("trace_url","追踪 RPC","默认使用读取 RPC")}
        ${hint("Blockscout 通过追踪 RPC 批量读取历史余额。独立代理也需允许 eth_getBalance。")}
        ${field("broadcast_url","广播 RPC","仅核对链身份，不发送交易")}
        ${field("reference_url","参考 RPC","可选，用于交叉核对检查点")}
      </details>`) +
      card("双链数据来源", `<div class="mode-grid">
        ${field("indexer_url","USDB Indexer", "留空关闭",o.anchors || o.passes)}
        ${field("balance_history_url","余额历史 BH","可选，留空关闭")}</div>
        ${o.anchors || o.passes ? hint("当前配置的双链关联或矿工证查询需要 Indexer。"):""}
        <label class="check"><input type="checkbox" name="bitcoin" ${f.bitcoin?"checked":""} ${o.core_bound?"":"disabled"}>检查 Bitcoin Core</label>
        ${hint(o.core_bound?"使用启动时绑定的地址与专用凭据。取消勾选将从草稿移除 Core 来源。":
          "需要时在启动终端指定 --bitcoin-url 和 --bitcoin-auth-file。无需在页面输入口令。")}`) +
      hint(`${o.pinned?"保留源配置中的固定样本。":""}${demo?"演示使用合成结果，不访问填写的地址。":"只向你有权限使用的节点发起只读检查。不修改节点或站点。"}`) + buttons("检查能力",false);
  } else if (step===1) {
    const status = result.status;
    html = card(status==="blocked"?"节点暂不满足接入要求":status==="limited"?"可以接入，部分能力受限":"节点检查通过",
      (status==="blocked"?hint("请修正失败路径后重新检查。可清空不需要的可选来源，网络不匹配的来源不能写入草稿。"):"") +
      Object.entries(result.checks).map(([key,row])=>capabilityRow(key,row)).join("") +
      hint("历史状态只核对采样高度。未发现交易时，调用追踪仍需在交易上链后复核。此次检查不发送交易，也不证明全量归档覆盖。")) +
      buttons(status==="blocked"?null:"核对草稿");
  } else if (step===2) {
    const entries = [["部署标识",esc(o.deployment_id)],["节点模式",f.mode==="local-node"?"同机节点":"私网节点"],
      ["读取 RPC",esc(f.read_url)],["追踪 RPC",esc(f.trace_url)||"同读取 RPC"],["广播 RPC",esc(f.broadcast_url)||"同读取 RPC"],
      ["参考 RPC",esc(f.reference_url)||"未配置"],["Indexer",esc(f.indexer_url)||"未配置"],
      ["余额历史",esc(f.balance_history_url)||"未配置"],["Bitcoin Core",f.bitcoin?"已绑定":"未配置"]];
    const limited = result.status === "limited";
    html = card("核对节点配置", list(entries) + hint("沿用站点入口、部署标识和其他策略。草稿只写入启动终端指定的新文件，需手动应用。") +
      (limited?`<label class="check"><input id="ack" type="checkbox" required>我已核对受限能力，并接受当前配置</label>`:"")) +
      buttons(demo?"完成演示":"保存配置草稿");
  } else {
    html = card(demo?"演示完成":"配置草稿已保存",hint(demo?"未连接真实节点，也未写入文件。":
      "请回到启动终端查看文件位置。草稿包含私网地址，请妥善保管。当前站点和节点仍按原配置运行。") +
      (demo?"":hint("可使用 usdb-explorer server discover --config &lt;草稿路径&gt; 再次核对。部署前先检查入口设置。")) +
      '<button type="button" class="primary" id="finish">完成</button>');
  }
  $("wizard").innerHTML = intro + `<div class="inline-steps">${nav}</div><form id="nodeForm" autocomplete="off">${html}${footer}</form>`;
  $("dismiss")?.addEventListener("click",closeWizard);
  $("finish")?.addEventListener("click",()=>demo?closeWizard():login("草稿已保存，请关闭启动终端中的向导。"));
  $("back")?.addEventListener("click",()=>wizardStep(session,step-1));
  const form = $("nodeForm");
  if (step===0) bindModes(form);
  form.onsubmit = async event => {
    event.preventDefault();
    if (session.busy || step===3) return;
    if (step===1) {
      if (result.status!=="blocked") wizardStep(session,2);
      return;
    }
    if (step===0) {
      session.fields = Object.fromEntries(new FormData(form));
      session.fields.bitcoin = form.elements.bitcoin.checked;
    }
    const next = $("next");
    const label = next.innerHTML;
    session.busy = true;
    for (const control of form.elements) control.disabled = true;
    $("wizError").hidden = true;
    next.textContent = step===0?"正在检查…":"正在保存…";
    try {
      if (step===0) session.result = demo ? demoResult(session.fields) : await connectRequest("probe",session.fields);
      if (step===2 && !demo) await connectRequest("save",{review:result.review,accept_limited:Boolean($("ack")?.checked)});
      if (session===wizardSession) wizardStep(session,step+1);
    } catch (error) {
      if (session!==wizardSession) return;
      for (const control of form.elements) control.disabled = false;
      if (step===0) form.elements.bitcoin.disabled = !o.core_bound;
      next.innerHTML = label;
      $("wizError").textContent = remedy[error.message] || "请求未完成。请先检查终端和目标文件，再重试。";
      $("wizError").hidden = false;
    } finally {
      session.busy = false;
    }
  };
  window.scrollTo(0,0);
}

function bindModes(form) {
  const values = form.elements;
  const hintText = mode => mode==="local-node"?"同机来源使用 HTTP 回环地址。请勿填写管理端口、私钥或带口令的 URL。":
    "外部来源使用私网 IP 或仅解析到私网的 HTTPS 域名。BH 和 Core 必须使用 HTTPS。";
  let previous = values.mode.value;
  const stored = {"local-node": {read_url:"http://127.0.0.1:8545",indexer_url:"http://127.0.0.1:28020"}};
  $("modeHint").textContent = hintText(previous);
  for (const radio of values.mode) radio.onchange = ()=>{
    const mode = values.mode.value;
    stored[previous] = Object.fromEntries(new FormData(form));
    for (const input of form.querySelectorAll('input[type="url"]')) input.value = stored[mode]?.[input.name] || "";
    previous = mode;
    $("modeHint").textContent = hintText(mode);
  };
}

function capabilityRow(key,row) {
  const [name,description] = capabilities[key];
  const info = [description];
  if (row.height != null) info.push("高度 " + num(row.height));
  if (row.stable != null) info.push("稳定高度 " + num(row.stable));
  if (row.balance_floor != null) info.push("余额下界 " + num(row.balance_floor), "历史下界 " + num(row.history_floor));
  if (row.pruned != null) {
    const tx = {ready:"就绪",disabled:"未启用",syncing:"同步中",unavailable:"不可用",not_checked:"未检查"};
    info.push(row.pruned?"已裁剪":"未裁剪","交易索引 " + tx[row.txindex]);
  }
  if (row.code) info.push(esc(row.code),remedy[row.code] || "请检查接口、权限和响应格式。");
  const badge = ({disabled:pill("未配置"),not_run:pill("未执行"),limited:pill("受限","warn")})[row.status] || state(row.status);
  return `<div class="capability"><div><b>${name}</b><small>${info.join(" · ")}</small></div>${badge}</div>`;
}

async function connectRequest(action,body) {
  const response = await fetch(connectApi+"/"+action,{method:"POST",cache:"no-store",redirect:"error",
    headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify(body),signal:AbortSignal.timeout(65000)});
  if (response.status===401) login("口令已失效，请检查启动终端。");
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}
