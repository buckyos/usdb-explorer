import { useEffect, useRef, useState } from "react"
import { createRoot } from "react-dom/client"
import { ArrowLeftRight, ArrowRight, Bitcoin, Box, Link2, RefreshCw, Search } from "lucide-react"
import { app, address, hash, height, identity, load, overview, readDirectory, reconcileIndex, passId, ReadError, bitcoinRef,
  type Block, type Detail, type Overview, type Page, type Tx, type Events, type BitcoinPage } from "./read"
import {statuses, CopyValue, Panel, Info, Party, References, HistoryPager, format, short, date, money, prefix, blockLink, anchorLink, btcLink, btcBlockLink} from "./shared"
import {Lookup, Navigation, PassCenter, PassPanel, Economics, economicLink, candidateLink} from "./explore"
import {indexStatus, showLag, type IndexStatus} from "./index-status"
import {current, submitSearch, trail, useRoute} from "./navigation"
import {NetworkPicker, PublicLink} from "./network-tools"
import {activeNetwork, preference, rememberSource} from "./networks"
import {Portals} from "./portals"
import {BitcoinAddress} from "./bitcoin-address"
import {mainnetAddress} from "./bitcoin-address-read"
import {BitcoinBrowser, BlockLookup} from "./bitcoin"
import {corePath} from "./bitcoin-read"
import {Trends} from "./trends"
import {ChainLists, callsLink} from "./lists"
import {Favorites, Follow} from "./favorites"
import logo from "../../frontend/overlay/public/assets/usdb/explorer.svg"
import illustration from "./blocks.svg"
import "./style.css"

