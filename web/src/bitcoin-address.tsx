import {useEffect, useState} from "react"
import {ArrowRight, BadgeCheck, ChartNoAxesCombined, Wallet} from "lucide-react"
import {ReadError, snapshotPath, type Overview} from "./read"
import {mainnetAddress, type AddressPage, type AddressBuckets} from "./bitcoin-address-read"
import {statuses, btcBlockLink, CopyValue, format, HistoryPager, Info, Panel, prefix, References, short} from "./shared"
import {BitcoinActivity} from "./bitcoin-activity"
import "./bitcoin-address.css"

const addressPath = (address: string) => prefix + "bitcoin/address/" + address
const num = (n: number | bigint) => format(String(n))
const sat = (n: bigint) => num(n) + " sat"
type Message = (code: string) => string

export function BitcoinParty({value, pin}: {value:string, pin?:string}) {
  const address = mainnetAddress(value)?.address
  return <span className="btc-party"><CopyValue value={value}/>
    {address && <a href={addressPath(address) + (pin ? "/" + pin : "")}>查看地址 <ArrowRight/></a>}
  </span>
}

function Chart({rows}: {rows: AddressBuckets}) {
  const [selected, select] = useState(rows.length-1)
  const row = rows[selected]
  const high = rows.reduce((v, x) => x.value > v ? x.value : v, 0n)
  const low = rows.reduce((v, x) => x.value < v ? x.value : v, high)
  const incoming = rows.reduce((v, x) => v+x.incoming, 0n), outgoing = rows.reduce((v, x) => v+x.outgoing, 0n)
  const points = rows.map(({value}, i) => [1000*(i+.5)/rows.length,
    high === low ? 60 : 108 - Number((value-low)*9600n/(high-low))/100])
  const describe = (r: typeof row) => `#${num(r.left)} – #${num(r.end-1)} · 余额 ${sat(r.value)} · 增加 ${sat(r.incoming)} · 减少 ${sat(r.outgoing)}`
  return <>
    <div className="btc-totals">
      <div><small>累计增加</small><b>{sat(incoming)}</b></div>
      <div><small>累计减少</small><b>{sat(outgoing)}</b></div>
      <div><small>净变化</small><b>{sat(incoming-outgoing)}</b></div>
    </div>
    <div className="balance-range"><small>区间期末余额</small><small>{low === high ? "保持 " + sat(high) : num(low) + " – " + sat(high)}</small></div>
    <div className="balance-plot" role="group" aria-label="各区间期末余额">
      <svg viewBox="0 0 1000 120" preserveAspectRatio="none" aria-hidden="true">
        <polyline points={points.map(p=>p.join(",")).join(" ")} vectorEffect="non-scaling-stroke"/>
        <line x1={points[selected][0]} x2={points[selected][0]} y1={points[selected][1]} y2="120" vectorEffect="non-scaling-stroke"/>
      </svg>
      {rows.map((r,i) => <button key={r.left} aria-pressed={selected === i} aria-label={describe(r)}
        onFocus={() => select(i)} onPointerEnter={e => {if (!e.currentTarget.parentElement?.matches(":focus-within")) select(i)}}
        onClick={() => select(i)}
        style={{"--level":points[i][1]/1.2+"%"} as React.CSSProperties}/>)}
    </div>
    <div className="balance-axis"><small>#{num(rows[0].left)}</small><small>#{num(rows.at(-1)!.end-1)}</small></div>
    <p className="balance-detail">{describe(row)}</p>
    <small>按区块净变化汇总。同一区块内的收支会抵消。</small>
  </>
}

