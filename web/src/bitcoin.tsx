import {useState} from "react"
import {ArrowRight, ArrowRightLeft, Bitcoin, Box, Boxes, CheckCircle2, Link2, Search} from "lucide-react"
import {activeNetwork} from "./networks"
import {bitcoinRef, hash, height, passId, type Overview} from "./read"
import {type CorePage} from "./bitcoin-read"
import {digest} from "./read-common"
import {submitSearch} from "./navigation"
import {anchorLink, blockLink, btcBlockLink, btcLink, btcTxLink, CopyValue, date, format, HistoryPager,
  Info, Panel, prefix, short} from "./shared"
import {BitcoinStats, paidRate, Pending, StatsLink} from "./bitcoin-stats"
import {mainnetAddress} from "./bitcoin-address-read"
import {BitcoinParty} from "./bitcoin-address"
import "./bitcoin.css"

type Summary = Extract<CorePage, {kind: "overview"}>
type Detail = Extract<CorePage, {kind: "block" | "tx"}>
const num = (n: number) => format(String(n))
const fee = (sats?: string) => sats === undefined ? "未提供" : format(sats) + " sat"
function amount(sats: string) {
  const digits = sats.padStart(9, "0")
  return format(digits.slice(0, -8)) + "." + digits.slice(-8) + " BTC"
}

function SearchBar({indexed}: {indexed: boolean}) {
  const modes = ["Bitcoin", ...(indexed ? ["BTC 查引用"] : []), "USDB 查锚点"]
  const [selection, select] = useState(modes[0])
  const [value, setValue] = useState("")
  const [error, setError] = useState(false)
  const mode = modes.includes(selection) ? selection : modes[0]
  const usdb = mode === "USDB 查锚点", reverse = mode === "BTC 查引用"
  const placeholder = usdb ? "USDB 高度、区块哈希或铭文 ID" : reverse ? "BTC 高度或区块哈希" : "BTC 地址、高度、区块哈希或交易 ID"
  const id = value.trim().toLowerCase()
  const address = mode === "Bitcoin" && mainnetAddress(value)
  const target = address ? prefix + "bitcoin/address/" + address.address : passId(id) ? prefix + "pass/" + id : usdb ? (height(id) || hash.test(id)) && anchorLink(id) :
    bitcoinRef(id) && (reverse ? btcLink(id) : id.length === 64 ? prefix + "bitcoin/search/" + id : btcBlockLink(id))
  return <div className="btc-search">
    <div className="switch" aria-label="查询方向">
      {modes.map(name => <button key={name} aria-pressed={mode === name}
        onClick={() => {select(name); setError(false)}}>{name}</button>)}
    </div>
    <form role="search" onSubmit={event => {
      event.preventDefault()
      if (target) submitSearch(target)
      else setError(true)
    }}>
      <Search/><input aria-label="搜索链上数据" autoComplete="off" maxLength={90} value={value}
        onChange={event => {setValue(event.target.value); setError(false)}} placeholder={placeholder} required/>
      <button className="primary">搜索</button>
    </form>
    {error && <p role="alert" className="warn">请输入{placeholder}。</p>}
  </div>
}

export function BlockLookup({txid}: {txid: string}) {
  const [value, setValue] = useState("")
  const [error, setError] = useState(false)
  const hash = value.trim().toLowerCase()
  return <div className="btc-lookup">
    <p>已知所在区块时，可指定区块哈希查询这笔交易，无需全局交易索引。</p>
    <form onSubmit={event => {
      event.preventDefault()
      if (digest.test(hash)) submitSearch(btcTxLink(txid, hash))
      else setError(true)
    }}>
      <input aria-label="所在区块哈希" placeholder="64 位 BTC 区块哈希" autoComplete="off" required
        value={value} onChange={event => {setValue(event.target.value); setError(false)}}/>
      <button className="primary">查块内交易</button>
    </form>
    {error && <p role="alert" className="warn">请输入完整的 Bitcoin 区块哈希。</p>}
  </div>
}