const messages: Record<string, string> = {
  NETWORK_UNAVAILABLE: "该链接的网络尚未开放或已停用，请核对网络后再查询。",
  INVALID_DIRECTORY: "来源目录配置无效，请联系管理员。",
  SOURCE_UNKNOWN: "此来源已不可用，请打开网络与数据源，重新选择来源。",
  LOGIN_REQUIRED: "BuckyOS 会话已失效，请从桌面重新登录后再试。",
  OWNER_REQUIRED: "请使用当前应用实例所有者的 BuckyOS 会话。",
  AUTH_UNAVAILABLE: "暂时无法验证 BuckyOS 会话。",
  BUSY: "当前服务繁忙，请稍后重试。",
  SOURCE_DENIED: "数据源地址不符合访问策略，请检查地址与域名解析。",
  SOURCES_UNAVAILABLE: "无法读取私有数据源，请检查应用存储或手动选择内置来源。",
  SOURCES_INVALID_STORE: "私有数据源配置损坏，已保留原文件。可手动选择内置来源。",
  SOURCES_CONFLICT: "其他窗口正在更新来源，请重试。",
  INDEX_UNAVAILABLE: "浏览器索引尚不可用，暂时无法查询详情。",
  NETWORK_MISMATCH: `数据源不属于当前网络（${activeNetwork.name}），已停止展示。`,
  CHAIN_IDENTITY_UNAVAILABLE: "数据源暂时无法核验链身份。",
  CHAIN_CONFLICT: "同一高度的区块哈希不一致，已暂停展示。",
  RECHECK_HEAD: "浏览器索引高于当前链头，等待重新核对。",
  RECHECK_ANCHOR: "页面已暂停。请重新查询以核对区块与会话。",
  RATE_LIMITED: "查询过于频繁，请稍后重试。",
  INVALID_RESPONSE: "返回内容无法核对，已停止展示。",
  UNSUPPORTED_VERSION: "此数据源需要其他版本的客户端。",
  INVALID_QUERY: "查询标识或分页参数无效，请检查链接。",
  CALL_MISMATCH: "内部调用与父交易的区块或位置不一致，请重新查询。",
  NOT_FOUND: "当前索引没有这条记录。请检查标识和索引进度。",
  INDEXER_NETWORK_MISMATCH: "Bitcoin 索引网络不匹配，已停止展示。",
  BLOCK_NOT_CANONICAL: "区块已不在规范链上，请按高度重新查询。",
  STATE_CHANGED: "历史状态不匹配，已撤下关联。请从第一页重新查询。",
  ANCHOR_INDEX_NOT_READY: "双链索引正在核对，请稍后再查。",
  TRENDS_DISABLED: "当前数据源未启用统计采样，仍可按区块查询经济报告。",
  TRENDS_UNSUPPORTED: "当前数据源没有提供统计接口，仍可按区块查询经济报告。",
  TRENDS_EMPTY: "目前只有创世块，尚无可统计的出块记录。",
  TRENDS_UNAVAILABLE: "统计样本暂不可用或已过期，请稍后刷新。",
  ANCHOR_INDEX_DISABLED: "此来源未启用双链索引。",
  ANCHOR_NOT_FOUND: "当前索引未找到已核对的关联。回填或历史状态缺失时，仍可能有引用。",
  BITCOIN_NETWORK_MISMATCH: "Bitcoin 网络或创世哈希不匹配，已停止展示。",
  BITCOIN_UNAVAILABLE: "Bitcoin 数据源暂时不可用，无法核对区块。",
  BALANCE_NOT_READY: "余额历史服务正在同步，暂时无法查询。",
  BALANCE_UNSUPPORTED: "来源的余额服务暂不支持这项查询。",
  BALANCE_PRUNED: "来源已裁剪这段余额历史。",
  INDEXER_INCOMPATIBLE: "来源的矿工证索引暂不支持这项查询。",
  ADDRESS_INDEX_UNAVAILABLE: "地址索引暂时不可用，请稍后再试。",
  ADDRESS_INDEX_UNSUPPORTED: "此地址索引不支持所选查询，请检查来源配置。",
  ADDRESS_INDEX_LIMIT: "结果超过地址索引单次查询上限，无法完整展示。",
  ADDRESS_SPEND_CONFLICT: "检测到同一输出被重复花费，本次结果存在冲突，请稍后重新查询。",
  ADDRESS_DISABLED: "当前来源未提供这项地址查询。",
  BITCOIN_DISABLED: "此来源尚未启用 Bitcoin 浏览，请选择支持此功能的数据源。",
  BITCOIN_STATS_DISABLED: "此来源尚未提供 Bitcoin 网络统计，仍可浏览区块与交易。",
  BITCOIN_PRUNED: "此来源已裁剪该区块的历史数据。请切换到保留该高度的来源。",
  BITCOIN_TXINDEX_REQUIRED: "此来源的交易索引尚不可用。请从交易所在的 Bitcoin 区块打开交易。",
  BITCOIN_TX_NOT_FOUND: "未在指定范围找到这笔 Bitcoin 交易，请核对交易 ID 和所在区块。",
  BITCOIN_UNCONFIRMED: "这笔交易尚未确认，目前只展示已确认的 Bitcoin 交易。",
  BLOCK_NOT_FOUND: "此来源未找到所查区块，请核对高度或哈希。",
  INVALID_UPSTREAM_RESPONSE: "上游数据无法核对，请检查来源版本或稍后再试。",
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

type Data = {view: Overview, page: Page, index: IndexStatus}
type State = {route: string, data?: Data, code?: string, source?: string}

function useReader(route: string, sourceId: string) {
  const [state, set] = useState<State>({route})
  const lag = useRef<IndexStatus["observation"]>(undefined)
  const reload = useRef<() => void>(() => {})
  useEffect(() => {
    if (route === "saved") {
      lag.current = undefined
      set({route})
      return
    }
    const replay = /^(anchor|economics)\//.test(route)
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
        lag.current = undefined
        window.clearTimeout(expiry)
        if (app && !disposed) set({route})
        return
      }
      cancel = new AbortController()
      const signal = cancel.signal
      let source: string | undefined
      try {
        if (route === "invalid") throw new ReadError("NETWORK_UNAVAILABLE")
        const scope = {sourceId, signal}
        const sample = await overview(scope)
        let {view} = sample
        if (signal.aborted) return
        source = view.auth.source
        if (app && view.auth.expires <= Date.now()) throw new ReadError("LOGIN_REQUIRED")
        // After resolving a height, retries and shared links must use that exact block.
        const target = replay || /^(btc|bitcoin|passes)\//.test(route) ? current() : route
        const page = await load(target, view, scope)
        if (signal.aborted) return
        let unsettled = false
        if ((!route || route === "blocks") && page.blocks) {
          const result = await reconcileIndex(sample, page.blocks, scope)
          view = result.view
          unsettled = result.unsettled
          if (signal.aborted) return
        }
        if (app) {
          const ms = view.auth.expires - Date.now()
          if (ms <= 0) throw new ReadError("LOGIN_REQUIRED")
          window.clearTimeout(expiry)
          expiry = window.setTimeout(() => {
            stop()
            lag.current = undefined
            set({route, code: "LOGIN_REQUIRED"})
          }, Math.min(ms, 2147483647))
        }
        const block = page.details?.[0]
        if (replay && block?.kind === "block" && current() === target) {
          history.replaceState(history.state, "", target.startsWith("anchor/") ? anchorLink(block.id) : economicLink(block.id))
        }
        if (current() === target && /^passes\/\d+$/.test(target) && page.candidates) {
          history.replaceState(history.state, "", candidateLink(page.candidates))
        }
        if (page.bitcoin && !target.includes("?") && current() === target) {
          history.replaceState(history.state, "", btcLink(page.bitcoin.id))
        }
        const pinned = page.core && corePath(page.core)
        if (pinned && pinned !== target && !target.includes("?") && current() === target) {
          history.replaceState(history.state, "", prefix + pinned)
        }
        const incomplete = page.blockError || page.txError || page.partial
        const index = indexStatus(view, incomplete ? undefined : lag.current, unsettled)
        lag.current = incomplete ? undefined : index.observation
        set({route, data: {view, page, index}, source})
        delay = page.core || page.btcAddress ? 60000 : 15000
      } catch (error) {
        if (signal.aborted) return
        stop()
        lag.current = undefined
        const code = error instanceof ReadError ? error.message : "SOURCE_UNAVAILABLE"
        set({route, code, source})
        window.clearTimeout(expiry)
        if (!["SOURCE_UNAVAILABLE", "AUTH_UNAVAILABLE", "RECHECK_HEAD", "RATE_LIMITED", "INDEX_UNAVAILABLE", "BUSY", "TRENDS_UNAVAILABLE", "TRENDS_EMPTY"].includes(code)) return
        delay = Math.min(120000, delay * 2)
      }
      // Historical replay is explicitly requested, never part of regular polling.
      if (!replay) next = window.setTimeout(refresh, delay + Math.random() * 1000)
    }
    reload.current = () => {
      if (replay) set({route})
      void refresh()
    }
    refresh()
    function visible() {
      if (document.hidden) lag.current = undefined
      if (replay) {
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
      reload.current = () => {}
      stop()
      window.clearTimeout(expiry)
      document.removeEventListener("visibilitychange", visible)
    }
  }, [route, sourceId])
  return {state: state.route === route ? state : {route}, retry: () => reload.current()}
}

