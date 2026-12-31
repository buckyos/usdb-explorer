import {BitcoinParty} from "./bitcoin-address"
import {mainnetAddress} from "./bitcoin-address-read"
import {submitSearch} from "./navigation"
import {activeNetwork} from "./networks"
import {useEffect, useRef, useState} from "react"
import {ArrowRight, ArrowLeftRight, BadgeCheck, Bitcoin, Box, ChartPie, ChevronDown, GitBranch, ListOrdered, ChartNoAxesCombined, Search, Star, Zap} from "lucide-react"
import {bitcoinRef, hash, height, identity, passId, snapshotPath, type Candidates, type MinerPass, type Overview, type Page} from "./read"
import {statuses, CopyValue, Panel, Info, Party, References, format, short, date, money, prefix, blockLink, anchorLink, btcLink, btcBlockLink} from "./shared"
import {Follow} from "./favorites"

export function Navigation({active}: {active: string}) {
  const [open, toggle] = useState(false)
  const menu = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (!open) return
    const outside = (e: Event) => {
      if (e.target instanceof Node && !menu.current?.contains(e.target)) toggle(false)
    }
    document.addEventListener("pointerdown", outside)
    document.addEventListener("focusin", outside)
    return () => {
      document.removeEventListener("pointerdown", outside)
      document.removeEventListener("focusin", outside)
    }
  }, [open])
  const current = (id: string) => active === id ? "page" : undefined
  return <nav aria-label="主导航">
    <a href={prefix} aria-current={current("")}>概览</a>
    <div className="nav-group" ref={menu}
      onKeyDown={e => {if (e.key === "Escape") {toggle(false); trigger.current?.focus()}}}>
      <button ref={trigger} aria-expanded={open} aria-controls="chain-menu" onClick={() => toggle(!open)}
        className={current("blocks") || current("transactions") || current("accounts") || current("trends") || current("internal-transactions") ? "selected" : ""}>USDB<ChevronDown/></button>
      <div id="chain-menu" hidden={!open} onClick={() => toggle(false)}>
        <a href={prefix+"blocks"} aria-current={current("blocks")}><Box/>区块</a>
        <a href={prefix+"transactions"} aria-current={current("transactions")}><ArrowLeftRight/>交易</a>
        <a href={prefix+"internal-transactions"} aria-current={current("internal-transactions")}><GitBranch/>内部交易</a>
        <a href={prefix+"accounts"} aria-current={current("accounts")}><ListOrdered/>账户排行</a>
        <a href={prefix+"trends"} aria-current={current("trends")}><ChartNoAxesCombined/>统计与趋势</a>
      </div>
    </div>
    <a href={prefix+"bitcoin"} aria-current={current("bitcoin")}><Bitcoin/>Bitcoin</a>
    <a href={prefix+"passes"} aria-current={current("passes")}>矿工证</a>
    <a href={prefix+"economics"} aria-current={current("economics")}>经济</a>
    <a href={prefix+"saved"} aria-current={current("saved")}><Star/>收藏</a>
  </nav>
}

export const economicLink = (id: string) => prefix + "economics/" + id
export const candidateLink = (ref: Candidates | MinerPass) => prefix + "passes/" + snapshotPath(ref)
const passLink = (id: string, ref: Candidates | MinerPass) => prefix + "pass/" + id + "/" + snapshotPath(ref)
const currentPass = (id: string) => prefix + "pass/" + id

