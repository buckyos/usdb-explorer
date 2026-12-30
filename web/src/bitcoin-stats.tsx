import {useState} from "react"
import {ArrowRight, ChartNoAxesCombined, Clock3, Cpu, Layers3, ReceiptText} from "lucide-react"
import {type CorePage} from "./bitcoin-read"
import {btcBlockLink, CopyValue, date, format, Panel, prefix} from "./shared"
import "./bitcoin-stats.css"

type Stats = Extract<CorePage, {kind: "stats"}>
const num = (value: number | bigint) => format(String(value))

export function StatsLink() {
  return <a className="btc-stats-link" href={prefix + "bitcoin/stats"}>
    <ChartNoAxesCombined/>费率、内存池与挖矿 <ArrowRight/>
  </a>
}

export function Pending({id, stats}: {id: string, stats: boolean}) {
  return <Panel label={<><Clock3/>Bitcoin 交易待确认</>} extra="尚未入块">
    <CopyValue value={id}/>
    <p className="btc-note">当前来源报告这笔交易尚未确认。入块后可查看所在区块、确认次数和交易详情。</p>
    <div className="bridge">
      <a href={prefix + "bitcoin"}>浏览已确认区块 <ArrowRight/></a>
      {stats && <StatsLink/>}
    </div>
  </Panel>
}

// Keep fee calculations in integer sat/kvB. A displayed estimate rounds up once
// at the transaction level, never at the rate level.
function rate(value: string) {
  const n = BigInt(value)
  const digits = String(n % 1000n).padStart(3, "0").replace(/0+$/, "")
  return num(n / 1000n) + (digits ? "." + digits : "") + " sat/vB"
}

export function paidRate(fee: string, vsize: number) {
  const divisor = BigInt(vsize)
  const scaled = (BigInt(fee) * 1000n + divisor / 2n) / divisor
  return scaled === 0n && fee !== "0" ? "< 0.001 sat/vB" : rate(String(scaled))
}

function Estimates({fees}: Pick<Stats, "fees">) {
  const [value, setValue] = useState("140")
  const size = /^[1-9][0-9]{0,6}$/.test(value) && Number(value) <= 1000000 ? BigInt(value) : null
  return <Panel label={<><ReceiptText/>确认费率估算</>} extra="经济模式">
    <label className="btc-estimate-size">交易虚拟大小
      <input inputMode="numeric" autoComplete="off" maxLength={7} value={value} aria-invalid={!size}
        onChange={event => setValue(event.target.value)}/> vB
    </label>
    {!size && <small role="alert" className="warn">请输入 1 至 1,000,000 之间的整数。</small>}
    <table className="btc-estimates">
      <thead><tr><th>确认目标</th><th>估算费率</th><th>预计手续费</th></tr></thead>
      <tbody>{fees.map(item => <tr key={item.target}>
        <th scope="row">{item.target} 个区块
          {item.blocks && item.blocks !== item.target && <small>按 {item.blocks} 块估算</small>}
        </th>
        <td>{item.rate === undefined ? "未知" : rate(item.rate)}</td>
        <td>{!size || item.rate === undefined ? "—" : num((BigInt(item.rate) * size + 999n) / 1000n) + " sat"}</td>
      </tr>)}</tbody>
    </table>
    <small>根据当前节点的历史样本估算，手续费向上取整到 sat。实际确认时间会随网络变化。</small>
  </Panel>
}