function Relations({view}: {view: Overview}) {
  const {anchors} = view
  return <Panel label={<><Link2/>最近引用的 BTC 高度</>} extra={activeNetwork.name}>
    {anchors?.limit ? <p className="coverage">已覆盖 USDB 创世至 #{format(anchors.limit.through)}
      {anchors.limit.through !== view.head && "，尚未覆盖链头"}。</p> :
      <p className="coverage">{anchors ? "双链索引暂时不可用。" : "此来源未启用双链索引。"}</p>}
    {anchors?.recent.map(span => <div className="row" key={span.btc}>
      <div><a href={btcLink(span.btc)}>BTC #{format(span.btc)} <ArrowRight/></a>
        <small>USDB #{format(span.first)} – #{format(span.last)}</small></div>
      <div>{format(String(BigInt(span.last) - BigInt(span.first) + 1n))} 个区块
        <small><a href={blockLink(span.last)}>查看末次引用</a></small></div>
    </div>)}
    {view.indexedHash && <div className="bridge">
      <a href={anchorLink(view.indexedHash)}>核对 USDB #{format(view.indexed!)} 锚点 <ArrowRight/></a>
    </div>}
  </Panel>
}

const indexLabels: Record<string, string> = {ready:"已就绪", syncing:"同步中", disabled:"未启用", unavailable:"暂不可用"}
function Dashboard({page, route, view, message}: {page: Summary, route: string, view: Overview, message: (code: string) => string}) {
  const {list, node, issue, tip} = page
  const more = route.includes("?")
  return <>
    <section className="hero bitcoin btc-hero">
      <div className="btc-title">
        <Bitcoin aria-hidden="true"/>
        <div><h1>Bitcoin 主网</h1>
          {tip ? <a href={btcBlockLink(tip.hash)}>#{num(tip.n)} <ArrowRight/></a> : <span>链头暂不可用</span>}
        </div>
      </div>
      <SearchBar indexed={!!view.anchors}/>
    </section>
    {view.bitcoinStats && <div className="btc-stats-entry"><StatsLink/></div>}
    {issue && <p role="status" className="warning">{message(issue)}</p>}
    <section aria-label="Bitcoin 数据范围" className="btc-stats">
      <div><small>BH 稳定高度</small><b>{view.stable ? "#" + format(view.stable) : "未知"}</b></div>
      <div><small>矿工证索引</small><b>{view.committed ? "#" + format(view.committed) : "未知"}</b></div>
      <div><small>交易索引</small><b>{node ? indexLabels[node.index] : "未知"}</b></div>
      <div><small>区块数据</small><b>{!node ? "未知" : node.oldest === null ? "未裁剪" : "#" + num(node.oldest) + " 起"}</b></div>
    </section>
    {node && (node.index !== "ready" || node.oldest !== null) && <p className="btc-note">
      {node.index !== "ready" && "按交易 ID 搜索可能不可用，可从所在区块打开交易。"}
      {node.oldest !== null && "较早的区块已裁剪，仍可浏览区块头。"}
    </p>}
    <div className="btc-feed">
      <div>
        <Panel label={<><Boxes/>{more ? "历史区块" : "最新区块"}</>} extra={list && date(list.updated)}>
          {!list ? <p className="empty">区块列表暂不可用</p> : list.items.map(h =>
            <a className="btc-entry" key={h.hash} href={btcBlockLink(h.hash)} title={h.hash}>
              <Box aria-hidden="true"/>
              <span><b>#{num(h.n)}</b><small>{date(h.time)}</small></span>
              <span className="btc-digest">{short(h.hash)}</span>
              <span>{num(h.count)} 笔交易<small>{num(h.confirmations)} 次确认</small></span>
              <ArrowRight aria-hidden="true"/>
            </a>)}
        </Panel>
        <HistoryPager route={route} path={prefix + "bitcoin"} next={list?.next}/>
      </div>
      <Relations view={view}/>
    </div>
  </>
}

function SummaryPanel({page, view}: {page: Detail, view: Overview}) {
  const {header: h, size, weight} = page
  const block = page.kind === "block"
  return <Panel label={block ? <><Box/>Bitcoin 区块 #{num(h.n)}</> :
    <><ArrowRightLeft/>{page.coinbase ? "Coinbase 交易" : "Bitcoin 交易"}</>}
    extra={<span className="btc-confirmed"><CheckCircle2/>{num(h.confirmations)} 次确认</span>}>
    {block ? <Info rows={[
      ["区块哈希", <CopyValue value={h.hash}/>],
      ["父区块", h.previous ? <a href={btcBlockLink(h.previous)}>{h.previous}</a> : "创世块"],
    ]}/> : <Info rows={[
      ["交易 ID", <CopyValue value={page.id}/>],
      ["所在区块", <a href={btcBlockLink(h.hash)}>#{num(h.n)} · {short(h.hash)} <ArrowRight/></a>],
    ]}/>}
    <div className="btc-stats">
      <div><small>出块时间</small><b>{date(h.time)}</b></div>
      <div><small>{block ? "交易数" : "输出总额"}</small><b>{block ? num(h.count) : amount(page.amount)}</b></div>
      <div><small>{block ? "区块手续费" : "手续费"}</small>
        <b>{!block && page.coinbase ? "不适用" : fee(page.fee)}</b>
        {!block && page.fee !== undefined && <small>实际费率 ≈ {paidRate(page.fee, page.vsize)}</small>}</div>
      <div><small>重量 · 大小{!block && " · 虚拟大小"}</small>
        <b>{num(weight)} WU · {num(size)} B{!block && " · " + num(page.vsize) + " vB"}</b></div>
    </div>
    {!block && !page.coinbase && page.fee === undefined &&
      <p className="btc-note">前序输出数据不完整，无法核算整笔交易的手续费。</p>}
    <div className="bridge">
      <span><Link2/>{activeNetwork.name} · 区块引用</span>
      {view.anchors ? <a href={btcLink(h.hash)}>查看{!block && "所在"}区块的 USDB 引用 <ArrowRight/></a> : "此来源未启用双链索引"}
    </div>
  </Panel>
}

function Transaction({tx}: {tx: Extract<Detail, {kind: "tx"}>}) {
  return <div className="columns btc-flow">
    <Panel label="输入" extra={num(tx.inputCount) + " 项"}>
      {!tx.inputs.length && <p className="empty">输入已在前页列完</p>}
      {tx.inputs.map(item => <div className="btc-leg" key={item.index}>
        <small>输入 #{item.index}</small>
        {item.id ? <>
          <a href={btcTxLink(item.id)} title={item.id}>前序交易 {short(item.id)} · 输出 #{item.vout}</a>
          {item.prevout ? <>
            {item.prevout.address && <BitcoinParty value={item.prevout.address}/>}
            <small>{item.prevout.type}</small><b>{amount(item.prevout.value)}</b>
          </> : <small>前序输出金额未知</small>}
        </> : <b>Coinbase · 出块奖励</b>}
      </div>)}
    </Panel>
    <Panel label="输出" extra={num(tx.outputCount) + " 项"}>
      {!tx.outputs.length && <p className="empty">输出已在前页列完</p>}
      {tx.outputs.map(item => <div className="btc-leg" key={item.index}>
        <small>输出 #{item.index} · {item.type}</small>
        {item.address ? <BitcoinParty value={item.address}/> : <span>无可用地址</span>}
        <b>{amount(item.value)}</b>
      </div>)}
    </Panel>
  </div>
}

export function BitcoinBrowser({page, view, route, message}: {
  page: CorePage, view: Overview, route: string, message: (code: string) => string
}) {
  if (page.kind === "stats") return <BitcoinStats stats={page} source={view.auth.source}/>
  if (page.kind === "pending") return <Pending id={page.id} stats={view.bitcoinStats}/>
  if (page.kind === "overview") return <Dashboard page={page} route={route} view={view} message={message}/>
  if (page.kind === "search") return <Panel label="选择 Bitcoin 查询类型">
    <p>区块哈希与交易 ID 都是 64 位十六进制。请选择要查询的记录。</p>
    <CopyValue value={page.ref}/>
    <div className="bridge">
      <a href={btcBlockLink(page.ref)}><Box/>查询 BTC 区块 <ArrowRight/></a>
      <a href={btcTxLink(page.ref)}><ArrowRightLeft/>查询 BTC 交易 <ArrowRight/></a>
      {view.anchors && <a href={btcLink(page.ref)}><Link2/>查询 USDB 引用 <ArrowRight/></a>}
    </div>
    <BlockLookup txid={page.ref}/>
  </Panel>
  const block = page.header.hash
  return <>
    <SummaryPanel page={page} view={view}/>
    {page.kind === "block" ? <Panel label="区块内交易"
      extra={`${num(page.offset + 1)} – ${num(page.offset + page.ids.length)} / ${num(page.header.count)}`}>
      {page.ids.map((id, i) => <a className="btc-id" href={btcTxLink(id, block)} key={id}>
        <small>#{page.offset + i}</small><span>{id}</span><ArrowRight/>
      </a>)}
    </Panel> : <Transaction tx={page}/>}
    <HistoryPager route={route} path={page.kind === "block" ? btcBlockLink(block) : btcTxLink(page.id, block)} next={page.next}/>
  </>
}