export function Lookup({view, candidates, historical}: {view?: Overview, candidates?: Candidates, historical?: boolean}) {
  const [error, setError] = useState("")
  const [input, setInput] = useState("")
  const id = input.trim().toLowerCase(), address = mainnetAddress(input)
  return <section className={"hero lookup" + (view ? " finance" : "")}>
    <div className="hero-content">
      <span className="eyebrow">{view ? activeNetwork.name + " · 单块核验" : "Bitcoin 主网 · " + (historical ? "历史快照" : "当前快照")}</span>
      <h1>{view ? "区块经济" : "矿工证中心"}</h1>
      <form role="search" onSubmit={e => {
        e.preventDefault()
        if (view) {
          if (!hash.test(id) && !height(id)) return setError("请输入 USDB 区块高度或完整区块哈希。")
          submitSearch(economicLink(id))
        } else if (address) {
          submitSearch(prefix + "bitcoin/address/" + address.address + (historical && candidates ? "/" + snapshotPath(candidates) : ""))
        } else if (passId(id)) {
          submitSearch(historical && candidates ? passLink(id, candidates) : currentPass(id))
        } else if (height(id) && bitcoinRef(id) && Number(id) >= identity.btc_index_origin_height) {
          submitSearch(prefix + "passes/" + id)
        } else setError("请输入铭文 ID、Bitcoin 主网地址或不低于 " + format(String(identity.btc_index_origin_height)) + " 的 BTC 高度。")
      }}>
        <Search/><input aria-label={view ? "查询区块经济" : "查询矿工证"} required maxLength={90}
          value={input} autoComplete="off" onChange={e => {setInput(e.target.value);setError("")}}
          placeholder={view ? "USDB 高度或区块哈希" : "铭文 ID、BTC 地址或高度"}/>
        <button className="primary">{view ? "核验" : "查询"}</button>
      </form>
      <p role="status" className={error ? "warn" : "hint"}>{error || (view ?
        "查看发行量和手续费去向。仅在查询时核验指定区块。" :
        historical ? "输入铭文 ID 查看此快照中的矿工证，输入 BTC 高度切换快照。" :
          "输入铭文 ID 查询任意状态的矿工证，或输入 BTC 高度查看历史候选集。")}</p>
      {view && (view.indexedHash ? <a href={economicLink(view.indexedHash)}>核验最新已索引区块 #{format(view.indexed!)} <ArrowRight/></a> :
        <p>等待 USDB 区块索引</p>)}
      {historical && <a href={prefix + "passes"}>返回当前候选集 <ArrowRight/></a>}
    </div>
    {view ? <ChartPie className="watermark" aria-hidden="true"/> : <BadgeCheck className="watermark" aria-hidden="true"/>}
  </section>
}

function proportion(value: string, total: string) {
  return total === "0" ? 0 : Number(BigInt(value) * 10000n / BigInt(total)) / 100
}

export function PassCenter({data, route, indexed, core}: {data: Candidates, route: string, indexed: boolean, core: boolean}) {
  const path = candidateLink(data), historical = route !== "passes"
  const offset = route.includes("?") ? history.state?.continuation?.offset : "0"
  const rank = typeof offset === "string" && height(offset) ? BigInt(offset) : null
  return <>
    <Lookup candidates={data} historical={historical}/>
    <div className="bridge">
      <span><Bitcoin/>BTC #{format(data.height)}</span>
      {core && <a href={btcBlockLink(data.btcHash)}>查看 Bitcoin 区块 <ArrowRight/></a>}
      {indexed && <a href={btcLink(data.btcHash)}>查看区块引用 <ArrowRight/></a>}
      {!historical && <a href={path}>固定此快照</a>}
      <small>更新于 {date(data.updated)}</small>
    </div>
    <Panel label={<><Zap/>候选矿工证</>} extra={format(data.total) + " 张 · 活跃标准证"}>
      <p className="explain">按有效能量从高到低排列，同值按铭文 ID 升序。能量条相对本页首位，排名不能预测出块概率。</p>
      {data.rows.length ? <div className="ranking">
        <div className="rank-row labels" aria-hidden="true"><span>{rank === null ? "页内" : "排名"}</span><span>铭文 ID</span>
          <span>有效能量</span><span>协作贡献</span><span>等级</span><span>难度因子</span></div>
        {data.rows.map((row,i) => <div className="rank-row" key={row.id}>
          <b>{rank === null ? "页内 " + (i+1) : format(String(rank + BigInt(i+1)))}</b>
          <a data-return={path} href={passLink(row.id, data)} title={row.id}>{short(row.id)}</a>
          <div className="energy"><small>有效能量</small>{format(row.energy)}
            <div aria-hidden="true"><i style={{width: proportion(row.energy, data.rows[0].energy) + "%"}}/></div></div>
          <div><small>协作贡献</small>{format(row.stats!.contribution)}</div>
          <div><small>等级</small>Lv. {row.stats!.level}</div>
          <div><small>难度因子</small>{format(row.stats!.bps)} bps</div>
        </div>)}
      </div> : <p className="empty">{data.total === "0" ? "此快照没有活跃标准证。" : "本页没有更多候选证。"}</p>}
      <References data={data} btcHash={data.btcHash}/>
    </Panel>
    <div className="pager">
      {route.includes("?") && <a href={path}>第一页</a>}
      {route.includes("?") && history.state?.previous && <button onClick={() => history.back()}>上一页</button>}
      {data.next && <a data-next data-return={path} data-offset={rank === null ? undefined : String(rank + BigInt(data.rows.length))}
        data-total={data.total} data-energy={data.rows.at(-1)?.energy} data-id={data.rows.at(-1)?.id}
        href={path + "?" + data.next}>下一页 <ArrowRight/></a>}
    </div>
  </>
}

