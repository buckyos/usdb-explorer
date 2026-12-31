import {useEffect, useRef, useState} from "react"
import {CheckCircle2, Pencil, Plus, Trash2} from "lucide-react"
import {identity, session, validSource, type Directory, type Entry} from "./networks"
import {addressCapabilities} from "./bitcoin-address-read"
import {date, format} from "./shared"

type Probe = {
  bitcoin_address_capabilities?: unknown
  ticket: string, until: number, checked_at: number, elapsed_ms: number,
  head: string, indexed: string, miner: string, anchors: string, bitcoin: boolean, bitcoin_browse: string, trends: string
}
type Action = {kind: "edit", entry?: Entry} | {kind: "remove" | "prefer", entry: Entry}
type Props = {
  id: string, directory: Directory, select: (id: string) => void,
  update: (data: Directory) => void, reload: () => void, expired: () => void
}

const errors: Record<string, string> = {
  SOURCE_PORT: "端口不在支持范围，请查看地址说明。",
  SOURCE_LABEL: "请填写 1 至 32 个字符的唯一名称。",
  SOURCE_DUPLICATE: "已存在相同的数据源地址。",
  SOURCE_LIMIT: "最多保存 8 个自定义来源。",
  SOURCE_TEST_REQUIRED: "检测结果已过期，请重新检测。",
  SOURCE_PREFERRED: "请先将其他来源设为默认，再修改地址或移除。",
  SOURCE_UNKNOWN: "该来源已移除，请重新加载目录。",
  SOURCE_DENIED: "该地址或 DNS 解析结果不符合来源策略。",
  INVALID_ORIGIN: "地址格式有误。请使用源站地址，去掉路径、参数和凭据。",
  SOURCES_CONFLICT: "其他窗口已修改目录，请重新加载后再操作。",
  SOURCES_UNAVAILABLE: "无法读写私有数据目录，请检查应用存储。",
  SOURCES_INVALID_STORE: "私有目录无效，未覆盖原文件。请检查应用存储。",
  NETWORK_MISMATCH: "链身份不匹配。请核对链 ID、创世哈希和 Bitcoin 网络。",
  BITCOIN_NETWORK_MISMATCH: "Bitcoin 网络或创世哈希不匹配，请检查来源的 Core 配置。",
  STATE_CHANGED: "检测期间链上状态发生变化，请重新检测。",
  INDEXER_NETWORK_MISMATCH: "Bitcoin 索引的网络身份不匹配。",
  CHAIN_IDENTITY_UNAVAILABLE: "暂时无法核验链身份，请稍后重新检测。",
  CHAIN_CONFLICT: "同一高度的区块哈希不一致，请检查源站。",
  INDEX_UNAVAILABLE: "基础区块索引尚未就绪，请稍后重新检测。",
  RECHECK_HEAD: "链头和索引的采样时间不一致，请重新检测。",
  RATE_LIMITED: "检测或访问过于频繁，请稍后再试。",
  BUSY: "已有检测正在进行或服务繁忙，请稍后再试。",
  INVALID_RESPONSE: "响应与 Explorer 接口不匹配，请核对地址。",
  UNSUPPORTED_VERSION: "Explorer 接口版本不兼容，请核对网关版本。",
  INDEXER_NOT_READY: "来源索引尚未就绪，请稍后重新检测。",
  NOT_FOUND: "缺少 Explorer 基础接口，请确认节点已部署完整浏览器服务。",
  SOURCE_UNAVAILABLE: "从应用无法访问该地址，请检查端口、证书和网络。",
}

function display(entry: Entry) {
  return entry.label ?? (entry.id === "default" ? "内置来源" : entry.id)
}

function readProbe(data: Probe & {network: Record<string, unknown>}) {
  if (!Object.entries(identity).every(([key, value]) => data.network?.[key] === value) ||
      !/^[0-9a-f]{48}$/.test(data.ticket) || !Number.isSafeInteger(data.until) ||
      !Number.isSafeInteger(data.checked_at) || !Number.isSafeInteger(data.elapsed_ms) ||
      !/^\d{1,20}$/.test(data.head) || !/^\d{1,20}$/.test(data.indexed)) throw Error()
  return data
}

export function AddressFeatures({caps}: {caps:ReturnType<typeof addressCapabilities>}) {
  const names = [caps.passes && "矿工证", caps.balance && "稳定余额", caps.balance && caps.history && "资金流",
    caps.transactions && "已确认交易", caps.utxos && "未花费输出", caps.mempool && "待确认交易"].filter(Boolean)
  return <small>BTC 地址 · {names.length ? names.join("、") + "（来源声明）" : "未提供查询接口"}</small>
}