const message = (code: string) => Object.hasOwn(messages, code) ? messages[code] : messages.SOURCE_UNAVAILABLE
const count = (value: string | null) => value === null ? "未知" : format(value)
const gas = (item: Block | Tx) => count(item.used) + " / " + count(item.limit)
function SearchBox({bitcoin = false, indexed, core}: {bitcoin?: boolean, indexed: boolean, core: boolean}) {
  const [error, setError] = useState("")
  const [value, setValue] = useState("")
  const [btcMode, select] = useState(bitcoin && indexed)
  const reverse = btcMode && indexed
  const btcAddress = mainnetAddress(value)
  const id = btcAddress?.address ?? value.trim().toLowerCase()
  const kind = btcAddress ? "bitcoin/address" : passId(id) ? "pass" : core && id.length === 64 && bitcoinRef(id) ? "bitcoin/search" : indexed && bitcoinRef(id) && (reverse || id.length === 64) ? "btc" :
    reverse ? null : height(id) ? "block" : address.test(id) ? "address" : hash.test(id) ? "search" : null
  const target = bitcoin && (kind === "block" || kind === "search") ? "anchor" : kind
  const hint = target && {"bitcoin/address":"Bitcoin 主网地址", block: "USDB 区块", address: "USDB 地址", search: "交易或区块", pass: "矿工证", "bitcoin/search": "选择 Bitcoin 区块或交易", anchor: "查询区块锚点", btc:"Bitcoin 区块与 USDB 引用"}[target]
  return <section className={"hero" + (bitcoin ? " bitcoin" : "")}>
    <div className="hero-content">
      <span className="eyebrow">{bitcoin ? "Bitcoin 主网 · " + activeNetwork.name + "关联" : activeNetwork.name + " · Chain ID " + identity.chain_id}</span>
      <h1>{bitcoin ? "探索 Bitcoin 与 USDB" : "探索 USDB 网络"}</h1>
      {bitcoin && indexed && <div className="switch" aria-label="查询方向">
        {[true,false].map(b => <button key={String(b)} aria-pressed={reverse === b}
          onClick={() => {select(b);setError("");setValue("")}}>{b ? "BTC 查引用" : "USDB 查锚点"}</button>)}
      </div>}
      <form role="search" onSubmit={event => {
        event.preventDefault()
        if (!target || (bitcoin && target === "address")) return setError(reverse ? "请输入 BTC 高度、64 位 BTC 区块哈希或铭文 ID。" : bitcoin ?
          "请输入 USDB 区块高度、完整区块哈希或铭文 ID。" : "请输入区块高度、完整地址、哈希或铭文 ID。")
        submitSearch(prefix + target + "/" + id)
      }}>
        <Search/><input aria-label="搜索链上数据" autoComplete="off" maxLength={90} value={value}
          onChange={event => { setValue(event.target.value); setError("") }}
          placeholder={reverse ? "BTC 地址、高度、区块哈希或铭文 ID" : bitcoin ? "BTC 地址、USDB 高度、区块哈希或铭文 ID" : "区块高度、完整哈希、地址或铭文 ID"} required/>
        <button className="primary">搜索</button>
      </form>
      <p role="status" className={error ? "warn" : "hint"}>{error || (id && hint) ||
        (reverse ? "查看一个 BTC 区块被哪些 USDB 区块引用。" : bitcoin ? "按 USDB 区块核对历史状态，按铭文 ID 查询当前矿工证。" : "")}</p>
    </div>
    {bitcoin ? <Bitcoin className="btc-mark" aria-hidden="true"/> : <img src={illustration} alt=""/>}
  </section>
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

function Metrics({view, index}: {view: Overview, index: IndexStatus}) {
  return <div className="twins">
    <section className="panel">
      <div className="section"><h2><Box/>{activeNetwork.name}</h2><span
        className={"index-status " + (index.normal ? "pill" : "warn")}>
        {index.label}{index.gap !== null && index.gap > 0n && " · 相差 " + format(String(index.gap)) + " 块"}
      </span></div>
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

function Anchor({block, page, indexed, core}: {block: Block, page: Page, indexed: boolean, core: boolean}) {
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
          <div><span>{activeNetwork.name}</span><strong>#{format(block.height)}</strong></div>
        </div>
        <Info rows={[["锚点复用年龄", format(a.age) + " 个 USDB 区块" + (a.age === "0" ? " · 首次使用" : "")],
          ["所选矿工证", <CopyValue value={a.id}/>], ["锚点策略", "v1 · 节点已核对本块经济报告"]]}/>
        <References data={a}/>
      </>}
    </Panel>
    {a?.profile && <PassPanel pass={a.profile} historical indexed={indexed} core={core}/>}
    {a?.issue && <p className="warning">历史矿工证不可用。{message(a.issue)}</p>}
    {a && <Panel label="本块发行与手续费" extra={<a href={economicLink(block.id)}>查看逐笔分账 <ArrowRight/></a>}>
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
        ["经济报告", <a href={economicLink(item.id)}>查看区块经济 <ArrowRight/></a>],
        ["交易数", <a href={blockLink(item.id)}>{format(item.count)} 笔交易</a>]]}/>
    </Panel>
  }
  if (item.kind === "address") return <Panel label="地址详情" extra={<a href={callsLink("address", item.id)}>查看地址内部交易 <ArrowRight/></a>}>
    <Follow kind="address" id={item.id}/>
    <Info rows={[["地址", <CopyValue value={item.id}/>], ["索引余额", money(item.balance)]]}/>
  </Panel>
  return <Panel label="交易详情" extra={item.status}>
    {item.block && <div className="bridge">
      <a href={economicLink(item.blockHash ?? item.block)}>查看本块分账 <ArrowRight/></a>
      <a href={callsLink("transaction", item.id)}>查看交易内部调用 <ArrowRight/></a>
    </div>}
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

