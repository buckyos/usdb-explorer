import { useEffect, useRef, useState, type ReactNode } from "react"
import { createRoot } from "react-dom/client"
import { ArrowLeftRight, ArrowRight, Bitcoin, Box, ChevronDown, Copy, Link2, RefreshCw, Search } from "lucide-react"
import { app, address, hash, height, identity, load, overview, passId, ReadError, bitcoinRef,
  type Block, type Detail, type MinerPass, type Overview, type Page, type Tx, type Events, type BitcoinPage } from "./read"
import logo from "../../frontend/overlay/public/assets/usdb/logo.png"
import illustration from "./blocks.svg"
import "./style.css"

const routes = {"": "概览", blocks: "区块", transactions: "交易", bitcoin: "Bitcoin"}
const messages: Record<string, string> = {
  LOGIN_REQUIRED: "BuckyOS 会话已失效，请从桌面重新登录后再试。",
  OWNER_REQUIRED: "请使用当前应用实例所有者的 BuckyOS 会话。",
  AUTH_UNAVAILABLE: "暂时无法验证 BuckyOS 会话。",
  BUSY: "当前服务繁忙，请稍后重试。",
  SOURCE_DENIED: "数据源地址不符合公开网络策略，请联系应用管理员。",
  INDEX_UNAVAILABLE: "浏览器索引尚不可用，暂时无法查询详情。",
  NETWORK_MISMATCH: "数据源与预期测试网身份不符，已停止展示。",
  CHAIN_IDENTITY_UNAVAILABLE: "数据源暂时无法核验链身份。",
  CHAIN_CONFLICT: "同一高度的区块哈希不一致，已暂停展示。",
  RECHECK_HEAD: "浏览器索引高于当前链头，等待重新核对。",
  RECHECK_ANCHOR: "页面已暂停。请重新查询以核对锚点与会话。",
  RATE_LIMITED: "查询过于频繁，请稍后重试。",
  INVALID_RESPONSE: "返回内容无法核对，已停止展示。",
  UNSUPPORTED_VERSION: "此数据源需要其他版本的客户端。",
  INVALID_QUERY: "无效的区块、交易或地址标识。",
  NOT_FOUND: "当前索引没有这条记录。请检查标识和索引进度。",
  INDEXER_NETWORK_MISMATCH: "Bitcoin 索引网络不匹配，已停止展示。",
  BLOCK_NOT_CANONICAL: "区块已不在规范链上，请按高度重新查询。",
  STATE_CHANGED: "历史状态不匹配，已撤下关联。请从第一页重新查询。",
  ANCHOR_INDEX_NOT_READY: "双链索引正在核对，请稍后再查。",
  ANCHOR_INDEX_DISABLED: "此来源未启用双链索引。",
  ANCHOR_NOT_FOUND: "当前索引未找到已核对的关联。回填或历史状态缺失时，仍可能有引用。",
  BITCOIN_UNAVAILABLE: "Bitcoin 数据源暂时不可用，无法核对区块。",
  BITCOIN_NOT_READY: "Bitcoin 节点尚未就绪，请稍后再查。",
  HISTORY_UNAVAILABLE: "数据源未保留所选矿工证的历史状态。",
  ECONOMICS_HISTORY_UNAVAILABLE: "节点无法取得区块重放所需的历史状态。",
  ECONOMICS_NODE_UPGRADE_REQUIRED: "当前节点尚不支持区块经济核验。",
  ECONOMICS_VERIFICATION_FAILED: "本块经济核验未通过，无法展示分配信息。",
  ECONOMICS_POLICY_UNSUPPORTED: "节点暂不支持本块的经济规则。",
  ECONOMICS_REPLAY_LIMIT: "本块超出节点允许的重放范围。",
  ECONOMICS_TIMEOUT: "核验超时，请稍后重新核对。",
  INDEXER_NOT_READY: "矿工证索引尚未就绪。",
  SOURCE_UNAVAILABLE: "暂时无法连接数据源，请稍后重试。",
}