function ProbeResult({result}: {result: Probe}) {
  const index = result.anchors === "ready" ? "就绪" : result.anchors === "backfilling" ? "回填中" : "待就绪或未提供"
  return <div className="source-result">
    <b role="status"><CheckCircle2/>检测通过 · {result.elapsed_ms} ms</b>
    <small>{date(new Date(result.checked_at * 1000).toISOString())}</small>
    <p>链头 #{format(result.head)} · 已索引 #{format(result.indexed)}</p>
    <small>Chain ID {identity.chain_id} · {identity.btc_network}</small>
    <details><summary>创世哈希已核对</summary><code>{identity.genesis_hash}</code></details>
    <small>矿工证 {result.miner === "ready" ? "就绪" : "暂不可用"} · 双链索引 {index}</small>
    <small>BTC 链头 {result.bitcoin ? "可用" : "未提供"} · 趋势 {result.trends === "ready" ? "可用" :
      result.trends === "partial" ? "部分可用" : result.trends === "collecting" ? "采集中" : "暂不可用"}</small>
    {result.bitcoin_browse !== "disabled" && <small>Bitcoin 浏览接口 · {result.bitcoin_browse === "ready" ? "节点就绪" :
      result.bitcoin_browse === "syncing" ? "节点尚未就绪" : "暂时无法核对"}</small>}
    <AddressFeatures caps={addressCapabilities(result.bitcoin_address_capabilities)}/>
    <small>选配功能缺失不影响基础浏览。请在 2 分钟内保存。</small>
  </div>
}