function BalanceHistory({page, message}: {page: AddressPage, message:Message}) {
  const [span, choose] = useState(144)
  const [result, set] = useState<{read:AddressPage["history"], span:number, rows?: AddressBuckets, error?: string}>()
  const state = result?.read === page.history && result?.span === span ? result : undefined
  useEffect(() => {
    const read = page.history
    if (!read) return
    const controller = new AbortController()
    read(span, controller.signal).then(rows => {
      if (!controller.signal.aborted) set({read,span,rows})
    }, e => {
      if (!controller.signal.aborted) set({read,span,error:e instanceof ReadError ? e.message : "INVALID_RESPONSE"})
    })
    return () => controller.abort()
  }, [page,span])
  const point = page.point.value
  return <Panel label={<><ChartNoAxesCombined/>余额与资金流</>} extra={page.history &&
    <div className="switch">{[144,1008].map(n => <button key={n} aria-pressed={n === span}
      onClick={() => choose(n)}>{n} 块</button>)}</div>}>
    {!page.history || !point ? <p>{!point ? "需要可用的稳定余额快照。" : point.historyFloor > point.n ?
      "此来源尚未保留可查询的余额历史。" : "当前来源未提供余额历史。"}</p> :
      state?.rows ? <>
        {state.rows[0].left > (point.n+1-span) && <p className="btc-note">历史已裁剪，仅展示从 #{num(state.rows[0].left)} 开始的 {point.n+1-state.rows[0].left} 块。</p>}
        <Chart key={span} rows={state.rows}/>
      </> : state?.error ? <p className="warning">{message(state.error)}</p> : <p role="status">正在读取余额历史…</p>}
  </Panel>
}

export function BitcoinAddress({page, view, route, message}: {page: AddressPage, view:Overview, route:string, message:Message}) {
  const {address, point, passes} = page
  const balance = point.value, owner = passes.value
  const block = (height: number, hash:string) => view.bitcoinAvailable ?
    <a href={btcBlockLink(hash)}>#{num(height)} <ArrowRight/></a> : <>#{num(height)}</>
  const digits = balance?.value.padStart(9,"0")
  return <div className="btc-address">
    <section className="btc-stats-head">
      <div><span className="eyebrow"><Wallet/>Bitcoin 主网 · 地址</span>
        <h1><CopyValue value={address}/></h1></div>
      <div><small>稳定余额</small>
        {balance && digits ? <><strong>{format(digits.slice(0,-8))}.{digits.slice(-8)} BTC</strong>
          <small>{format(balance.value)} sat · BH {block(balance.n,balance.btcHash)}</small></> :
          <p>{point.error ? message(point.error) : "当前来源未提供稳定余额。"}</p>}
      </div>
    </section>
    {balance && <div className="btc-options" aria-label="余额覆盖范围">
      <span>余额可查范围<b>#{num(balance.floor)} – #{num(balance.n)}</b></span>
      <span>历史可查范围<b>{balance.historyFloor > balance.n ? "等待历史数据" :
        !view.addresses.history ? "未提供" : "#"+num(balance.historyFloor)+" – #"+num(balance.n)}</b></span>
      <span>持证快照<b>{owner ? "#"+format(owner.height) : "未核对"}</b></span>
    </div>}
    {!!page.enabled.length && <BitcoinActivity key={[page.source,address,...page.enabled].join(":")} page={page}
      core={view.bitcoinAvailable} message={message}/>}
    <div className="btc-address-panels">
      <BalanceHistory key={address} page={page} message={message}/>
      <Panel label={<><BadgeCheck/>关联矿工证</>} extra={owner && `持有 ${num(owner.total)} 张`}>
        {owner ? <>
          <p className="btc-owner-height">持有快照 {block(Number(owner.height),owner.btcHash)}
            {page.pinned && <a href={addressPath(address)}>查看最新</a>}</p>
          {!owner.total && <p className="empty">{owner.ever ? "曾有效持有，此高度已无矿工证。" : "此高度未持有矿工证，也没有此前有效持有的记录。"}</p>}
          {!!owner.total && !owner.ever && <p>截至此高度暂无有效持有记录。</p>}
          {owner.rows.map(row => <div className="row" key={row.id}>
            <div><a data-return={addressPath(address)+"/"+snapshotPath(owner)} href={prefix+"pass/"+row.id+"/"+snapshotPath(owner)} title={row.id}>{short(row.id)} <ArrowRight/></a>
              <small>最近事件 #{num(row.event)}</small></div>
            <div>{row.kind === "standard" ? "标准" : "协作"} · {statuses[row.status]}</div>
          </div>)}
          <HistoryPager route={route} path={addressPath(address)+"/"+snapshotPath(owner)} next={owner.next}/>
          <References data={owner} btcHash={owner.btcHash}/>
        </> : <p>{passes.error ? message(passes.error) : "当前来源未提供按地址查询矿工证的能力。"}
          {page.pinned && passes.error && <a href={addressPath(address)}>重新查询最新持有状态</a>}</p>}
      </Panel>
    </div>
    <Panel label="地址数据范围">
      <p>{page.enabled.length ? "地址活动来自独立索引，可能与稳定余额或矿工证快照处于不同高度。" :
        "完整交易列表、未花费输出（UTXO）和待确认活动需要额外的地址索引。"}稳定余额不含待确认交易。</p>
      <details><summary>脚本与余额快照</summary>
        <Info rows={[["脚本哈希", <CopyValue value={page.script}/>]]}/>
        {balance && <Info rows={[["稳定区块哈希", <CopyValue value={balance.btcHash}/>],["BH 提交", <CopyValue value={balance.commit}/>],
          ["余额查询起点", "#"+num(balance.floor)],["历史查询起点", "#"+num(balance.historyFloor)]]}/>}
      </details>
    </Panel>
  </div>
}