// Each tile represents 1 MvB of capacity. The final tile may be partially
// filled. Large backlogs use a count instead of rendering an unbounded list.
function Backlog({size}: {size: number}) {
  const capacity = 1000000
  const blocks = Math.ceil(size / capacity)
  const shown = Math.min(6, Math.max(1, blocks))
  return <div className="btc-backlog">
    <div><small>待打包容量估算</small><strong>约 {num(blocks)} 块</strong></div>
    <svg aria-hidden="true" viewBox="0 0 263 49">
      {Array.from({length: 6}, (_, i) => {
        const fill = i >= shown ? 0 : Math.min(1, (size - i * capacity) / capacity)
        return <g key={i} transform={`translate(${i * 45} 2)`}>
          <path d="M0 9 L10 0 H37 L27 9 Z" fill={fill ? "#ffcd86" : "#e5eaf3"}/>
          <path d="M27 9 L37 0 V33 L27 42 Z" fill={fill ? "#c87316" : "#c4cede"}/>
          <rect y="9" width="27" height="33" fill="#eef2f8"/>
          <rect y={42 - fill * 33} width="27" height={fill * 33} fill="#ee991f"/>
        </g>
      })}
    </svg>
    {blocks > 6 && <b>+{num(blocks - 6)}</b>}
  </div>
}

function Mempool({status, mempool}: Pick<Stats, "status" | "mempool">) {
  return <Panel label={<><Layers3/>内存池</>} extra="当前节点 · 未确认">
    {mempool ? <>
      <Backlog size={mempool.size}/>
      <div className="btc-pool-grid">
        <div><small>待确认交易</small><b>{num(mempool.count)} 笔</b></div>
        <div><small>交易虚拟大小合计</small><b>{num(mempool.size)} vB</b></div>
        <div><small>待确认手续费合计</small><b>{format(mempool.total)} sat</b></div>
        <div><small>节点接收费率下限</small><b>{rate(mempool.minimum)}</b></div>
      </div>
      <small>按每块 1,000,000 vB 折算，未计入新增交易和矿工选择。图中最多展示六块，实际打包顺序可能不同。</small>
    </> : <p className="empty">{status === "loading" ? "节点正在加载内存池，请稍后刷新。" :
      "当前来源未提供内存池数据。"}</p>}
  </Panel>
}

function hashRate(value: string) {
  const n = BigInt(value)
  const units = ["H", "kH", "MH", "GH", "TH", "PH", "EH", "ZH", "YH"]
  const scale = Math.min(units.length - 1, Math.floor((value.length - 1) / 3))
  const divisor = 1000n ** BigInt(scale)
  const hundredths = (n * 100n + divisor / 2n) / divisor
  const fraction = String(hundredths % 100n).padStart(2, "0").replace(/0+$/, "")
  return num(hundredths / 100n) + (fraction ? "." + fraction : "") + " " + units[scale] + "/s"
}

function Mining({tip, window, hashes, difficulty}: Stats) {
  const period = 2016, remaining = period - tip.n % period
  const [whole, decimal] = difficulty?.split(".") ?? []
  return <Panel label={<><Cpu/>挖矿统计</>} extra="Bitcoin 主网">
    <div className="btc-mining">
      <div><small>全网算力估计 · 近 {window} 块</small>
        <b title={hashes && format(hashes) + " H/s"}>{hashes ? hashRate(hashes) : "未知"}</b></div>
      <div><small>当前难度</small><b>{whole ? format(whole) + (decimal ? "." + decimal : "") : "未知"}</b></div>
      <div><div className="btc-period">
        <small>下次难度调整 · #{num(tip.n + remaining)}</small><b>还差 {num(remaining)} 块</b>
      </div>
      <progress aria-label="难度调整周期进度" max={period} value={period - remaining}/>
      </div>
    </div>
  </Panel>
}

export function BitcoinStats({stats, source}: {stats: Stats, source: string}) {
  return <div className="btc-network-stats">
    <div className="btc-stats-head">
      <div><span className="eyebrow">Bitcoin 主网</span><h1>费率、内存池与挖矿</h1></div>
      <div>
        <a href={btcBlockLink(stats.tip.hash)}>已确认链头 #{num(stats.tip.n)} <ArrowRight/></a>
        <small>采样于 {date(stats.updated)}</small>
        <small>来源 · {source}</small>
      </div>
    </div>
    {stats.stale ? <p role="alert" className="warning">统计与概览的采样时间相差超过两分钟，已暂停展示。请刷新或核对来源。</p> :
      <>
        <div className="columns"><Estimates fees={stats.fees}/><Mempool {...stats}/></div>
        <Mining {...stats}/>
      </>}
  </div>
}