function IndexCard({index, head, core}: {index: NonNullable<Overview["anchors"]>, head: string, core: boolean}) {
  const {latest, tip, limit, btcHash} = index
  if (!limit) return <p className="warning">双链索引暂不可用。仍可按 USDB 区块单独核对锚点。</p>
  return <section className="panel index-card" aria-label="双链索引">
    <div><small>Bitcoin 链头</small>
      {tip ? <a href={core ? btcBlockLink(tip.hash) : btcLink(tip.hash)}>#{format(tip.n)} <ArrowRight/></a> : "暂不可用"}</div>
    <div><small>已索引的最近锚点</small>
      {latest ? <div className="pair">
        {btcHash ? <a href={btcLink(btcHash)}>BTC #{format(latest.btc)}</a> : <span>BTC #{format(latest.btc)} · 待核对</span>}
        <Link2/><a href={anchorLink(latest.hash)}>USDB #{format(latest.n)}</a></div> : "等待首个区块"}</div>
    <div><small>USDB 关联索引 · {limit.through === head ? "已追上" : "回填中"}</small>
      <span>{format(limit.through)} / {format(head)}</span></div>
  </section>
}

function BitcoinDetail({data, route, head, core}: {data: BitcoinPage, route: string, head: string, core: boolean}) {
  const {n, id, header, count, first, last, limit} = data
  return <>
    <Panel label={<><Bitcoin/>Bitcoin 区块 #{format(n)}</>} extra={<a href={prefix+"bitcoin"}>返回 Bitcoin 查询</a>}>
      <Info rows={[["BTC 区块哈希", <CopyValue value={id}/>]]}/>
      {core && <div className="bridge"><a href={btcBlockLink(id)}>查看 Bitcoin 区块与交易 <ArrowRight/></a></div>}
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
  const {view, page, index} = data
  if (page.btcAddress) return <BitcoinAddress page={page.btcAddress} view={view} route={route} message={message}/>
  if (page.core) return <BitcoinBrowser page={page.core} view={view} route={route} message={message}/>
  const core = view.bitcoinAvailable
  const indexed = !!view.anchors
  const item = page.details?.[0]
  return <>
    {index.delayed && showLag(route) && <p className="warning index-delay" role="status">
      USDB 索引持续延迟，链头 #{format(view.head)}，已索引至 #{format(view.indexed!)}。最新记录可能稍后显示。
    </p>}
    {(!route || route === "bitcoin") && <>
      <SearchBox key={route} bitcoin={!!route} indexed={indexed} core={core}/>
      {!route && <Portals view={view} page={page} route={route}/>}
      <Metrics view={view} index={index}/>
      {view.anchors && <IndexCard index={view.anchors} head={view.head} core={core}/>}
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
    {route && <Portals view={view} page={page} route={route}/>}
    {page.partial && <p className="warning">部分查询失败，仅展示已核对的匹配记录。</p>}
    {page.trends && <Trends data={page.trends} view={view} message={message}/>}
    {(page.accounts || page.calls) && <ChainLists page={page} route={route} view={view}/>}
    {page.bitcoin && <BitcoinDetail data={page.bitcoin} route={route} head={view.head} core={core}/>}
    {page.events && <PassEvents data={page.events} route={route}/>}
    {page.candidates && <PassCenter data={page.candidates} route={route} indexed={indexed} core={core}/>}
    {page.pass && <PassPanel pass={page.pass} pinned={route.split("/").length > 2} indexed={indexed} core={core}/>}
    {route.split("/")[0] === "economics" ? <Economics page={page} view={view} message={message}/> :
      route.startsWith("anchor/") && item?.kind === "block" ? <Anchor block={item} page={page} indexed={indexed} core={core}/> :
      page.details?.map(d => <Details key={d.kind} item={d} view={view}/>)}
    {view.indexed === null && !route && <p className="empty">浏览器索引尚不可用，请稍后重试。</p>}
    {view.indexed && (page.blocks || page.txs || page.txError || page.blockError) && <Activity route={route} page={page} subject={item}/>}
  </>
}

function Client() {
  const [id, choose] = useState(preference)
  const [temporary, setTemporary] = useState(false)
  const [attempt, retry] = useState(0)
  const [problem, report] = useState("")
  // Resolve the instance default locally before forwarding even an overview.
  // Pin the tab so later default changes never redirect an existing query.
  useEffect(() => {
    if (id !== null) return
    const controller = new AbortController()
    report("")
    readDirectory(controller.signal).then(auth => {
      if (controller.signal.aborted) return
      if (auth.expires <= Date.now()) throw new ReadError("LOGIN_REQUIRED")
      const settings = auth.directory.settings
      if (!settings?.preferred) throw new ReadError(settings?.error || "INVALID_DIRECTORY")
      setTemporary(!rememberSource(settings.preferred))
      choose(settings.preferred)
    }).catch(error => {
      if (!controller.signal.aborted) report(message(error instanceof ReadError ? error.message : "SOURCE_UNAVAILABLE"))
    })
    return () => controller.abort()
  }, [id, attempt])
  function select(next: string) {
    setTemporary(!rememberSource(next))
    history.replaceState(null, "", prefix)
    window.scrollTo(0, 0)
    choose(next)
  }
  if (id === null) return <main className="wrap"><section className="notice">
    <h1>USDB Explorer</h1>
    {problem ? <><p role="alert">{problem}</p><button onClick={() => retry(n => n+1)}>重试</button>
      <NetworkPicker id="" saved={false} select={select}/></> : <p role="status">正在读取应用的数据源设置…</p>}
  </section></main>
  return <Explorer key={id} sourceId={id} select={select} temporary={temporary}/>
}

function Explorer({sourceId, select, temporary}: {sourceId: string, select: (id: string) => void, temporary: boolean}) {
  const {route, restorePosition} = useRoute(sourceId)
  const {state, retry} = useReader(route, sourceId)
  const saved = route === "saved"
  const txid = /^bitcoin\/tx\/([a-f0-9]{64})$/.exec(route)?.[1]
  const blockRef = /^bitcoin\/block\/([^?]+)/.exec(route)?.[1]
  const [reload, refresh] = useState(0)
  useEffect(() => {
    if (state.data || state.code) restorePosition()
  }, [state])
  const {active, path} = trail(route, state.data?.page)
  const core = state.data?.page.core
  const observed = core && core.kind !== "search" ? core.updated : undefined
  const sourceName = state.data?.view.auth.directory.sources.find(item => item.id === sourceId)?.label
  const source = saved ? (app ? "当前应用的私有存储" : "当前浏览器") :
    state.source ?? (state.code ? "尚未核对" : "等待连接")
  return <>
    <header><div className="wrap bar">
      <a className="brand" href={prefix}><img width={34} height={34} src={logo} alt=""/>USDB Explorer</a>
      <Navigation active={active} key={route}/>
      <NetworkPicker id={sourceId} view={state.data?.view} saved={saved} select={select}/>
    </div></header>
    <div className="wrap">
      <aside>
        {path}
        {!saved && sourceId && sourceId !== "default" && <b className="source-badge">{sourceName ?? (sourceId.startsWith("user-") ? "自定义来源" : sourceId)}</b>}
        <div className="page-actions">
          {state.data && <PublicLink route={route} {...state.data}/>}
          <button onClick={saved ? () => refresh(n => n+1) : retry}><RefreshCw/>刷新</button>
        </div>
      </aside>
      {temporary && <p className="warning">无法保存来源选择，重新加载后请核对来源。</p>}
      <main tabIndex={-1}>{saved ? <Favorites key={reload} onReady={restorePosition}/> : state.code ?
        <>{route === "passes" && state.code === "NOT_FOUND" && <Lookup/>}
        <section role="alert" className="notice"><h1>暂时无法展示</h1>
          <p>{route === "passes" && state.code === "NOT_FOUND" ?
            "数据源没有提供候选列表，仍可尝试按铭文 ID 查询。" : message(state.code)}</p>
          {route.includes("?") && <a href={prefix+route.split("?")[0]}>第一页</a>}
          {active === "internal-transactions" && route.split(/[/?]/)[0] !== active &&
            <a href={prefix + route.split("/").slice(0, 2).join("/")}>返回详情</a>}
          {txid && state.code === "BITCOIN_TXINDEX_REQUIRED" && <BlockLookup key={txid} txid={txid}/>}
          {state.code === "BITCOIN_PRUNED" && blockRef && bitcoinRef(blockRef) &&
            <a href={btcLink(blockRef)}>尝试核对 USDB 引用</a>}
          {active === "bitcoin" && <a href={prefix+"bitcoin"}>返回 Bitcoin 查询</a>}
          {active === "passes" && route !== "passes" && <a href={prefix+"passes"}>返回矿工证中心</a>}
          {active === "trends" && <a href={prefix+"economics"}>查询单块经济</a>}
          {active === "economics" && <a href={prefix+"economics"}>返回区块经济</a>}
          <button onClick={retry}>重新查询</button></section></> :
        state.data ? <ChainPage data={state.data} route={route}/> : <p className="empty" role="status">正在核对网络与索引…</p>}
      </main>
      <footer><span>来源 · {source}{app && source?.startsWith("http://") && " · HTTP 未加密"}</span><a href="./NOTICE.txt" target="_blank" rel="noopener noreferrer">第三方声明</a><span>{state.data && date(observed ?? state.data.view.updated)}</span></footer>
    </div>
  </>
}

createRoot(document.getElementById("root")!).render(<Client/>)
