import { useEffect, useRef, useState, type ReactNode } from "react"
import { createRoot } from "react-dom/client"
import { Activity, ArrowLeftRight, ArrowRight, Box, ChevronDown, Layers, RefreshCw, Search } from "lucide-react"
import { app, address, hash, height, identity, load, overview, ReadError, session,
  type Block, type Detail, type Overview, type Page, type Tx } from "./read"
import logo from "../../frontend/overlay/public/assets/usdb/logo.png"
import illustration from "./blocks.svg"
import "./style.css"

const routes = {"": "概览", blocks: "区块", transactions: "交易"}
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
  RATE_LIMITED: "查询过于频繁，请稍后重试。",
  INVALID_RESPONSE: "返回内容无法核对，已停止展示。",
  UNSUPPORTED_VERSION: "此数据源需要其他版本的客户端。",
  INVALID_QUERY: "无效的区块、交易或地址标识。",
  NOT_FOUND: "当前索引没有这条记录。请检查标识和索引进度。",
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
        const auth = await session(signal)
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
        const view = await overview(signal)
        const page = await load(route, view, signal)
        if (signal.aborted) return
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
      next = window.setTimeout(refresh, delay + Math.random() * 1000)
    }
    refresh()
    document.addEventListener("visibilitychange", refresh)
    return () => {
      disposed = true
      stop()
      window.clearTimeout(expiry)
      document.removeEventListener("visibilitychange", refresh)
    }
  }, [route, attempt])
  return {state: state.route === route ? state : {route}, retry: () => {set({route}); reload(n => n + 1)}}
}

function SearchBox() {
  const [error, setError] = useState("")
  return <section className="hero">
    <div className="hero-content">
      <span className="eyebrow">USDB 测试网 <i/> Chain ID {identity.chain_id}</span>
      <h1>探索 USDB 网络</h1>
      <form role="search" onSubmit={event => {
        event.preventDefault()
        const id = String(new FormData(event.currentTarget).get("query")).trim().toLowerCase()
        const kind = height(id) ? "block" : address.test(id) ? "address" : hash.test(id) ? "search" : null
        if (!kind) return setError("输入十进制区块高度，或以 0x 开头的完整地址、哈希。")
        location.hash = prefix + kind + "/" + id
      }}>
        <Search/><input name="query" aria-label="搜索链上数据" autoComplete="off" maxLength={80}
          placeholder="区块高度、交易或区块哈希、地址" required/>
        <button className="primary">搜索</button>
      </form>
      <p id="feedback" role="status">{error}</p>
    </div>
    <img src={illustration} alt=""/>
  </section>
}

function Party({id, full = false}: {id: string | null, full?: boolean}) {
  return id ? <a href={prefix + "address/" + id}>{full ? id : short(id)}</a> : <>未知</>
}

function Panel({label, extra, children}: {label: ReactNode, extra?: ReactNode, children: ReactNode}) {
  return <section className="panel"><div className="section"><h2>{label}</h2>{extra}</div>{children}</section>
}

function BlockRow({block}: {block: Block}) {
  return <div className="row">
    <span className="symbol"><Box/></span>
    <div><a href={prefix + "block/" + block.id}>#{format(block.height)}</a><small>矿工 <Party id={block.miner}/></small></div>
    <div>{format(block.count)} 笔交易<small>{date(block.time)}</small></div>
  </div>
}

function TxRow({tx}: {tx: Tx}) {
  return <div className="row">
    <span className="symbol tx"><ArrowLeftRight/></span>
    <div><a href={prefix + "transaction/" + tx.id}>{short(tx.id)}</a>
      <small><Party id={tx.from}/> → {tx.to ? <Party id={tx.to}/> : "无接收地址"}</small></div>
    <div>{money(tx.amount)}<small>{tx.status}</small></div>
  </div>
}

