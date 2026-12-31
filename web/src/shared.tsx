import {useState, type ReactNode} from "react"
import {ArrowRight, Copy} from "lucide-react"
import {identity, type MinerPass} from "./read"

export const statuses: Record<string, string> = {active:"活跃", dormant:"休眠", consumed:"已消费", burned:"已销毁", invalid:"无效"}
export const format = (n: string) => BigInt(n).toLocaleString("en-US")
export const short = (id: string) => id.slice(0, 8) + "…" + id.slice(-6)
export const date = (iso: string) => new Date(iso).toISOString().replace("T", " ").slice(0, 19) + " UTC"
export const money = (atoms: string | null) => {
  if (atoms === null) return "未知"
  const padded = atoms.padStart(19, "0")
  const fraction = padded.slice(-18).replace(/0+$/, "")
  return format(padded.slice(0, -18)) + (fraction ? "." + fraction : "") + " USDB"
}
export const prefix = "#/" + identity.bundle_id + "/"
export const blockLink = (id: string) => prefix + "block/" + id
export const anchorLink = (id: string) => prefix + "anchor/" + id
export const btcLink = (id: string) => prefix + "btc/" + id

export const btcBlockLink = (id: string) => prefix + "bitcoin/block/" + id
export const btcTxLink = (id: string, block?: string) => prefix + "bitcoin/tx/" + id + (block ? "/" + block : "")

export function CopyValue({value}: {value: string}) {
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

export function Party({id, full = false}: {id: string | null, full?: boolean}) {
  return id ? <a href={prefix + "address/" + id}>{full ? id : short(id)}</a> : <>未知</>
}

export function Panel({label, extra, children}: {label: ReactNode, extra?: ReactNode, children: ReactNode}) {
  return <section className="panel"><div className="section"><h2>{label}</h2>
    {typeof extra === "string" ? <span>{extra}</span> : extra}</div>{children}</section>
}

export function Info({rows}: {rows: [string, ReactNode][]}) {
  return <dl>{rows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
}

export function References({data, btcHash}: {data: Pick<MinerPass, "snapshot" | "state" | "registry">, btcHash?: string}) {
  return <details><summary>快照与状态标识</summary>
    {btcHash && <Info rows={[["BTC 区块哈希", <CopyValue value={btcHash}/>]]}/>}
    <Info rows={[
    ["Snapshot ID", <CopyValue value={data.snapshot}/>],
    ["System State ID", <CopyValue value={data.state}/>],
    ["注册表 ID", <CopyValue value={data.registry}/>],
  ]}/></details>
}

export function HistoryPager({route, path, next}: {route: string, path: string, next?: string}) {
  return <div className="pager">
    {route.includes("?") && <a href={path}>第一页</a>}
    {route.includes("?") && history.state?.previous && <button onClick={() => history.back()}>上一页</button>}
    {next && <a data-next data-return={path} href={path+"?cursor="+next}>下一页 <ArrowRight/></a>}
  </div>
}