export function PassPanel({pass, historical = false, pinned = false, indexed, core}: {
  pass: MinerPass, historical?: boolean, pinned?: boolean, indexed: boolean, core: boolean
}) {
  const {stats} = pass
  const owner = pass.owner && (pass.ownerVerified ? <BitcoinParty value={pass.owner} pin={snapshotPath(pass)}/> :
    <CopyValue value={pass.owner}/>)
  return <Panel label={historical ? "出块时的矿工证" : pinned ? "历史矿工证" : "当前矿工证"} extra={statuses[pass.status]}>
    <Follow kind="pass" id={pass.id}/>
    <Info rows={[["铭文 ID", <CopyValue value={pass.id}/>], ["类型", pass.kind === "standard" ? "标准" : "协作"],
      ["BTC 区块高度", format(pass.height)], ["BTC 区块哈希", <CopyValue value={pass.btcHash}/>],
      ["铸造高度", format(pass.minted)], ["有效能量", format(pass.energy)]]}/>
    {stats ? <Info rows={[["原始能量", format(stats.raw)], ["协作贡献", format(stats.contribution)],
      ["贡献能量的协作证", format(stats.count) + " 张"], ["等级", "Lv. " + stats.level], ["难度因子", format(stats.bps) + " bps"]]}/> :
      <p className="warning">数据源未提供能量构成与等级。</p>}
    <Info rows={[["BTC 持有人地址", owner || "地址映射不可用"],
      ["USDB 奖励地址", pass.reward ? <Party id={pass.reward} full/> : "未提供"]]}/>
    {!pass.owner && pass.ownerHash && <Info rows={[["持有人脚本哈希", <CopyValue value={pass.ownerHash}/>]]}/>}
    {pass.leader && <Info rows={[["协作主证", <a href={passLink(pass.leader, pass)}>{pass.leader}</a>]]}/>}
    {pass.leaderAddress && <Info rows={[["主证 BTC 地址", <CopyValue value={pass.leaderAddress}/>]]}/>}
    {!!pass.previous.length && <Info rows={[["前序铭文", <span className="neighbors">{pass.previous.map((id,i) =>
      <a key={i} title={id} href={passLink(id, pass)}>{short(id)}</a>)}</span>]]}/>}
    <div className="bridge">
      <a href={candidateLink(pass)}>同一快照的候选集 <ArrowRight/></a>
      {core && <a href={btcBlockLink(pass.btcHash)}>查看 Bitcoin 区块 <ArrowRight/></a>}
      {(pinned || historical) && <a href={currentPass(pass.id)}>查看当前矿工证 <ArrowRight/></a>}
      {indexed && <>
        <a href={btcLink(pass.btcHash)}>查看 BTC 区块引用 <ArrowRight/></a>
        <a href={prefix + "history/" + pass.id + "/" + snapshotPath(pass)}>矿工证历史事件 <ArrowRight/></a>
      </>}
    </div>
    {!historical && <References data={pass}/>}
  </Panel>
}

type Report = NonNullable<Page["anchor"]>