const format = (n: string) => BigInt(n).toLocaleString("en-US")
const short = (id: string) => id.slice(0, 8) + "…" + id.slice(-6)
const date = (iso: string) => new Date(iso).toISOString().replace("T", " ").slice(0, 19) + " UTC"
const money = (atoms: string | null) => {
  if (atoms === null) return "未知"
  const padded = atoms.padStart(19, "0")
  const fraction = padded.slice(-18).replace(/0+$/, "")
  return format(padded.slice(0, -18)) + (fraction ? "." + fraction : "") + " USDB"
}
const prefix = "#/" + identity.bundle_id + "/"
const current = () => !location.hash ? "" :
  location.hash.startsWith(prefix) ? location.hash.slice(prefix.length) : "invalid"

type Data = {view: Overview, page: Page}
type State = {route: string, data?: Data, code?: string, source?: string}

function useReader(route: string) {
  const [state, set] = useState<State>({route})
  const [attempt, reload] = useState(0)
  useEffect(() => {
    let cancel: AbortController | undefined
    let next: number, expiry: number, delay = 15000
    let disposed = false

    function stop() {
      window.clearTimeout(next)
      cancel?.abort()
    }
    async function refresh() {
      stop()
      if (document.hidden || disposed) {
        window.clearTimeout(expiry)
        if (app && !disposed) set({route})
        return
      }
      cancel = new AbortController()
      const signal = cancel.signal
      let source: string | undefined
      try {
        if (route === "invalid") throw new ReadError("INVALID_QUERY")
        const view = await overview(signal)
        const auth = view.auth
        if (signal.aborted) return
        source = auth.source
        if (app) {
          const ms = auth.expires - Date.now()
          if (ms <= 0) throw new ReadError("LOGIN_REQUIRED")
          window.clearTimeout(expiry)
          expiry = window.setTimeout(() => {
            stop()
            set({route, code: "LOGIN_REQUIRED"})
          }, Math.min(ms, 2147483647))
        }
        // After resolving a height, retries and shared links must use that exact block.
        const target = route.startsWith("anchor/") || route.startsWith("btc/") ? current() : route
        const page = await load(target, view, signal)
        if (signal.aborted) return
        const block = page.details?.[0]
        if (target.startsWith("anchor/") && block?.kind === "block" && current() === target) {
          history.replaceState(history.state, "", anchorLink(block.id))
        }
        if (page.bitcoin && !target.includes("?") && current() === target) {
          history.replaceState(history.state, "", btcLink(page.bitcoin.id))
        }
        set({route, data: {view, page}, source})
        delay = 15000
      } catch (error) {
        if (signal.aborted) return
        stop()
        const code = error instanceof ReadError ? error.message : "SOURCE_UNAVAILABLE"
        set({route, code, source})
        window.clearTimeout(expiry)
        if (!["SOURCE_UNAVAILABLE", "AUTH_UNAVAILABLE", "RECHECK_HEAD", "RATE_LIMITED", "INDEX_UNAVAILABLE", "BUSY"].includes(code)) return
        delay = Math.min(120000, delay * 2)
      }
      // Historical replay is explicitly requested, never part of regular polling.
      if (!route.startsWith("anchor/")) next = window.setTimeout(refresh, delay + Math.random() * 1000)
    }
    refresh()
    function visible() {
      if (route.startsWith("anchor/")) {
        if (document.hidden) {
          stop()
          window.clearTimeout(expiry)
          set({route, code: "RECHECK_ANCHOR"})
        } else if (!cancel) {
          refresh()
        }
        return
      }
      refresh()
    }
    document.addEventListener("visibilitychange", visible)
    return () => {
      disposed = true
      stop()
      window.clearTimeout(expiry)
      document.removeEventListener("visibilitychange", visible)
    }
  }, [route, attempt])
  return {state: state.route === route ? state : {route}, retry: () => {set({route}); reload(n => n + 1)}}
}

const message = (code: string) => Object.hasOwn(messages, code) ? messages[code] : messages.SOURCE_UNAVAILABLE
const count = (value: string | null) => value === null ? "未知" : format(value)
const gas = (item: Block | Tx) => count(item.used) + " / " + count(item.limit)
const blockLink = (id: string) => prefix + "block/" + id
const anchorLink = (id: string) => prefix + "anchor/" + id
const btcLink = (id: string) => prefix + "btc/" + id

