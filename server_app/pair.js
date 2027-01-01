"use strict";
// Only staged in the owner-only Server App. No invitation or session survives page navigation.
const pairingApi = "/api/server/v1/";
let grant = null, timer, expireTimer, busy = false, serial = 0, retry = false;
const pairingErrors = {
  LOGIN_REQUIRED:"登录已失效。请在 BuckyOS 重新登录后重试。",
  OWNER_REQUIRED:"只有安装此应用的所有者可以查看站点。",
  SESSION_CHANGED:"会话已变更，请重新载入。",
  AUTH_UNAVAILABLE:"暂时无法验证 BuckyOS 登录，请稍后重试。",
  INVITATION_INVALID:"邀请码无效、已使用或过期，请向站点管理员重新申请。",
  ALREADY_PAIRED:"已有连接，请刷新检查授权状态。",
  GRANT_INVALID:"授权已失效，请重新接入。",
  SNAPSHOT_STALE:"站点快照已过期，请检查远端采集器。",
  SNAPSHOT_UNAVAILABLE:"未能读取站点快照，请检查远端采集器和文件权限。",
  PAIRING_UNAVAILABLE:"应用运行环境缺少 OpenSSL 或 Linux 内存文件支持，请联系 OOD 管理员。",
  BUSY:"另一个窗口正在更新连接，请稍后重试。",
};

function clearPrivate() {
  closeHelp();
  serial++;
  clearTimeout(timer);
  clearTimeout(expireTimer);
  busy = false;
  current = grant = null;
  $("content").replaceChildren();
  $("time").textContent = "";
  $("app").hidden = $("auth").hidden = true;
  $("login").replaceChildren();
}

function grantCard() {
  return card("只读授权",list([["站点服务",esc(grant.host)+":"+grant.port],
    ["BuckyOS 所有者",esc(grant.owner)],["可读范围","站点状态与脱敏诊断"],
    ["授权到期",time(grant.expires)],["授权编号",esc(grant.id)]]) +
    '<details class="keys"><summary>核对证书指纹</summary>'+keys(grant)+'</details>' +
    '<button id="disconnect" type="button">断开并撤销授权</button>');
}

function keys(info) {
  return '<div class="proof">Server CA · SHA-256<code>'+esc(info.ca_sha256)+'</code></div>' +
    (info.fingerprint ? '<div class="proof">App 客户端 · SHA-256<code id="fingerprint">'+esc(info.fingerprint)+'</code></div>' : "");
}

function bindGrant() {
  $("disconnect")?.addEventListener("click",()=>{
    if (confirm("撤销这台 App 的读取权限？站点会继续运行，重新连接需要新邀请码。"))
      syncPair("disconnect",{id:grant.id});
  });
}

function showPair(title, text, fields = "", action = "重新检查") {
  closeHelp();
  $("app").hidden = true;
  $("auth").hidden = false;
  $("content").replaceChildren();
  current = null;
  $("login").innerHTML = '<div class="pair-brand"><img src="/mark.svg" alt="" width="44" height="44">'+
    '<strong>USDB Explorer Server<small>BUCKYOS</small></strong></div><h1>'+esc(title)+'</h1><p>'+esc(text)+'</p>'+
    fields+'<button class="primary" id="reviewPair">'+esc(action)+'</button>';
}

function displayPair(data, message) {
  clearTimeout(expireTimer);
  const until = [data.session_expires];
  const samePending = grant?.state === "pending" && grant.id === data.id &&
    grant.fingerprint === data.fingerprint && grant.expires === data.expires;
  grant = data;
  const state = data.state;
  retry = false;
  if (state === "active" || state === "pending") until.push(data.expires);
  if (state === "active") {
    until.push(data.report.snapshot.captured_at+120);
    $("auth").hidden = true;
    $("login").replaceChildren();
    $("app").hidden = false;
    if (JSON.stringify(current) !== JSON.stringify(data.report) || !$("content").childElementCount) {
      current = data.report;
      render();
    }
  } else if (state === "pending") {
    // A background poll must not interrupt selection of the fingerprint.
    if (!samePending) {
      showPair("等待站点批准","将下方客户端指纹与站点终端逐字核对。管理员批准后，页面会自动打开。",
        list([["授权编号",esc(data.id)],["申请时长",data.hours+" 小时"],["等待截止",time(data.expires)]])+
        keys(data)+'<button type="button" id="disconnect">取消申请</button>',"检查审批结果");
      bindGrant();
    }
  } else {
    const title = state === "revoked" ? "站点已撤销授权" : state === "expired" ? "授权已到期" : "连接已有站点";
    showPair(title,message || "先核对站点地址和 CA 指纹，再输入站点管理员提供的一次性邀请码。",
      list([["站点服务",esc(data.host)+":"+data.port],["所有者",esc(data.owner)],["授权范围","仅读取站点快照"]]) +
      keys(data) + '<label for="invite">一次性邀请码</label><input id="invite" type="password" spellcheck="false" '+
      'autocomplete="off" maxlength="93" required placeholder="由 server pair invite 生成">',"提交配对申请");
  }
  const delay = Math.min(...until)*1000-Date.now();
  if (delay <= 0) return invalidate("会话或快照已到期，请重新检查。");
  expireTimer = setTimeout(()=>invalidate("会话或授权已到期，请重新检查。"), Math.min(delay, 2147483647));
  if (state === "active" || state === "pending") timer = setTimeout(()=>syncPair(), state === "active" ? 15000 : 4000);
}

function invalidate(reason) {
  clearPrivate();
  retry = true;
  showPair("无法查看站点",reason);
}

async function syncPair(action = "snapshot", body) {
  if (busy || document.hidden) return;
  busy = true;
  clearTimeout(timer);
  const turn = ++serial;
  for (const button of document.querySelectorAll("#login button,#refresh,#disconnect")) button.disabled = true;
  try {
    const res = await fetch(pairingApi+action, {
      method:body ? "POST" : "GET", cache:"no-store", redirect:"error", credentials:"same-origin",
      headers:body ? {"Content-Type":"application/json","X-Server-CSRF":grant.csrf} : {},
      body:body ? JSON.stringify(body) : undefined, signal:AbortSignal.timeout(12000)
    });
    const data = await res.json();
    if (serial !== turn || document.hidden) return;
    if (res.ok) displayPair(data);
    else if (data.error === "INVITATION_INVALID" && grant) displayPair(grant,pairingErrors[data.error]);
    else invalidate(pairingErrors[data.error] || "未能核验站点连接。请检查私网服务、证书和登录状态。");
  } catch {
    if (turn === serial) invalidate("无法连接管理服务，请稍后重试。");
  } finally {
    if (turn === serial) {
      busy = false;
      for (const button of document.querySelectorAll("#login button,#refresh,#disconnect")) button.disabled = false;
    }
  }
}

function startPairing() {
  $("logout").hidden = true;
  $("login").autocomplete = "off";
  $("login").onsubmit = event => {
    event.preventDefault();
    if (!retry && $("invite")) {
      const invitation = $("invite").value.trim();
      $("invite").value = "";
      syncPair("claim",{invitation});
    } else syncPair();
  };
  $("refresh").onclick = ()=>syncPair();
  window.addEventListener("hashchange",()=>{render(); window.scrollTo(0,0);});
  window.addEventListener("pagehide",clearPrivate);
  window.addEventListener("pageshow",event=>{if(event.persisted) syncPair();});
  document.addEventListener("visibilitychange",()=>document.hidden ? clearPrivate() : syncPair());
  showPair("正在核验身份","通过 BuckyOS 确认站点管理应用的所有者。");
  syncPair();
}