function Info({rows}: {rows: [string, ReactNode][]}) {
  return <dl>{rows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
}

function Details({item}: {item: Detail}) {
  if (item.kind === "block") return <Panel label={<>区块 #{format(item.height)}</>}>
    <Info rows={[["区块哈希", item.id], ["出块时间", date(item.time)], ["矿工", <Party id={item.miner} full/>],
      ["交易数", format(item.count)]]}/>
  </Panel>
  if (item.kind === "address") return <Panel label="地址详情">
    <Info rows={[["地址", item.id], ["索引余额", money(item.balance)]]}/>
  </Panel>
  return <Panel label="交易详情" extra={item.status}>
    <Info rows={[["交易哈希", item.id], ["打包时间", date(item.time)],
      ["所属区块", <a href={prefix + "block/" + item.block}>#{format(item.block)}</a>],
      ["发送地址", <Party id={item.from} full/>], ["接收地址", item.to ? <Party id={item.to} full/> : "无接收地址"],
      ["交易金额", money(item.amount)], ["实际手续费", money(item.fee)]]}/>
  </Panel>
}

function ChainPage({data, route}: {data: Data, route: string}) {
  const {view, page} = data
  const gap = view.indexed ? BigInt(view.head) - BigInt(view.indexed) : null
  const label = view.indexed === null ? (view.status === "empty" ? "尚未索引" : "暂不可用")
    : gap ? `落后 ${gap} 个区块` : "已追上链头"
  const limit = route ? 100 : 4
  const more = (target: string) => !route && <a href={prefix + target}>查看更多 <ArrowRight/></a>
  return <>
    {gap !== null && gap > 0n && <p className="warning">索引落后，当前可查询到高度 {format(view.indexed!)}。</p>}
    {!route && <>
      <SearchBox/>
      <div className="metrics">
        <article><div><Box/>USDB 区块高度</div><strong>{format(view.head)}</strong>
          <small>采样于 {date(view.updated).split(" ").slice(1).join(" ")}</small></article>
        <article><div><Layers/>浏览器索引高度</div><strong>{view.indexed ? format(view.indexed) : "未知"}</strong>
          <small className={gap === 0n ? "pill" : "warn"}>{label}</small></article>
        <article><div><Activity/>BTC 稳定高度</div><strong>{view.stable ? format(view.stable) : "未知"}</strong>
          <small>矿工证索引 · {view.state === "ready" ? "就绪" : view.state === "syncing" ? "同步中" : "暂不可用"}</small></article>
      </div>
    </>}
    {page.partial && <p className="warning">部分查询失败，仅展示已核对的匹配记录。</p>}
    {page.details?.map(item => <Details key={item.kind} item={item}/>)}
    {view.indexed === null && <p className="empty">浏览器索引{label}，请稍后重试。</p>}
    {!page.details && view.indexed && <div className={route ? "" : "columns"}>
      {route !== "transactions" && <Panel label={<><Box/>最新区块</>} extra={more("blocks")}>
        {page.blocks?.length ? page.blocks.slice(0, limit).map(b => <BlockRow key={b.id} block={b}/>) :
          <p className="empty">{page.blocks ? "暂无区块" : "区块列表暂时无法读取"}</p>}
      </Panel>}
      {route !== "blocks" && <Panel label={<><ArrowLeftRight/>最新交易</>} extra={more("transactions")}>
        {page.txs?.length ? page.txs.slice(0, limit).map(t => <TxRow key={t.id} tx={t}/>) :
          <p className="empty">{page.txs ? "暂无已打包交易" : "交易列表暂时无法读取"}</p>}
      </Panel>}
    </div>}
  </>
}

function Explorer() {
  const [route, navigate] = useState(current)
  const network = useRef<HTMLDialogElement>(null)
  const {state, retry} = useReader(route)
  useEffect(() => {
    function change() { navigate(current()); window.scrollTo(0, 0) }
    window.addEventListener("hashchange", change)
    return () => window.removeEventListener("hashchange", change)
  }, [])
  const source = state.source ?? "等待连接"
  return <>
    <header><div className="wrap bar">
      <a className="brand" href={prefix}><img width={34} height={34} src={logo} alt=""/>USDB Explorer</a>
      <nav aria-label="主导航">{Object.entries(routes).map(([key, label]) =>
        <a key={key} href={prefix + key} aria-current={route === key ? "page" : undefined}>{label}</a>)}</nav>
      <button className="network" onClick={() => network.current?.showModal()} aria-haspopup="dialog">
        <b className={state.data ? "" : "paused"}/>USDB 测试网<ChevronDown/>
      </button>
    </div></header>
    <div className="wrap">
      <aside><span>{app ? "BuckyOS App" : "公开网站"} · 只读</span>
        {route && <a href={prefix}>返回概览</a>}
        <button onClick={retry}><RefreshCw/>刷新</button></aside>
      <main>{state.code ?
        <section role="alert" className="notice"><h1>暂时无法展示</h1>
          <p>{Object.hasOwn(messages, state.code) ? messages[state.code] : messages.SOURCE_UNAVAILABLE}</p>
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
        ["创世哈希", identity.genesis_hash], ["Bitcoin 网络", "主网 · 仅查看索引"]]}/>
    </dialog>
  </>
}

createRoot(document.getElementById("root")!).render(<Explorer/>)