function CopyValue({value}: {value: string}) {
  const [status, setStatus] = useState("")
  return <span className="copy-value"><span>{value}</span>
    <button aria-label={"复制 " + value} onClick={async () => {
      try {
        await navigator.clipboard.writeText(value)
        setStatus("已复制")
      } catch { setStatus("请手动复制") }
    }} onBlur={() => setStatus("")}><Copy/><span role="status">{status}</span></button>
  </span>
}

function SearchBox({bitcoin = false, indexed}: {bitcoin?: boolean, indexed: boolean}) {
  const [error, setError] = useState("")
  const [value, setValue] = useState("")
  const [btcMode, select] = useState(bitcoin && indexed)
  const reverse = btcMode && indexed
  const id = value.trim().toLowerCase()
  const kind = passId(id) ? "pass" : indexed && bitcoinRef(id) && (reverse || id.length === 64) ? "btc" :
    reverse ? null : height(id) ? "block" : address.test(id) ? "address" : hash.test(id) ? "search" : null
  const target = bitcoin && (kind === "block" || kind === "search") ? "anchor" : kind
  const hint = target && {block: "USDB 区块", address: "USDB 地址", search: "交易或区块", pass: "矿工证", anchor: "查询区块锚点", btc:"Bitcoin 区块与 USDB 引用"}[target]
  return <section className={"hero" + (bitcoin ? " bitcoin" : "")}>
    <div className="hero-content">
      <span className="eyebrow">{bitcoin ? "Bitcoin 主网 · USDB 测试网关联" : "USDB 测试网 · Chain ID " + identity.chain_id}</span>
      <h1>{bitcoin ? "探索 Bitcoin 与 USDB" : "探索 USDB 网络"}</h1>
      {bitcoin && indexed && <div className="switch" aria-label="查询方向">
        {[true,false].map(b => <button key={String(b)} aria-pressed={reverse === b}
          onClick={() => {select(b);setError("");setValue("")}}>{b ? "BTC 查引用" : "USDB 查锚点"}</button>)}
      </div>}
      <form role="search" onSubmit={event => {
        event.preventDefault()
        if (!target || (bitcoin && target === "address")) return setError(reverse ? "请输入 BTC 高度、64 位 BTC 区块哈希或铭文 ID。" : bitcoin ?
          "请输入 USDB 区块高度、完整区块哈希或铭文 ID。" : "请输入区块高度、完整地址、哈希或铭文 ID。")
        location.hash = prefix + target + "/" + id
      }}>
        <Search/><input aria-label="搜索链上数据" autoComplete="off" maxLength={80} value={value}
          onChange={event => { setValue(event.target.value); setError("") }}
          placeholder={reverse ? "BTC 高度、区块哈希或铭文 ID" : bitcoin ? "USDB 区块高度、区块哈希或铭文 ID" : "区块高度、完整哈希、地址或铭文 ID"} required/>
        <button className="primary">搜索</button>
      </form>
      <p role="status" className={error ? "warn" : "hint"}>{error || (id && hint) ||
        (reverse ? "查看一个 BTC 区块被哪些 USDB 区块引用。" : bitcoin ? "按 USDB 区块核对历史状态，按铭文 ID 查询当前矿工证。" : "")}</p>
    </div>
    {bitcoin ? <Bitcoin className="btc-mark" aria-hidden="true"/> : <img src={illustration} alt=""/>}
  </section>
}

function Party({id, full = false}: {id: string | null, full?: boolean}) {
  return id ? <a href={prefix + "address/" + id}>{full ? id : short(id)}</a> : <>未知</>
}

function Panel({label, extra, children}: {label: ReactNode, extra?: ReactNode, children: ReactNode}) {
  return <section className="panel"><div className="section"><h2>{label}</h2>
    {typeof extra === "string" ? <span>{extra}</span> : extra}</div>{children}</section>
}

