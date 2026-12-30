import {activeNetwork} from "./networks"
import {useState} from "react"
import {Activity, ArrowRight, ChartNoAxesCombined, ChevronLeft, ChevronRight, Coins, Fuel, ReceiptText} from "lucide-react"
import {type Overview, type TrendData} from "./read"
import {date, format, money, Panel, prefix, short, blockLink} from "./shared"
import {economicLink} from "./explore"

type Point = TrendData["rows"][number]
const metrics = {
  emission: {name: "协议增发", unit: "USDB", icon: Coins},
  fees: {name: "交易手续费", unit: "USDB", icon: ReceiptText},
  count: {name: "交易笔数", unit: "笔", icon: Activity},
  gas: {name: "Gas 消耗", unit: "Gas", icon: Fuel},
}
type Metric = keyof typeof metrics
const number = (value: bigint) => format(String(value))
const at = (row: Point) => date(new Date(Number(row.stamp) * 1000).toISOString())
function display(value: bigint, metric: Metric) {
  if (metric === "count" || metric === "gas") return number(value)
  return money(String(value)).replace(/ USDB$/, "")
}

function summary(value: bigint, key: Metric) {
  if (key !== "fees" && key !== "emission") return display(value, key)
  const step = 10n ** 12n
  if (value % step === 0n) return display(value, key)
  if (value < step) return "< 0.000001"
  return "≈ " + display((value + step/2n) / step * step, key)
}

