"use strict";
const $ = selector => document.querySelector(selector);
const mode = $("#mode");
const scenario = $("#scenario");
const main = $("main");
const dialog = $("dialog");
const saved = {web: new Set(), app: new Set()};
const icons = {
  block: "m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10",
  tx: "M3 7h17l-4-4m5 14H4l4 4",
  pulse: "M2 12h4l3-9 6 18 3-9h4",
  layers: "m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5",
  arrow: "M4 12h16m-6-6 6 6-6 6",
  down: "m6 9 6 6 6-6",
  search: "M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM16 16l5 5",
  pass: "M4 5h16v14H4zM8 9h2v2H8zm0 6h8m-2-6h2",
  star: "m12 2 3.1 6.5 7.1 1-5.2 5 1.2 7-6.2-3.3-6.2 3.3 1.2-7-5.2-5 7.1-1z",
};
const icon = name => `<svg aria-hidden="true" viewBox="0 0 24 24"><path d="${icons[name]}"/></svg>`;
const short = id => id.slice(0, 8) + "…" + id.slice(-6);
const number = n => BigInt(n).toLocaleString("en-US");
const age = seconds => seconds < 60 ? seconds + " 秒前" : Math.floor(seconds / 60) + " 分钟前";
const title = {blocks: "区块", txs: "交易", accounts: "账户排行", passes: "矿工证", saved: "收藏"};
const categories = {block: "blocks", tx: "txs", address: "accounts", pass: "passes", economics: "blocks"};
const names = {block: "区块详情", tx: "交易详情", address: "地址详情", pass: "矿工证详情", economics: "区块经济"};
const to = (kind, id, text) => `<a href="#/${kind}/${id}">${text}</a>`;
const link = (kind, id) => to(kind, id, kind === "block" ? "#" + number(id) : short(id));
const list = (type, text) => `<a href="#/${type}">${text}${icon("arrow")}</a>`;
const empty = message => `<p class="empty">${message}</p>`;
const status = (text, style = "") => `<span class="pill ${style}">${text}</span>`;
const card = (text, body, extra = "") => `<section class="panel">
  <div class="section"><h2>${text}</h2>${extra}</div>${body}</section>`;
const fields = rows => `<dl>${rows.map(([key, value]) =>
  `<div><dt>${key}</dt><dd>${value}</dd></div>`).join("")}</dl>`;
const line = (type, left, right, first = "", second = "") => `<div class="row">
  <span class="symbol ${type}">${icon(type)}</span>
  <div>${left}${first && `<small>${first}</small>`}</div>
  <div>${right}${second && `<small>${second}</small>`}</div></div>`;
const metric = (type, label, value, detail) => `<article><div>${icon(type)}${label}</div>
  <strong>${value}</strong><small>${detail}</small></article>`;
const action = (key, label) => `<button data-action="${key}">${label}</button>`;

function unavailable(message, detail, button = "") {
  return `<section class="notice"><h1>${message}</h1><p>${detail}</p>${button}</section>`;
}
function searchForm() {
  return `<form id="search" role="search">
    ${icon("search")}<input aria-label="搜索链上数据" name="q" maxlength="90" autocomplete="off"
      placeholder="区块高度、交易或区块哈希、地址、铭文 ID" required>
    <button class="primary">搜索</button>
  </form><p id="feedback" role="status"></p>`;
}

// Only links built from local fixtures are inserted into the DOM.
function findMatches(query, view) {
  const q = query.trim().toLowerCase();
  const matches = [];
  for (const block of view.blocks) {
    if (block.id === q || String(block.height) === q) matches.push(["block", block.height]);
  }
  for (const [kind, items] of [["tx", view.txs], ["address", accounts], ["pass", view.passes]]) {
    if (items.some(item => item.id === q)) matches.push([kind, q]);
  }
  return matches;
}
function search(query, view) {
  const matches = findMatches(query, view);
  if (matches.length === 1) {
    const [kind, id] = matches[0];
    location.hash = `/${kind}/${id}`;
    return;
  }
  const feedback = $("#feedback");
  if (matches.length) {
    feedback.innerHTML = matches.map(([kind, id]) => to(kind, id, names[kind])).join(" · ");
  } else {
    feedback.textContent = !view.passes.length && /^[a-f0-9]{64}i\d+$/.test(query.trim()) ?
      "矿工证索引暂不可用。" : "当前样本未找到匹配项，请使用完整标识或下方示例。";
  }
}