export function SourceManager({id, directory, update, select, reload, expired}: Props) {
  const [action, edit] = useState<Action>()
  const [name, setName] = useState("")
  const [url, setURL] = useState("")
  const [probe, tested] = useState<Probe>()
  const [busy, working] = useState(false)
  const [error, fail] = useState("")
  const [notice, notify] = useState("")
  const current = useRef<AbortController | null>(null)
  const ref = useRef<HTMLDivElement>(null)
  const {sources, settings} = directory
  const preferred = settings?.preferred
  const entry = action?.entry
  const locked = entry && (entry.id === id || entry.id === preferred)
  useEffect(() => () => current.current?.abort(), [])
  useEffect(() => {
    if (!probe) return
    const timer = window.setTimeout(() => {
      tested(undefined)
      fail("SOURCE_TEST_REQUIRED")
    }, Math.max(0, probe.until * 1000 - Date.now()))
    return () => window.clearTimeout(timer)
  }, [probe])
  useEffect(() => {
    if (!action) return
    ref.current?.querySelector<HTMLInputElement>("input")?.focus({preventScroll:true})
    ref.current?.scrollIntoView({block:"start"})
  }, [action])

  useEffect(() => {
    if (probe || error) ref.current?.querySelector(error ? ".source-problem" : ".source-result")?.scrollIntoView({block:"nearest"})
    if (notice) ref.current?.scrollIntoView({block:"nearest"})
  }, [probe, error, notice])

  function begin(next?: Action) {
    current.current?.abort()
    current.current = null
    working(false)
    tested(undefined)
    fail("")
    notify("")
    setURL(next?.entry?.origin ?? "")
    setName(next?.entry?.label ?? "")
    edit(next)
  }

  async function run(test = false) {
    if (!action || !settings || current.current) return
    const origin = url.trim().replace(/\/$/, "")
    const save = action.kind === "edit"
    if (save && !validSource(origin)) return fail("INVALID_ORIGIN")
    if (save && !test && !name.trim()) return fail("SOURCE_LABEL")
    const body = test ? {origin} : {
      action: save ? "save" : action.kind, revision: settings.revision, id: entry?.id ?? null,
      ...(save ? {origin, label: name.trim(), ticket: probe?.ticket} : {})
    }
    const controller = current.current = new AbortController()
    fail("")
    working(true)
    if (test) tested(undefined)
    try {
      const path = "/client/v1/" + identity.bundle_id + (test ? "/source-test" : "/source-settings")
      const response = await fetch(path, {
        method:test ? "POST" : "PUT", credentials:"same-origin", redirect:"error", cache:"no-store",
        headers:{"Content-Type":"application/json", "X-Explorer-CSRF":settings.csrf},
        signal:AbortSignal.any([controller.signal, AbortSignal.timeout(18000)]), body:JSON.stringify(body),
      })
      const data = await response.json()
      if (controller.signal.aborted) return
      if (response.status === 401 || response.status === 403) return expired()
      if (!response.ok) {
        if (data?.error?.code === "SOURCE_TEST_REQUIRED") tested(undefined)
        return fail(data?.error?.code ?? "INVALID_RESPONSE")
      }
      if (test) {
        tested(readProbe(data))
      } else {
        const auth = session(data, "default")
        if (auth.expires <= Date.now()) return expired()
        update(auth.directory)
        begin()
        notify(save ? "已保存。切换来源后生效。" : action.kind === "prefer" ?
          "已设为默认。新标签页将使用此来源。" : "已移除数据源。")
      }
    } catch {
      if (!controller.signal.aborted) fail(test ? "SOURCE_UNAVAILABLE" : "UNCERTAIN")
    } finally {
      if (!controller.signal.aborted) {
        current.current = null
        working(false)
      }
    }
  }

  const refresh = <button type="button" onClick={reload}>重新加载目录</button>
  const problem = (code: string) => <div className="source-problem" role="alert">
    {Object.hasOwn(errors, code) ? errors[code] : "无法确认操作结果，请重新加载目录核对。"}
    {["UNCERTAIN","SOURCE_UNKNOWN","SOURCES_CONFLICT","SOURCES_UNAVAILABLE","SOURCES_INVALID_STORE"].includes(code) && refresh}
  </div>
  if (action) return <div className="source-editor" ref={ref}>
    <div className="section"><h3>{action.kind === "edit" ? entry ? "编辑数据源" : "添加数据源" :
      action.kind === "remove" ? "移除数据源" : "设为默认来源"}</h3>
      <button onClick={() => begin()} disabled={busy}>取消</button></div>
    {action.kind === "edit" ? <>
      <label>名称<input value={name} disabled={busy} maxLength={32} placeholder="例如 家中的节点"
        autoComplete="off" onChange={e => {setName(e.target.value); fail("")}}/></label>
      <label>Explorer 源站地址<input value={url} disabled={busy} readOnly={!!locked} inputMode="url"
        autoComplete="off" autoCapitalize="none" spellCheck={false} maxLength={513}
        placeholder="http://192.168.1.100:28080"
        onChange={e => {setURL(e.target.value); tested(undefined); fail("")}}/></label>
      {locked && <small>更换地址前，请先切换当前来源并取消该来源的默认设置。</small>}
      <small>请填写已启用完整 Explorer 的入口。域名和公网 IP 需使用 HTTPS。</small>
      {url.trim().startsWith("http://") && <small className="warn">HTTP 未加密，仅限可信内网或回环 IP。回环指向应用自身。</small>}
      <details><summary>支持的地址与端口</summary>
        <small>HTTPS 支持 443、8443、28443、38443。HTTP 支持 80、8080、28080、38080。请勿填写路径、参数、账号或密钥。</small>
      </details>
      {probe && <ProbeResult result={probe}/>}
    </> : <>
      <b>{display(action.entry)}</b><small>{action.entry.origin}</small>
      <p>{action.kind === "remove" ? "将从本实例移除。其他窗口不会自动切换。已保存的收藏不受影响。" :
        "新打开的窗口会向这个来源发送链上查询。当前标签页继续使用原来源。"}</p>
    </>}
    {error && problem(error)}
    <div className="source-buttons">
      {action.kind === "edit" && <button disabled={busy || !url.trim()} onClick={() => run(true)}>
        {busy && !probe ? "检测中…" : probe ? "重新检测" : "检测连接"}</button>}
      <button className={action.kind === "remove" ? "danger" : "primary"} disabled={busy ||
        action.kind === "edit" && (!probe || !name.trim())} onClick={() => run()}>
        {action.kind === "edit" ? "保存" : action.kind === "remove" ? "确认移除" : "确认设为默认"}</button>
    </div>
  </div>

  return <>
    {settings?.error && problem(settings.error)}
    {notice && <div ref={ref} role="status" className="source-notice">{notice}</div>}
    {sources.map(item => <div className="source-card" key={item.id}>
      <button className="source-option" aria-pressed={item.id === id} disabled={item.id === id}
        onClick={() => select(item.id)}>
        <span>{display(item)}{preferred === item.id && <em>默认来源</em>}<small>{item.origin}</small></span>
        <span>{item.id === id ? "使用中" : "切换"}</span>
      </button>
      {!settings?.error && <div className="source-actions">
        {item.id !== preferred && <button onClick={() => begin({kind:"prefer",entry:item})}>设为默认</button>}
        {item.label && <>
          <button onClick={() => begin({kind:"edit",entry:item})}><Pencil/>编辑</button>
          <button disabled={item.id === id || item.id === preferred} title="移除前请切换到其他来源并取消默认设置"
            onClick={() => begin({kind:"remove",entry:item})}><Trash2/>移除</button>
        </>}
      </div>}
    </div>)}
    {!settings?.error && <button className="add-source" onClick={() => begin({kind:"edit"})}
      disabled={sources.filter(row => row.label).length >= 8}><Plus/>添加数据源</button>}
    {sources.filter(row => row.label).length >= 8 && <small>已保存 8 个来源。移除一个后可继续添加。</small>}
    <small>来源仅保存在本应用实例。手动切换会返回概览，当前标签页单独记住选择。</small>
  </>
}