function Allocation({report}: {report: Report}) {
  const detail = report.breakdown
  return <>
    <div className="columns allocations">
      <Panel label="本块发行" extra="计入矿工奖励">
        <strong>{money(report.emission)}</strong>
        {detail && <Info rows={[["发行前累计", money(detail.before)], ["发行后累计", money(detail.after)],
          ["矿工", <Party id={detail.recipient}/>]]}/>}
      </Panel>
      <Panel label="实际手续费" extra={detail ? "分账策略 v" + detail.version : undefined}>
        <strong>{money(report.fees)}</strong>
        {report.fees !== "0" && <div className="allocation" aria-hidden="true">
          <i style={{width: proportion(report.miner, report.fees) + "%"}}/></div>}
        <Info rows={[["矿工手续费", money(report.miner)], ["Dividend 手续费", money(report.dao)]]}/>
        {detail && <Info rows={[["Dividend", BigInt(detail.dividend) ? <Party id={detail.dividend}/> : "未启用"]]}/>}
      </Panel>
    </div>
    <p className="explain">手续费来自交易支付，单独分配，不计入协议增发。{detail && "金额按链上整数核对，1 USDB 等于 10¹⁸ atoms。"}</p>
    {!detail && <p className="warning">当前数据源仅提供汇总，无法核验发行计数器和逐笔费用。</p>}
    {detail && <Panel label="逐笔分账" extra={format(String(detail.rows.length)) + " 笔 · " + format(detail.gas) + " Gas"}>
      {detail.rows.length ? <div>
        <div className="fee-row labels" aria-hidden="true"><span>交易与执行状态</span><span>Gas × 有效单价</span>
          <span>实际手续费</span><span>矿工</span><span>Dividend</span></div>
        {detail.rows.map(tx => <div className="fee-row" key={tx.id}>
          <div><a href={prefix + "transaction/" + tx.id} title={tx.id}>{short(tx.id)}</a>
            <small className={tx.success ? "" : "warn"}>{tx.success ? "成功" : "失败"} · {tx.split ? "矿工与 Dividend" : "仅矿工"}</small></div>
          <div><small>Gas × 有效单价</small>{format(tx.used)} × {format(tx.price)} atoms</div>
          <div><small>实际手续费</small>{money(tx.fee)}</div>
          <div><small>矿工</small>{money(tx.share)}</div>
          <div><small>Dividend</small>{money(tx.fund)}</div>
        </div>)}
      </div> : <p className="empty">本块没有交易，无手续费分配。</p>}
    </Panel>}
  </>
}

export function Economics({page, view, message}: {page: Page, view: Overview, message: (code: string) => string}) {
  const block = page.details?.[0], report = page.anchor
  return <>
    <Lookup view={view}/>
    <div className="bridge"><span><ChartNoAxesCombined/>跨块发行、手续费和网络活动</span>
      <a href={prefix+"trends"}>统计与趋势 <ArrowRight/></a></div>
    {block?.kind === "block" ? <>
      <div className="bridge">
        <a href={blockLink(block.id)}>USDB #{format(block.height)} <ArrowRight/></a>
        {report && <a href={anchorLink(block.id)}><Bitcoin/>BTC 锚点 #{format(report.height)}</a>}
        {report?.profile && <a href={passLink(report.id, report.profile)}>历史矿工证 <ArrowRight/></a>}
        {report?.breakdown && <span className="pill">分账已核对</span>}
      </div>
      <div className="hash-line"><CopyValue value={block.id}/></div>
      {page.issue && <p className="warning">{message(page.issue)}</p>}
      {report === null && <p className="empty">创世块不适用协议增发和交易分账。</p>}
      {report?.issue && <p className="warning">历史矿工证不可用。{message(report.issue)}</p>}
      {report && <Allocation report={report}/>}
    </> : <div className="columns">
      <Panel label="协议发行"><p className="explain">对照发行前后的累计值，查看本块为矿工新增了多少 USDB。</p></Panel>
      <Panel label="交易手续费"><p className="explain">按实际 Gas 与有效单价核对费用，查看矿工和 Dividend 的分配。执行失败的交易也可能产生费用。</p></Panel>
    </div>}
  </>
}