function Info({rows}: {rows: [string, ReactNode][]}) {
  return <dl>{rows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
}

function BlockRow({block}: {block: Block}) {
  return <div className="row">
    <span className="symbol"><Box/></span>
    <div><a href={blockLink(block.id)}>#{format(block.height)}</a><small>矿工 <Party id={block.miner}/></small></div>
    <div>{format(block.count)} 笔交易<small>{date(block.time)}</small></div>
  </div>
}

function TxRow({tx, account}: {tx: Tx, account?: string}) {
  const me = account?.toLowerCase()
  const outgoing = tx.from?.toLowerCase() === me, incoming = tx.to?.toLowerCase() === me
  const direction = outgoing && incoming ? "自转" : outgoing ? "转出" : incoming ? "转入" : "合约创建"
  return <div className="row">
    <span className="symbol tx"><ArrowLeftRight/></span>
    <div><a href={prefix + "transaction/" + tx.id}>{short(tx.id)}</a>
      <small><Party id={tx.from}/> → {tx.to ? <Party id={tx.to}/> : tx.created ? "合约创建" : "无接收地址"}</small></div>
    <div>{tx.status !== "执行成功" && "请求 "}{money(tx.amount)}
      <small>{account && direction + " · "}{tx.status}</small></div>
  </div>
}

function Metrics({view}: {view: Overview}) {
  const synced = view.indexed === view.head
  const status = view.status === "empty" ? "尚未索引" : view.indexed === null ? "暂不可用" :
    synced ? "已追上链头" : "索引落后"
  return <div className="twins">
    <section className="panel">
      <div className="section"><h2><Box/>USDB 测试网</h2><span className={synced ? "pill" : "warn"}>{status}</span></div>
      <div className="numbers">
        <div>USDB 链头<strong>{format(view.head)}</strong></div>
        <div>浏览器索引<strong>{count(view.indexed)}</strong></div>
      </div>
    </section>
    <section className="panel bitcoin">
      <div className="section"><h2><Bitcoin/>Bitcoin 主网</h2>
        <span className={view.state === "ready" ? "pill" : "warn"}>
          {view.state === "ready" ? "矿工证索引就绪" : view.state === "syncing" ? "同步中" : "索引暂不可用"}
        </span>
      </div>
      <div className="numbers">
        <div>BH 稳定高度<strong>{count(view.stable)}</strong></div>
        <div>矿工证索引<strong>{count(view.committed)}</strong></div>
      </div>
    </section>
  </div>
}

const statuses: Record<string, string> = {active:"活跃", dormant:"休眠", consumed:"已消费", burned:"已销毁", invalid:"无效"}
function PassPanel({pass, historical = false, indexed}: {pass: MinerPass, historical?: boolean, indexed: boolean}) {
  return <Panel label={historical ? "出块时的矿工证" : "当前矿工证"} extra={statuses[pass.status]}>
    <Info rows={[["铭文 ID", <CopyValue value={pass.id}/>], ["类型", pass.kind === "standard" ? "标准" : "协作"],
      ["BTC 区块高度", format(pass.height)], ["BTC 区块哈希", <CopyValue value={pass.btcHash}/>],
      ["铸造高度", format(pass.minted)], ["有效能量", format(pass.energy)],
      ["BTC 持有人地址", pass.owner ? <CopyValue value={pass.owner}/> : "地址映射不可用"],
      ["USDB 奖励地址", pass.reward ? <Party id={pass.reward} full/> : "未提供"]]}/>
    {indexed && <div className="bridge">
      <a href={btcLink(pass.btcHash)}>查看 BTC 区块引用 <ArrowRight/></a>
      <a href={prefix + ["history",pass.id,pass.height,pass.state,pass.snapshot,pass.btcHash].join("/")}>矿工证历史事件 <ArrowRight/></a>
    </div>}
    {!historical && <References data={pass}/>}
  </Panel>
}

function References({data}: {data: Pick<MinerPass, "snapshot" | "state" | "registry">}) {
  return <details><summary>快照与状态标识</summary><Info rows={[
    ["Snapshot ID", <CopyValue value={data.snapshot}/>],
    ["System State ID", <CopyValue value={data.state}/>],
    ["注册表 ID", <CopyValue value={data.registry}/>],
  ]}/></details>
}

function Anchor({block, page, indexed}: {block: Block, page: Page, indexed: boolean}) {
  const a = page.anchor
  return <>
    <Panel label={<><Bitcoin/>Bitcoin 锚点</>} extra={<a href={blockLink(block.id)}>USDB #{format(block.height)} <ArrowRight/></a>}>
      <Info rows={[["USDB 区块哈希", <CopyValue value={block.id}/>]]}/>
      {page.issue && <p className="warning">{message(page.issue)}</p>}
      {a === null && <p className="empty">创世块不适用 BTC 锚点和出块奖励。</p>}
      {a && <>
        <div className="anchor-path">
          <div><span>Bitcoin 主网</span><strong>#{format(a.height)}</strong></div>
          <Link2 aria-label="历史状态关联"/>
          <div><span>USDB 测试网</span><strong>#{format(block.height)}</strong></div>
        </div>
        <Info rows={[["锚点复用年龄", format(a.age) + " 个 USDB 区块" + (a.age === "0" ? " · 首次使用" : "")],
          ["所选矿工证", <CopyValue value={a.id}/>], ["锚点策略", "v1 · 节点已核对本块经济报告"]]}/>
        <References data={a}/>
      </>}
    </Panel>
    {a?.profile && <PassPanel pass={a.profile} historical indexed={indexed}/>}
    {a?.issue && <p className="warning">历史矿工证不可用。{message(a.issue)}</p>}
    {a && <Panel label="本块发行与手续费">
      <Info rows={[["协议增发", money(a.emission)], ["实际手续费", money(a.fees)],
        ["矿工手续费", money(a.miner)], ["Dividend 手续费", money(a.dao)]]}/>
    </Panel>}
  </>
}

function Details({item, view}: {item: Detail, view: Overview}) {
  if (item.kind === "block") {
    const n = BigInt(item.height)
    return <Panel label={<>区块 #{format(item.height)}</>} extra={<a href={anchorLink(item.id)}><Bitcoin/>Bitcoin 锚点</a>}>
      <Info rows={[["区块哈希", <CopyValue value={item.id}/>], ["出块时间", date(item.time)],
        ["相邻区块", <span className="neighbors">
          {n > 0n && <a href={blockLink(item.parent ?? String(n-1n))}>‹ 父区块 #{format(String(n-1n))}</a>}
          {view.indexed && n < BigInt(view.indexed) && <a href={blockLink(String(n+1n))}>下一高度 #{format(String(n+1n))} ›</a>}
          {item.height === view.indexed && "索引顶端"}
        </span>], ["矿工", <Party id={item.miner} full/>], ["Gas 消耗 / 上限", gas(item)],
        ["交易数", <a href={blockLink(item.id)}>{format(item.count)} 笔交易</a>]]}/>
    </Panel>
  }
  if (item.kind === "address") return <Panel label="地址详情">
    <Info rows={[["地址", <CopyValue value={item.id}/>], ["索引余额", money(item.balance)]]}/>
  </Panel>
  return <Panel label="交易详情" extra={item.status}>
    <Info rows={[["交易哈希", <CopyValue value={item.id}/>], ["打包时间", item.time ? date(item.time) : "待打包"],
      ["所属区块", item.block ? <a href={blockLink(item.blockHash ?? item.block)}>#{format(item.block)}</a> : "待打包"],
      ["发送地址", <Party id={item.from} full/>], ["接收地址", item.to ? <Party id={item.to} full/> : item.created ? "合约创建" : "无接收地址"],
      ["创建的合约", item.created ? <Party id={item.created} full/> : "—"],
      [item.status === "执行成功" ? "交易金额" : "请求金额", money(item.amount)], ["实际手续费", money(item.fee)],
      ["Nonce", count(item.nonce)], ["块内序号", count(item.position)], ["Gas 消耗 / 上限", gas(item)],
      ["Gas 单价", item.price ? format(item.price) + " atoms" : "未知"]]}/>
    <details><summary>输入数据</summary>{item.input ? <CopyValue value={item.input}/> : "未提供"}</details>
  </Panel>
}

function Activity({page, route, subject}: {page: Page, route: string, subject?: Detail}) {
  const path = route.split("?")[0]
  const home = !route
  const base = subject?.kind === "block" ? "block/" + subject.id : path
  const limit = home ? 4 : 100
  const more = (target: string) => home && <a href={prefix + target}>查看更多 <ArrowRight/></a>
  return <div className={home ? "columns" : "activity"}>
    {(home || path === "blocks") && <Panel label={<><Box/>最新区块</>} extra={more("blocks")}>
      {page.blocks?.length ? page.blocks.slice(0, limit).map(b => <BlockRow key={b.id} block={b}/>) :
        <p className="empty">{page.blockError ? message(page.blockError) : "暂无区块"}</p>}
    </Panel>}
    {path !== "blocks" && <Panel label={<><ArrowLeftRight/>{subject?.kind === "address" ? "地址活动" :
      subject?.kind === "block" ? "块内交易" : "最新交易"}</>} extra={more("transactions")}>
      {page.txs?.length ? page.txs.slice(0, limit).map(t =>
        <TxRow key={t.id} tx={t} account={subject?.kind === "address" ? subject.id : undefined}/>) :
        <p className="empty">{page.txError ? message(page.txError) : "暂无交易"}</p>}
    </Panel>}
    {!home && <div className="pager">
      {route.includes("?") && <a href={prefix + base}>第一页</a>}
      {route.includes("?") && history.state?.previous &&
        <button onClick={() => history.back()}>上一页</button>}
      {page.next && <a data-next href={prefix + base + "?" + page.next}>下一页 <ArrowRight/></a>}
    </div>}
  </div>
}

function IndexCard({index, head}: {index: NonNullable<Overview["anchors"]>, head: string}) {
  const {latest, tip, limit, btcHash} = index
  if (!limit) return <p className="warning">双链索引暂不可用。仍可按 USDB 区块单独核对锚点。</p>
  return <section className="panel index-card" aria-label="双链索引">
    <div><small>Bitcoin 链头</small>
      {tip ? <a href={btcLink(tip.hash)}>#{format(tip.n)} <ArrowRight/></a> : "暂不可用"}</div>
    <div><small>已索引的最近锚点</small>
      {latest ? <div className="pair">
        {btcHash ? <a href={btcLink(btcHash)}>BTC #{format(latest.btc)}</a> : <span>BTC #{format(latest.btc)} · 待核对</span>}
        <Link2/><a href={anchorLink(latest.hash)}>USDB #{format(latest.n)}</a></div> : "等待首个区块"}</div>
    <div><small>USDB 关联索引 · {limit.through === head ? "已追上" : "回填中"}</small>
      <span>{format(limit.through)} / {format(head)}</span></div>
  </section>
}

function HistoryPager({route, path, next}: {route: string, path: string, next?: string}) {
  return <div className="pager">
    {route.includes("?") && <a href={path}>第一页</a>}
    {route.includes("?") && history.state?.previous && <button onClick={() => history.back()}>上一页</button>}
    {next && <a data-next href={path+"?cursor="+next}>下一页 <ArrowRight/></a>}
  </div>
}

function BitcoinDetail({data, route, head}: {data: BitcoinPage, route: string, head: string}) {
  const {n, id, header, count, first, last, limit} = data
  return <>
    <Panel label={<><Bitcoin/>Bitcoin 区块 #{format(n)}</>} extra={<a href={prefix+"bitcoin"}>返回 Bitcoin 查询</a>}>
      <Info rows={[["BTC 区块哈希", <CopyValue value={id}/>]]}/>
      {header ? <Info rows={[["出块时间", date(header.time)], ["BTC 交易数", format(header.txs)],
        ["BTC 确认数", format(header.confirmations)],
        ["父区块", header.previous ? <a href={btcLink(header.previous)}>{header.previous}</a> : "创世块"]]}/> :
        <p className="warning">已核对历史状态。当前来源未提供独立的 Bitcoin 区块头。</p>}
    </Panel>
    <Panel label="USDB 引用" extra={count + " 个区块"}>
      <p className="coverage">统计范围为 USDB 创世至 #{format(limit.through)}。
        {limit.through !== head && " 尚未覆盖当前链头，实际引用数可能更多。"}</p>
      {first && last ? <div className="anchor-path">
        <div><span>首次引用</span><strong>#{format(first)}</strong></div><ArrowRight/>
        <div><span>末次引用</span><strong>#{format(last)}</strong></div></div> :
        <p className="empty">已覆盖的 USDB 区块中暂无引用</p>}
      {data.items.map(b => <div className="row" key={b.hash}>
        <div><a href={blockLink(b.hash)}>USDB #{format(b.n)}</a>
          <small>矿工证 {short(b.id)}</small></div>
        <div><a href={anchorLink(b.hash)}>核对本块锚点 <ArrowRight/></a>
          <small>{b.age === "0" ? "首次使用" : "连续复用 " + format(b.age) + " 块"}</small></div>
      </div>)}
    </Panel>
    <HistoryPager route={route} path={btcLink(id)} next={data.next}/>
  </>
}

function PassEvents({data, route}: {data: Events, route: string}) {
  const types: Record<string,string> = {mint:"铸造", invalid_mint:"无效铸造", owner_transfer:"所有权转移",
    state_update:"状态变更", satpoint_update:"铭文位置变更"}
  return <>
    <Panel label="矿工证历史事件" extra={format(data.total) + " 条"}>
      <Info rows={[["矿工证 ID", <CopyValue value={data.id}/>], ["历史范围", "BTC #" +
        format(String(identity.btc_index_origin_height)) + " 至 #" + format(data.n)]]}/>
      {!data.items.length && <p className="empty">当前范围内暂无事件</p>}
      {data.items.map(row => <div className="row" key={row.event}>
        <div><span>{types[row.kind]}</span><small>事件 #{row.event}</small></div>
        <div>BTC #{format(row.h)}<small>{statuses[row.status]}</small></div>
      </div>)}
    </Panel>
    <HistoryPager route={route} path={prefix + route.split("?")[0]} next={data.next}/>
  </>
}

function ChainPage({data, route}: {data: Data, route: string}) {
  const {view, page} = data
  const indexed = !!view.anchors
  const gap = view.indexed ? BigInt(view.head) - BigInt(view.indexed) : null
  const item = page.details?.[0]
  return <>
    {gap !== null && gap > 0n && <p className="warning">索引落后 {format(String(gap))} 个区块，当前可查询到高度 {format(view.indexed!)}。</p>}
    {(!route || route === "bitcoin") && <>
      <SearchBox key={route} bitcoin={!!route} indexed={indexed}/>
      <Metrics view={view}/>
      {view.anchors && <IndexCard index={view.anchors} head={view.head}/>}
      {(!view.anchors?.latest || view.anchors.latest.hash !== view.indexedHash) &&
      <div className="bridge"><span><Link2/>Bitcoin 历史状态与 USDB 出块</span>
        {view.indexedHash ? <a href={anchorLink(view.indexedHash)}>查看 #{format(view.indexed!)} 锚点 <ArrowRight/></a> : "等待区块索引"}
      </div>}
    </>}
    {route === "bitcoin" && !!view.anchors?.recent.length && <Panel label="最近引用的 BTC 高度" extra="按 USDB 区块头统计">
      {view.anchors.recent.map(span => <div className="row" key={span.btc}>
        <div><a href={btcLink(span.btc)}>BTC #{format(span.btc)} <ArrowRight/></a>
          <small>USDB #{format(span.first)} – #{format(span.last)}</small></div>
        <div>{format(String(BigInt(span.last) - BigInt(span.first) + 1n))} 个区块
          <small><a href={blockLink(span.last)}>查看末次引用</a></small></div>
      </div>)}
    </Panel>}
    {route === "bitcoin" && <Panel label="Bitcoin 数据说明">
      <Info rows={[["BTC 最新高度", view.anchors?.tip ? "Bitcoin Core 已同步的主网链头" : "当前数据源未提供可核对的 Bitcoin 链头"], ["BH 稳定高度", "余额历史服务可提供的稳定上限"],
        ["矿工证索引", "已提交的 Bitcoin 历史状态高度"], ["锚点复用年龄", "连续引用相同锚点的 USDB 子块数，首次使用为 0。"]]}/>
    </Panel>}
    {page.partial && <p className="warning">部分查询失败，仅展示已核对的匹配记录。</p>}
    {page.bitcoin && <BitcoinDetail data={page.bitcoin} route={route} head={view.head}/>}
    {page.events && <PassEvents data={page.events} route={route}/>}
    {page.pass && <PassPanel pass={page.pass} indexed={indexed}/>}
    {route.startsWith("anchor/") && item?.kind === "block" ? <Anchor block={item} page={page} indexed={indexed}/> :
      page.details?.map(d => <Details key={d.kind} item={d} view={view}/>)}
    {view.indexed === null && !route && <p className="empty">浏览器索引尚不可用，请稍后重试。</p>}
    {view.indexed && (page.blocks || page.txs || page.txError || page.blockError) && <Activity route={route} page={page} subject={item}/>}
  </>
}

function Explorer() {
  const [route, navigate] = useState(current)
  const network = useRef<HTMLDialogElement>(null)
  const restore = useRef<number | null>(null)
  const {state, retry} = useReader(route)
  useEffect(() => {
    let nextPage = false
    const original = history.scrollRestoration
    history.scrollRestoration = "manual"
    function remember(event: MouseEvent) {
      if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
      const link = event.target instanceof Element && event.target.closest("a")
      if (!link || !link.hash.startsWith(prefix)) return
      history.replaceState({...history.state, y: window.scrollY}, "")
      nextPage = link.hasAttribute("data-next")
    }
    function change() {
      if (nextPage) history.replaceState({previous: true}, "")
      nextPage = false
      restore.current = history.state?.y ?? 0
      navigate(current())
    }
    document.addEventListener("click", remember)
    window.addEventListener("hashchange", change)
    return () => {
      history.scrollRestoration = original
      document.removeEventListener("click", remember)
      window.removeEventListener("hashchange", change)
    }
  }, [])
  useEffect(() => {
    if (restore.current === null || (!state.data && !state.code)) return
    document.querySelector("main")?.focus({preventScroll: true})
    window.scrollTo(0, restore.current)
    restore.current = null
  }, [state])
  const section = route.split(/[/?]/)[0]
  const active = ["anchor", "pass", "btc", "history"].includes(section) ? "bitcoin" :
    section === "block" ? "blocks" : section === "transaction" ? "transactions" : section
  const source = state.source ?? "等待连接"
  return <>
    <header><div className="wrap bar">
      <a className="brand" href={prefix}><img width={34} height={34} src={logo} alt=""/>USDB Explorer</a>
      <nav aria-label="主导航">{Object.entries(routes).map(([key, label]) =>
        <a key={key} href={prefix + key} aria-current={active === key ? "page" : undefined}>
          {key === "bitcoin" && <Bitcoin/>}{label}</a>)}</nav>
      <button className="network" onClick={() => network.current?.showModal()} aria-haspopup="dialog">
        <b className={state.data ? "" : "paused"}/>USDB 测试网<ChevronDown/>
      </button>
    </div></header>
    <div className="wrap">
      <aside><span>{app ? "BuckyOS App" : "公开网站"} · 只读</span>
        {route && <a href={prefix}>返回概览</a>}
        <button onClick={retry}><RefreshCw/>刷新</button></aside>
      <main tabIndex={-1}>{state.code ?
        <section role="alert" className="notice"><h1>暂时无法展示</h1>
          <p>{message(state.code)}</p>
          {route.includes("?") && <a href={prefix+route.split("?")[0]}>第一页</a>}
          {active === "bitcoin" && <a href={prefix+"bitcoin"}>返回 Bitcoin 查询</a>}
          <button onClick={retry}>重新查询</button></section> :
        state.data ? <ChainPage data={state.data} route={route}/> : <p className="empty" role="status">正在核对网络与索引…</p>}
      </main>
      <footer><span>来源 · {source}</span><span>{state.data && date(state.data.view.updated)}</span></footer>
    </div>
    <dialog ref={network} aria-label="网络与数据源">
      <div className="section"><h2>网络与数据源</h2><button onClick={() => network.current?.close()}>关闭</button></div>
      <div className="choice">USDB 测试网 <span>已选择</span></div>
      <button className="choice" disabled>USDB 主网 <span>待开放</span></button>
      <Info rows={[["来源", source], ["预期网络", identity.bundle_id], ["Chain ID", identity.chain_id],
        ["创世哈希", identity.genesis_hash], ["Bitcoin 网络", "主网 · 只读"]]}/>
    </dialog>
  </>
}

createRoot(document.getElementById("root")!).render(<Explorer/>)