function blockRows(items) {
  return items.map(b => line("block", link("block", b.height), age(b.age),
    "矿工 " + link("address", b.miner), transactions.filter(t => t.block === b).length + " 笔交易")).join("");
}
function txRows(items) {
  return items.map(t => line("tx", link("tx", t.id), t.amount + " USDB",
    link("address", t.from) + " → " + link("address", t.to), age(t.block.age))).join("") || empty("本组样本中没有交易");
}
function home(view) {
  const {chain, indexer, explorer} = view.data;
  const first = view.blocks[0];
  const examples = [["区块", first.height], ["交易", view.txs[0].id], ["地址", accounts[0].id]];
  if (view.passes.length) examples.push(["矿工证", view.passes[0].id]);
  return `<section class="hero">
    <div class="hero-content">
      <span class="eyebrow">USDB 测试网 <i></i> Chain ID ${identity.chain_id}</span>
      <h1>探索 USDB 网络</h1>${searchForm()}
      <div class="examples">试一试${examples.map(([name, id]) =>
        `<button data-example="${id}">${name}</button>`).join("")}</div>
    </div>
    <img alt="" src="blocks.svg">
  </section>
  <div class="metrics">
    ${metric("block", "USDB 区块高度", number(chain.height), "最近出块 · " + age(blocks[0].age))}
    ${metric("layers", "浏览器索引高度", number(explorer.height), view.gap ? status("落后 " + view.gap + " 个区块", "warn") : status("已追上链头"))}
    ${metric("pulse", "BTC 稳定高度", indexer.btc_stable_height == null ? "未知" : number(indexer.btc_stable_height),
      view.passes.length ? "矿工证索引 · 可查询" : "矿工证索引 · 不可用")}
  </div>
  <div class="columns">
    ${card(icon("block") + "最新区块", blockRows(view.blocks.slice(0, 4)), list("blocks", "查看全部"))}
    ${card(icon("tx") + "最新交易", txRows(view.txs.slice(0, 4)), list("txs", "查看全部"))}
  </div>`;
}

function collection(page, view) {
  switch (page) {
    case "blocks": return card("已索引区块", blockRows(view.blocks));
    case "txs": return card("已打包交易", txRows(view.txs));
    case "accounts": return card("按余额排序 · 样本账户", accounts.map((a, i) =>
      line("layers", (i + 1) + "　" + link("address", a.id), a.balance + " USDB")).join(""));
    case "passes":
      return view.passes.length ? card("活跃标准矿工证", view.passes.map(p =>
        line("pass", link("pass", p.id), number(p.energy), "Standard", "有效能量")).join(""),
        status("BTC " + number(stable))) : empty("等待矿工证索引恢复后再查询");
    case "saved": {
      const rows = [...saved[mode.value]].map(id => line("star", link("address", id),
        `<button data-remove="${id}">移除</button>`)).join("");
      return card("收藏的地址", rows || empty("从地址详情添加收藏") +
        `<div class="empty">${list("accounts", "浏览账户")}</div>`) +
        `<p>${mode.value === "web" ? "网站访客" : "BuckyOS 示例用户"} · 本次评审分别保存，刷新页面即清空。</p>`;
    }
  }
}

function detail(page, id, view) {
  const block = view.blocks.find(b => String(b.height) === id);
  const tx = view.txs.find(t => t.id === id);
  const account = accounts.find(a => a.id === id);
  const pass = view.passes.find(p => p.id === id);
  if (block && (page === "block" || page === "economics")) {
    const txs = view.txs.filter(t => t.block === block);
    const label = "区块 #" + number(block.height);
    if (page === "economics") {
      const fee = BigInt(txs.length) * 21000000000000n;
      return card(label, fields([
        ["区块哈希", block.id], ["本块增发", "0.5 USDB"], ["交易费", number(fee) + " atoms"],
        ["矿工分得手续费", number(fee * 4n / 5n) + " atoms"],
        ["DAO 分得手续费", number(fee / 5n) + " atoms"],
        ["BTC 锚点高度", number(stable)],
        ["所选矿工证", view.passes.length ? link("pass", block.pass) : "详情暂不可用"],
      ]), link("block", block.height)) + "<p>模拟分配 · 仅表示该区块，不代表账户累计收益。</p>";
    }
    return card(label, fields([
      ["区块哈希", block.id], ["出块时间", new Date(Date.parse(sampleTime) - block.age * 1000).toISOString()],
      ["矿工地址", link("address", block.miner)], ["交易数", String(txs.length)],
    ]), to("economics", block.height, "区块经济" + icon("arrow"))) + card("区块交易", txRows(txs));
  }
  if (page === "tx" && tx) {
    return card("原生代币转账", fields([
      ["交易哈希", tx.id], ["所在区块", link("block", tx.block.height)],
      ["发送地址", link("address", tx.from)], ["接收地址", link("address", tx.to)],
      ["金额", tx.amount + " USDB"], ["交易费", "0.000021 USDB"],
    ]), status("执行成功"));
  }
  if (page === "address" && account) {
    const button = saved[mode.value].has(id) ? `<button data-remove="${id}">取消收藏</button>` :
      `<button data-save="${id}">${icon("star")}收藏地址</button>`;
    return card("账户", fields([["地址", id], ["余额", account.balance + " USDB"]]), button) +
      card("相关交易", txRows(view.txs.filter(t => t.from === id || t.to === id)));
  }
  if (page === "pass" && pass) {
    return card("标准矿工证", fields([
      ["铭文 ID", pass.id], ["BTC 快照高度", number(stable)], ["有效能量", number(pass.energy)],
      ["系统状态 ID", hash(stable).slice(2)],
    ]), status("活跃"));
  }
  if (page === "pass" && !view.passes.length) return empty("矿工证索引暂不可用");
  return unavailable("当前样本没有这条记录", "请核对标识及索引进度。", list("", "回到概览"));
}

