import {submitSearch} from "./navigation"
import {activeNetwork} from "./networks"
import {useState} from "react"
import {ArrowRight, FileCode2, GitBranch, ListOrdered, Search, UserRound} from "lucide-react"
import {address, hash, type InternalCall, type Overview, type Page, type RankedAccount} from "./read"
import {blockLink, CopyValue, date, format, money, Panel, Party, prefix, short} from "./shared"

export const callsLink = (kind: "address" | "transaction", id: string) =>
  prefix + kind + "/" + id + "/internal-transactions"

function ListSearch({accounts}: {accounts: boolean}) {
  const [input, setInput] = useState("")
  const [error, setError] = useState("")
  return <div className="list-search">
    <form role="search" onSubmit={event => {
      event.preventDefault()
      const value = input.trim().toLowerCase()
      if (address.test(value)) submitSearch(accounts ? prefix + "address/" + value : callsLink("address", value))
      else if (!accounts && hash.test(value)) submitSearch(callsLink("transaction", value))
      else setError(accounts ? "请输入完整的 USDB 地址。" : "请输入完整的 USDB 地址或交易哈希。")
    }}>
      <Search/><input aria-label={accounts ? "查看地址详情" : "查询内部交易"} value={input} required
        placeholder={accounts ? "输入地址查看详情" : "USDB 地址或交易哈希"} autoComplete="off" maxLength={80}
        onChange={e => {setInput(e.target.value);setError("")}}/>
      <button className="primary">查询</button>
    </form>
    {error && <p className="warn" role="alert">{error}</p>}
  </div>
}

function AccountRows({rows, offset}: {rows: RankedAccount[], offset: string | null}) {
  if (!rows.length) return <p className="empty">当前索引未返回更多账户。</p>
  return <table className="native-list accounts" aria-label="按索引余额排序">
    <thead><tr><th>{offset === null ? "页内序号" : "排名"}</th><th>地址</th><th>索引余额</th><th>交易数</th></tr></thead>
    <tbody>{rows.map((row, i) => {
      const rank = BigInt(offset ?? 0) + BigInt(i + 1)
      return <tr key={row.id}>
        <td><b className={offset !== null && rank <= 3n ? "leading" : ""}>{offset === null && "页内 "}{format(String(rank))}</b></td>
        <td><div className="account-name">
          {row.contract ? <FileCode2 aria-label="合约"/> : row.contract === false && <UserRound aria-label="普通地址"/>}
          <a href={prefix + "address/" + row.id} title={row.id}><span className="wide-id">{row.id}</span>
            <span className="compact-id">{short(row.id)}</span></a>
        </div></td>
        <td><small>索引余额</small>{money(row.balance)}</td>
        <td><small>交易数</small>{row.count === null ? "未知" : format(row.count)}</td>
      </tr>
    })}</tbody>
  </table>
}

function CallRows({rows}: {rows: InternalCall[]}) {
  if (!rows.length) return <p className="empty">当前索引未返回内部交易。追踪数据可能仍在生成。</p>
  return <table className="native-list calls" aria-label="内部调用记录">
    <thead><tr><th>父交易 / 调用序号</th><th>类型与结果</th><th>调用方 → 目标</th><th>调用值</th></tr></thead>
    <tbody>{rows.map(row => <tr key={row.tx + "/" + row.index}>
      <td>
        <a href={prefix + "transaction/" + row.tx} title={row.tx}>{short(row.tx)}</a>
        <span className="call-index">#{format(row.index)}</span>
        <small><a href={blockLink(row.block)}>区块 #{format(row.block)}</a></small>
      </td>
      <td><b>{row.type.toUpperCase()}</b>
        <small className={row.success == null ? "" : row.success ? "ok" : "warn"}>
          {row.success == null ? "结果未知" : row.success ? "调用成功" : "调用失败"}</small></td>
      <td>
        <div className="call-path"><Party id={row.from}/><ArrowRight aria-label="调用"/>
          {row.to ? <Party id={row.to}/> : row.created ? <span>创建 <Party id={row.created}/></span> :
            row.type === "create" || row.type === "create2" ? "创建合约" : "未提供目标"}</div>
        {row.to && row.created && <small>创建 <Party id={row.created}/></small>}
        <small>{date(row.time)}</small>
      </td>
      <td><small className="field-label">调用值</small>{money(row.amount)}
        <details><summary>调用位置与 Gas</summary>
          <small>块内交易序号　{row.position ?? "未知"}</small>
          <small>块内调用序号　{row.blockIndex ?? "未知"}</small>
          <small>Gas 上限　{row.limit === null ? "未知" : format(row.limit)}</small>
          <CopyValue value={row.tx}/>
        </details>
      </td>
    </tr>)}</tbody>
  </table>
}

export function ChainLists({page, view, route}: {page: Page, view: Overview, route: string}) {
  const {accounts, calls, callSubject: subject} = page
  const base = prefix + route.split("?")[0]
  const pending = subject?.kind === "tx" && subject.block === null
  const title = accounts ? "账户排行" : subject?.kind === "address" ? "地址内部交易" :
    subject?.kind === "tx" ? "交易内部调用" : "内部交易"
  return <>
    <section className="list-head">
      <div><span className="eyebrow">{activeNetwork.name} · 索引至 #{format(view.indexed!)}</span>
        <h1>{accounts ? <ListOrdered/> : <GitBranch/>}{title}</h1></div>
      <ListSearch key={route} accounts={!!accounts}/>
    </section>
    {subject && <div className="bridge list-subject">
      <CopyValue value={subject.id}/>
      <a href={prefix + (subject.kind === "tx" ? "transaction/" : "address/") + subject.id}>查看{subject.kind === "tx" ? "交易" : "地址"}详情 <ArrowRight/></a>
      <a href={prefix+"internal-transactions"}>全部内部交易</a>
    </div>}
    {subject?.kind === "tx" && subject.status === "执行失败" &&
      <p className="warning">父交易执行失败，内部调用产生的状态变更已回滚。调用成功不代表转账到账。</p>}
    <Panel label={accounts ? "余额排名" : "调用记录"} extra={"本页 " + (accounts?.rows.length ?? calls?.length) + " 条"}>
      <p className="explain">{accounts ?
        "按已索引的 USDB 余额降序排列，同额按地址升序。余额会更新，翻页期间排名可能变化。" :
        "一笔交易可包含多次调用。调用值用于描述执行过程，失败或回滚时可能没有实际转账，不能与父交易金额相加。"}</p>
      {accounts?.offset === null && <p className="explain">直接打开的续页只显示页内序号。从第一页连续浏览可查看排名。</p>}
      {accounts && <AccountRows {...accounts}/>}
      {pending ? <p className="empty">交易尚未打包，暂无内部调用。</p> : calls && <CallRows rows={calls}/>}
    </Panel>
    <div className="pager">
      {route.includes("?") && <a href={base}>第一页</a>}
      {route.includes("?") && history.state?.previous && <button onClick={() => history.back()}>上一页</button>}
      {page.next && <a data-next data-rank-offset={accounts?.offset != null ?
        String(BigInt(accounts.offset) + BigInt(accounts.rows.length)) : undefined}
        href={base + "?" + page.next}>下一页 <ArrowRight/></a>}
    </div>
  </>
}
