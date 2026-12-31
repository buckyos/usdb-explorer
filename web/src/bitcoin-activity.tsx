import {useEffect, useRef, useState} from "react"
import {ArrowLeftRight, ArrowRight, RefreshCw} from "lucide-react"
import {ReadError} from "./read"
import type {ActivityKind, ActivityPage, AddressPage} from "./bitcoin-address-read"
import {btcBlockLink, btcTxLink, CopyValue, format, Panel, short} from "./shared"

const names = {transactions:"已确认交易", utxos:"未花费输出", mempool:"待确认交易"}
const kinds = Object.keys(names) as ActivityKind[]
const sat = (v:string) => format(v)+" sat"
const batch = 25

function Entry({row,core}:{row:ActivityPage["rows"][number],core:boolean}) {
  const {id,block} = row
  const number = block && "#"+format(String(block.height))
  const net = row.spent !== undefined ? BigInt(row.received)-BigInt(row.spent) : null
  return <div className="btc-activity-row">
    <div>
      {core && block ? <a href={btcTxLink(id,block.hash)} title={id}>{short(id)} <ArrowRight/></a> :
        <CopyValue value={id}/>}
      <small>{!block ? <span className="btc-pending">待确认</span> :
        core ? <a href={btcBlockLink(block.hash)}>区块 {number}</a> : "区块 "+number}
        {row.vout !== undefined && " · 输出 #"+row.vout}</small>
    </div>
    {net !== null && row.spent !== undefined ? <>
      <div><span>收到 {sat(row.received)}</span><small>花费 {sat(row.spent)}</small></div>
      <div><b className={net>0n ? "btc-incoming" : ""}>{net<0n ? "−" : net>0n ? "+" : ""}{sat(String(net<0n ? -net : net))}</b>
        <small>整笔手续费 {sat(row.fee)}</small></div>
    </> : <b>{sat(row.value!)}</b>}
  </div>
}

type State = {
  kind:ActivityKind, cursors:string[], offset:number, result?:ActivityPage, error?:string, time?:string
}

// A manual observation stays labelled with its own tip and time while the
// surrounding page refreshes. A source, address or capability change remounts it.
export function BitcoinActivity({page,core,message}:{page:AddressPage,core:boolean,message:(code:string)=>string}) {
  const [state,set] = useState<State>()
  const controller = useRef<AbortController | undefined>(undefined)
  const top = useRef<HTMLDivElement>(null)
  useEffect(() => () => controller.current?.abort(), [])
  async function load(kind:ActivityKind, cursors:string[] = []) {
    controller.current?.abort()
    const request = controller.current = new AbortController()
    const base = {kind,cursors,offset:0}
    set(base)
    try {
      const result = await page.activity(kind,cursors.at(-1) ?? "",request.signal)
      if (!request.signal.aborted) set({...base,result,time:new Date().toLocaleTimeString("zh-CN")})
    } catch (error) {
      if (!request.signal.aborted) set({...base,error:error instanceof ReadError ? error.message : "INVALID_RESPONSE"})
    }
  }
  const result = state?.result
  const missing = kinds.filter(k => !page.enabled.includes(k)).map(k => names[k])
  const go = (delta:number) => {
    if (!state || !result) return
    if (state.kind === "transactions") {
      void load(state.kind,delta<0 ? state.cursors.slice(0,-1) : [...state.cursors,result.next!])
    } else set({...state,offset:state.offset+delta*batch})
    top.current?.scrollIntoView({block:"start"})
  }
  return <div ref={top} className="btc-activity">
    <Panel label={<><ArrowLeftRight/>地址活动</>} extra={state &&
      <button onClick={()=>load(state.kind)}><RefreshCw/>重新查询</button>}>
      <div className="switch" role="group" aria-label="地址活动类型">
        {page.enabled.map(kind => <button key={kind} aria-pressed={kind===state?.kind}
          onClick={()=>load(kind)}>{names[kind]}</button>)}
      </div>
      {!!missing.length && <small>此来源未提供{missing.join("、")}。</small>}
      {!state ? <p>选择一项查询，当前来源会将此地址发送到配置的地址索引。</p> :
        state.error ? <p role="alert" className="warning">{state.error === "STATE_CHANGED" ?
          "索引链头或交易状态已变化，请从第一页重新查询。" : message(state.error)}</p> :
        !result ? <p role="status">正在查询地址索引…</p> : <>
          <div className="btc-observation">
            <small>索引链头 {core ? <a href={btcBlockLink(result.hash)}>#{format(String(result.n))}</a> :
              "#"+format(String(result.n))} · {state.time} 查询</small>
            <small>{result.kind === "utxos" ? "UTXO · "+result.rows.length+" 项，包含待确认输出。请勿据此判断可花费余额。" :
              result.kind === "mempool" ? (result.limited ? "已达到 50 笔上限，可能还有更多。" : "待确认交易可能被替换或移除。") :
              "按确认高度倒序 · 净变化为收到减去花费"}</small>
          </div>
          {result.rows.slice(state.offset,state.offset+batch).map(row=><Entry key={row.key} row={row} core={core}/>)}
          {!result.rows.length && <p className="empty">{state.cursors.length ? "没有更早的交易。" : "当前索引中没有"+names[state.kind]+"。"}</p>}
          {(state.cursors.length>0 || result.next || result.rows.length>batch) &&
            <div className="pager">
              <button disabled={!state.cursors.length && !state.offset} onClick={()=>go(-1)}>上一页</button>
              <span>第 {state.cursors.length+1+state.offset/batch} 页</span>
              <button disabled={!result.next && result.rows.length<=state.offset+batch} onClick={()=>go(1)}>下一页</button>
            </div>}
        </>}
    </Panel>
  </div>
}