function Plot({rows, metric, selected, choose}: {
  rows: Point[], metric: Metric, selected: number, choose: (row: Point) => void
}) {
  const {name, unit} = metrics[metric]
  const first = rows[0], last = rows.at(-1)!, current = rows[selected]
  const peak = rows.reduce((best, row) => best[metric] > row[metric] ? best : row)
  const step = 960 / rows.length
  const interval = rows.length > 1 ? Number(last.stamp - first.stamp) / (rows.length-1) : null
  return <Panel label={<>每块{name}</>} extra={interval === null ? "仅有一个区块" :
    "平均出块间隔 " + interval.toFixed(2) + " 秒"}>
    <div className="plot">
      <div className="plot-axis"><span>峰值 {display(peak[metric], metric)} {unit}</span>
        {peak[metric] > 0n && <button onClick={() => choose(peak)}>定位峰值 #{number(peak.n)}</button>}</div>
      {peak[metric] === 0n && <p className="plot-zero">所选区块的{name}均为 0。</p>}
      <svg viewBox="0 0 960 190" preserveAspectRatio="none" aria-hidden="true"
        onPointerDown={e => {
          const box = e.currentTarget.getBoundingClientRect()
          choose(rows[Math.min(rows.length-1, Math.max(0, Math.floor((e.clientX-box.left)/box.width*rows.length)))])
        }}>
        {[0, 47, 94, 141, 189].map(y => <line key={y} x1={0} x2={960} y1={y} y2={y}/>)}
        {rows.map((row, i) => {
          // Only convert a bounded pixel ratio. Amounts and totals remain exact integers.
          const h = peak[metric] === 0n ? 0 : Number(row[metric] * 18500n / peak[metric]) / 100
          const width = Math.min(42, step * .76)
          return <g key={row.id}>
            {i === selected && <rect className="cursor" x={(i+.5)*step-width*.72} y={0} width={width*1.44} height={189}/>}
            <rect className={i === selected ? "highlight" : "bar-value"} rx={Math.min(4, width/4)}
              x={(i+.5)*step-width/2} width={width} y={189-h} height={h}/>
          </g>
        })}
      </svg>
      <input type="range" min={0} max={rows.length-1} value={selected} aria-label="选择统计区块"
        aria-valuetext={`区块 ${current.n}，${name} ${display(current[metric],metric)} ${unit}`}
        onChange={event => choose(rows[Number(event.target.value)])} disabled={rows.length === 1}/>
      <div className="plot-axis"><span>#{number(first.n)}</span><span>#{number(last.n)}</span></div>
    </div>
    <div className="trend-detail">
      <div className="trend-position">
        <button aria-label="前一个统计区块" disabled={!selected} onClick={() => choose(rows[selected-1])}><ChevronLeft/></button>
        <a href={blockLink(current.id)} title={current.id}>#{number(current.n)}</a>
        <button aria-label="后一个统计区块" disabled={selected === rows.length-1} onClick={() => choose(rows[selected+1])}><ChevronRight/></button>
      </div>
      <div aria-live="polite"><b>{display(current[metric], metric)} {unit}</b><small>{at(current)}</small></div>
      <a href={economicLink(current.id)}>核对本块经济 <ArrowRight/></a>
    </div>
    <p className="explain">点击图表或移动滑块查看单块，横轴按区块高度排列。柱高相对本窗口峰值，精确数值见所选区块。</p>
  </Panel>
}

export function Trends({data, view, message}: {data: TrendData, view: Overview, message: (code: string) => string}) {
  const [size, setSize] = useState(24)
  const [metric, setMetric] = useState<Metric>("emission")
  const [focus, choose] = useState("")
  const rows = data.rows.slice(0, size).reverse()
  const first = rows[0], last = rows.at(-1)!
  const position = rows.findIndex(row => row.id === focus)
  const selected = position < 0 ? rows.length-1 : position
  const total = (key: Metric | "failed" | "miner" | "dao") => rows.reduce((sum, row) => sum + row[key], 0n)
  const lag = BigInt(view.head) - last.n
  const incomplete = rows.length < size
  return <div className="trends">
    <div className="list-head">
      <div><span className="eyebrow">{activeNetwork.name} · 最近 {rows.length} 个已核对区块</span>
        <h1><ChartNoAxesCombined/>统计与趋势</h1></div>
      <div className="windows" role="group" aria-label="统计窗口">
        {[24, 60, 120].map(n => <button key={n} aria-pressed={size === n}
          onClick={() => {setSize(n); choose("")}}>{n} 块</button>)}
      </div>
    </div>
    <div className="trend-range"><span>#{number(first.n)} – #{number(last.n)} · {at(first)} 至 {at(last)}</span>
      <span className={!incomplete && !lag ? "pill" : "warn"}>覆盖 {rows.length} / {size} 块{lag > 0n && ` · 距链头 ${number(lag)} 块`}</span></div>
    {incomplete && <p className="warning" role="status">{data.issue ? message(data.issue) :
      data.status === "collecting" ? "网关正在回填历史样本。" : "已覆盖创世后的全部区块。"}
      仅统计已有的 {rows.length} 个连续区块。</p>}
    <div className="trend-totals" role="group" aria-label="选择趋势指标">
      {(Object.keys(metrics) as Metric[]).map(key => {
        const {name, unit, icon: Icon} = metrics[key]
        return <button key={key} aria-pressed={metric === key} onClick={() => setMetric(key)}>
          <span><Icon/>{name} · {unit}</span>
          <b title={display(total(key), key)}>{summary(total(key), key)}</b>
          <small>{key === "emission" ? "全部计入矿工奖励" : key === "fees" ? "包含执行失败的交易费" :
            key === "count" ? `其中 ${number(total("failed"))} 笔执行失败` : "区块实际使用量"}</small>
        </button>
      })}
    </div>
    {focus && position < 0 && <p className="warning" role="status">所选区块已离开当前窗口，现显示最新采样区块。</p>}
    <Plot rows={rows} metric={metric} selected={selected} choose={row => choose(row.id)}/>
    <div className="twins">
      <Panel label="累计发行" extra="含初始分配">
        <div className="trend-split"><span>窗口开始前</span><b>{money(String(first.before))}</b></div>
        <div className="trend-split"><span>本期增发</span><b>{money(String(total("emission")))}</b></div>
        <div className="trend-split"><span>窗口结束时</span><b>{money(String(last.after))}</b></div>
        <p className="explain">累计发行与流通量的口径不同。转账与手续费分配不会增加发行量。</p>
      </Panel>
      <Panel label="窗口手续费分配" extra="USDB">
        <div className="trend-split"><span>本期总额</span><b>{money(String(total("fees")))}</b></div>
        <div className="trend-split"><span>矿工</span><b>{money(String(total("miner")))}</b></div>
        <div className="trend-split"><span>Dividend</span><b>{money(String(total("dao")))}</b></div>
        <p className="explain">按已核对的实际分账汇总，包含执行失败交易支付的费用。</p>
      </Panel>
    </div>
    <div className="bridge">
      <span>采样于 {date(data.updated)} · 截止 <a href={blockLink(last.id)} title={last.id}>{short(last.id)}</a></span>
      <a href={prefix+"economics"}>查询单块经济 <ArrowRight/></a>
    </div>
  </div>
}