function render() {
  const [page, id, ...rest] = location.hash.replace(/^#\//, "").split("/");
  const current = Object.hasOwn(categories, page) ? categories[page] : page;
  $("nav").innerHTML = Object.entries({"": "概览", ...title}).map(([route, label]) =>
    `<a href="#/${route}" ${route === current ? 'aria-current="page"' : ""}>${label}</a>`).join("");
  const app = mode.value === "app";
  const expired = $('option[value="expired"]');
  expired.hidden = expired.disabled = !app;
  if (!app && scenario.value === "expired") scenario.value = "ready";
  const state = scenario.value;
  const data = overview(state);
  const matched = data && Object.entries(identity).every(([key, value]) => data.network[key] === value);
  const conflict = matched && data.chain.height === data.explorer.height && data.chain.hash !== data.explorer.hash;
  const blocked = state === "expired" || !matched || conflict;
  $(".network").innerHTML = `<b class="${blocked ? "paused" : ""}"></b>USDB 测试网${icon("down")}`;
  $("#source").textContent = (app ? "BuckyOS · 只读服务" : "网站 · 同源查询") +
    (blocked ? " · 已暂停" : " · 模拟采样 " + sampleTime.slice(11, 19) + " UTC");
  const reset = label => action("reset", label);
  if (state === "expired") {
    main.innerHTML = unavailable("BuckyOS 会话已过期", "请重新登录后访问个人收藏和链上数据。", reset("模拟重新登录"));
  } else if (!data) {
    main.innerHTML = unavailable("数据源暂时无法连接", "无法确认最新链头。请稍后重试，或查看当前数据源。",
      reset("模拟重试成功") + action("network", "查看数据源"));
  } else if (!matched) {
    main.innerHTML = unavailable("网络身份不符", "返回的链 ID 与 USDB 测试网不一致，已停止展示该来源的数据。",
      action("network", "查看预期身份") + reset("恢复正常场景"));
  } else if (conflict) {
    main.innerHTML = unavailable("同一高度的区块哈希不一致", "链头与浏览器索引可能正在切换分支。已暂停展示，等待重新核对。", reset("模拟重新核对"));
  } else {
    const height = Number(data.explorer.height);
    const view = {data, gap: head - height, blocks: blocks.filter(b => b.height <= height),
      txs: transactions.filter(t => t.block.height <= height), passes: data.indexer.status === "ready" ? passes : []};
    const warning = view.gap ? "浏览器索引落后，当前仅展示高度 " + number(height) + " 及以前的记录。" :
      !view.passes.length ? "矿工证索引暂不可用，区块和交易仍可查询。" : "";
    let content;
    if (!page && id === undefined) {
      content = home(view);
    } else if ((Object.hasOwn(title, page) && id === undefined) ||
               (Object.hasOwn(names, page) && id && !rest.length)) {
      content = `<div class="sub"><a href="#/">‹ 概览</a><h1>${title[page] || names[page]}</h1></div>` +
        (id ? detail(page, id, view) : collection(page, view));
    } else {
      content = unavailable("找不到这个页面", "请从概览重新进入。", list("", "回到概览"));
    }
    main.innerHTML = (warning ? `<div class="warning" role="status">${warning}${reset("恢复正常场景")}</div>` : "") + content;
    const form = $("#search");
    if (form) form.onsubmit = event => {
      event.preventDefault();
      search(form.elements.q.value, view);
    };
  }
  document.title = ($("h1")?.textContent || "概览") + " · USDB Explorer · M0";
}

function settings() {
  $("#settings").innerHTML = `<div class="choice">USDB 测试网 ${status("已选择")}</div>
    <button class="choice" disabled>USDB 主网 <span>待开放</span></button>` + fields([
    ["访问模式", mode.value === "app" ? "BuckyOS App · 模拟只读服务" : "公开网站 · 模拟同源 API"],
    ["预期网络", identity.bundle_id], ["Chain ID", identity.chain_id], ["创世哈希", identity.genesis_hash],
    ["Bitcoin 网络", "主网 · 仅查看索引"],
  ]) + "<p>原型不连接真实服务，也不需要在本机安装 USDBNode。</p>";
  dialog.showModal();
}
document.addEventListener("click", event => {
  const button = event.target.closest("button");
  if (!button) return;
  const {action, example, save, remove} = button.dataset;
  if (action === "network") settings();
  if (action === "close") dialog.close();
  if (action === "reset") {
    scenario.value = "ready";
    render();
  }
  if (example) {
    $("#search").elements.q.value = example;
    $("#search").requestSubmit();
  }
  if (save || remove) {
    const set = saved[mode.value];
    if (save) set.add(save);
    else set.delete(remove);
    render();
    ($("[data-save], [data-remove]") || main).focus();
  }
});
mode.onchange = scenario.onchange = render;
window.addEventListener("hashchange", () => {
  render();
  main.focus({preventScroll: true});
  window.scrollTo(0, 0);
});
render();
