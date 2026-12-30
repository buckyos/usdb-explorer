import {activeNetwork} from "./networks"
import {useEffect, useRef, useState} from "react"
import {ArrowRight, BadgeCheck, Download, Pencil, Plus, Search, Star, Trash2, Wallet, X} from "lucide-react"
import {app, identity} from "./read"
import {prefix} from "./shared"
import {download, favorites, identify, maximum, validText, type Favorite, type Saved} from "./collection"

type Target = Pick<Favorite, "kind" | "id">
type Action = {type: "edit", target?: Target} | {type: "remove", target: Target} | {type: "clear" | "export"}
const names = {address: "地址", pass: "矿工证"}
const privacy = app ? "仅保存在此 BuckyOS 应用实例，限所有者查看。" :
  "仅保存在此浏览器的当前站点。共用浏览器的其他人也能看到。"
const passHint = "按铭文 ID 关注，打开时查询最新状态，不保存历史快照。"

function Editor({action, saved, close, submit, busy}: {
  action: Action, saved: Saved, close: () => void, submit: (items: Favorite[]) => void, busy: boolean
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])
  const items = saved.collection.items
  const target = "target" in action ? action.target : undefined
  const existing = items.find(row => row.id === target?.id)
  const [entry, setEntry] = useState(target?.id ?? "")
  const [label, setLabel] = useState(existing?.label ?? "")
  const [note, setNote] = useState(existing?.note ?? "")
  const [error, setError] = useState("")
  const id = entry.trim().toLowerCase()
  const kind = identify(id)
  const editing = action.type === "edit"
  const destructive = action.type === "remove" || action.type === "clear"
  const title = action.type === "export" ? "导出收藏" : action.type === "clear" ? "清空收藏" :
    action.type === "remove" ? "移除收藏" : existing ? "编辑收藏" : target ? "收藏" + names[target.kind] : "添加收藏"
  function confirm() {
    if (busy) return
    if (action.type === "export") {
      try {download(saved); close()} catch {setError("无法导出，请检查浏览器下载设置。")}
      return
    }
    if (action.type === "clear") return submit([])
    const other = items.filter(row => row.id !== id)
    if (action.type === "remove") return submit(other)
    if (!kind) return setError("请输入完整的 USDB 地址或矿工证铭文 ID。")
    if (!existing && other.length !== items.length) return setError("此对象已收藏，可在收藏列表中编辑。")
    if (other.length >= maximum) return setError("收藏已满，请先移除其他条目。")
    if (!validText(label, 40) || !validText(note, 160)) return setError("请检查文本长度并去除控制字符。")
    submit([{kind, id, label: label.trim(), note: note.trim()}, ...other])
  }
  return <dialog className="saved-dialog" ref={dialog} aria-label={title}
    onKeyDown={event => {
      if (event.key === "Enter" && !event.nativeEvent.isComposing && event.target instanceof HTMLInputElement) {
        event.preventDefault()
        confirm()
      }
    }}
    onCancel={event => {event.preventDefault(); if (!busy) close()}}>
    <div className="section"><h2><Star/>{title}</h2><button disabled={busy} aria-label="关闭" onClick={close}><X/></button></div>
    {action.type === "export" ? <p>下载 {activeNetwork.name}的 {items.length} 条收藏。JSON 文件包含完整标识、标签和备注，请妥善保管。</p> :
      action.type === "clear" ? <p>将永久移除 {activeNetwork.name}的全部 {items.length} 条收藏，包括标签和备注。此操作无法撤销。</p> :
      action.type === "remove" ? <><p>移除此条收藏及其标签和备注？</p><bdi>{existing?.label}</bdi><code>{id}</code></> :
      <>
        {target ? <code>{id}</code> : <label>USDB 地址或矿工证铭文 ID
          <input autoComplete="off" spellCheck={false} value={entry} onChange={e => setEntry(e.target.value)} maxLength={80} placeholder="粘贴完整标识"/></label>}
        {kind === "pass" && <small>{passHint}</small>}
        <label>标签（选填）<input autoComplete="off" spellCheck={false} placeholder="例如，测试账户" value={label} onChange={e => setLabel(e.target.value)} maxLength={40}/></label>
        <label>备注（选填）<input autoComplete="off" spellCheck={false} value={note} onChange={e => setNote(e.target.value)} maxLength={160} placeholder="最多 160 字，请勿填写私钥或助记词"/></label>
        <small>{privacy}</small>
      </>}
    {error && <p role="alert">{error}</p>}
    <div className="saved-actions">
      <button onClick={close} disabled={busy}>取消</button>
      <button onClick={confirm} className={destructive ? "primary remove" : "primary"} disabled={busy}>
        {busy ? "正在保存…" : editing ? "保存" : action.type === "export" ? "下载 JSON" : action.type === "clear" ? "确认清空" : "确认移除"}
      </button>
    </div>
  </dialog>
}

function List({items, select}: {items: Favorite[], select: (action: Action) => void}) {
  const [kind, filter] = useState<"all" | Favorite["kind"]>("all")
  const [text, search] = useState("")
  useEffect(() => {
    if (!items.length) {search(""); filter("all")}
  }, [items])
  const needle = text.trim().toLowerCase()
  const visible = items.filter(row => (kind === "all" || row.kind === kind) &&
    [row.id, row.label, row.note].some(value => value.toLowerCase().includes(needle)))
  return <>
    <div className="list-head saved-head">
      <div><div className="eyebrow">{activeNetwork.name} · {items.length} / {maximum}</div><h1><Star/>个人收藏</h1></div>
      <button className="primary" onClick={() => select({type: "edit"})}><Plus/>添加收藏</button>
    </div>
    <section className="panel saved-panel">
      <div className="saved-bar">
        <div className="saved-filters">{(["all", "address", "pass"] as const).map(type =>
          <button key={type} aria-pressed={kind === type} onClick={() => filter(type)}>
            {type === "all" ? "全部" : names[type]} <span>{type === "all" ? items.length : items.filter(row => row.kind === type).length}</span>
          </button>)}</div>
        <label className="saved-search"><Search/><input type="search" autoComplete="off" spellCheck={false}
          aria-label="搜索收藏" value={text} placeholder="搜索标签、备注或标识" onChange={e => search(e.target.value)}/></label>
      </div>
      {!items.length ? <div className="saved-empty">
        <Star/><h2>还没有收藏</h2><p>从地址或矿工证详情开始关注，也可以直接添加完整标识。</p>
        <div><a href={prefix+"accounts"}>浏览账户排行 <ArrowRight/></a><a href={prefix+"passes"}>浏览矿工证 <ArrowRight/></a></div>
      </div> : !visible.length ? <p className="empty">没有匹配的收藏。<button onClick={() => {search(""); filter("all")}}>重置筛选</button></p> :
        <ul className="saved-list">{visible.map(row => <li key={row.id}>
          <span className="symbol">{row.kind === "pass" ? <BadgeCheck/> : <Wallet/>}</span>
          <div>
            <a href={prefix+row.kind+"/"+row.id}><bdi>{row.label || names[row.kind]}</bdi><ArrowRight/></a>
            <code>{row.id}</code>
            {row.note && <p dir="auto">{row.note}</p>}
          </div>
          <small>{row.kind === "pass" ? "矿工证 · 最新" : "USDB 地址"}</small>
          <div className="saved-actions">
            <button onClick={() => select({type:"edit", target:row})}><Pencil/>编辑</button>
            <button onClick={() => select({type:"remove", target:row})}><Trash2/>移除</button>
          </div>
        </li>)}</ul>}
      <div className="saved-bar saved-bottom">
        <small>{privacy}<br/>仅打开详情时查询链上数据。{passHint}</small>
        <div className="saved-actions">
          <button disabled={!items.length} onClick={() => select({type:"export"})}><Download/>导出</button>
          <button disabled={!items.length} onClick={() => select({type:"clear"})}>清空收藏</button>
        </div>
      </div>
    </section>
  </>
}

// On detail pages read private data only when the user opens the editor.
export function Favorites({target, onReady}: {target?: Target, onReady?: () => void}) {
  const [action, select] = useState<Action>()
  const [saved, set] = useState<Saved>()
  const [error, fail] = useState("")
  const [busy, saving] = useState(false)
  const [notice, notify] = useState("")
  const [attempt, retry] = useState(0)
  const request = useRef<AbortController | null>(null)
  const active = !target || !!action
  useEffect(() => {
    if (saved || error) onReady?.()
  }, [saved, error, onReady])
  function reset(message: string) {
    request.current?.abort()
    select(undefined)
    set(undefined)
    saving(false)
    notify("")
    fail(message)
  }
  useEffect(() => {
    if (!active) return
    if (app && document.hidden) return reset("收藏已隐藏，请重新载入。")
    const task = request.current = new AbortController()
    fail("")
    notify("")
    favorites(task.signal).then(result => {
      if (!task.signal.aborted) set(result)
    }).catch(err => {if (!task.signal.aborted) reset(err.message)})
    return () => task.abort()
  }, [active, attempt])
  useEffect(() => {
    if (!app || (!active && !notice)) return
    const hide = () => reset("收藏已隐藏，请重新载入。")
    const visibility = () => {if (document.hidden) hide()}
    window.addEventListener("pagehide", hide)
    document.addEventListener("visibilitychange", visibility)
    return () => {
      document.removeEventListener("visibilitychange", visibility)
      window.removeEventListener("pagehide", hide)
    }
  }, [active, notice])
  useEffect(() => {
    if (!app || !saved?.expires) return
    const expired = () => reset("BuckyOS 会话已失效，请重新登录后载入收藏。")
    const task = new AbortController()
    const timeout = window.setTimeout(expired, Math.min(saved.expires - Date.now(), 2147483647))
    // Revalidate the owner while private data is visible, without contacting the chain.
    const timer = window.setInterval(async () => {
      try {
        const response = await fetch("/client/v1/session", {cache: "no-store", redirect: "error",
          headers: {"X-Explorer-CSRF": saved.csrf!},
          signal: AbortSignal.any([task.signal, AbortSignal.timeout(6000)])})
        if (!response.ok || (await response.json()).network !== identity.bundle_id) throw new Error()
      } catch {
        if (!task.signal.aborted) expired()
      }
    }, 15000)
    return () => {task.abort(); window.clearTimeout(timeout); window.clearInterval(timer)}
  }, [saved])

  function close() {
    select(undefined)
    if (target) set(undefined)
  }
  async function submit(items: Favorite[]) {
    const signal = request.current?.signal
    if (!signal || signal.aborted || !saved || busy) return
    saving(true)
    try {
      const result = await favorites(signal, saved, items)
      if (signal.aborted) return
      if (!target) set(result)
      notify(items.length < saved.collection.items.length ? "已移除" : "已保存")
      close()
      saving(false)
    } catch (err) {
      if (!signal.aborted) reset((err as Error).message)
    }
  }

  return <>
    {target && <div className="follow">
      <button onClick={() => select({type:"edit", target})} disabled={active}>
        <Star/>{notice ? "已收藏 · 编辑" : target.kind === "pass" ? "关注矿工证" : "收藏地址"}
      </button>
      <a href={prefix+"saved"}>查看收藏 <ArrowRight/></a>
    </div>}
    {error ? <p role="alert" className="warning">{error}
      {!target && <button onClick={() => retry(n => n+1)}>重新载入</button>}</p> :
      active && !saved ? <p role="status" className="empty">正在读取收藏…</p> :
        saved && !target && <List items={saved.collection.items} select={select}/>}
    {notice && <small role="status" className="saved-status">{notice}</small>}
    {action && saved && <Editor action={action} saved={saved} close={close} submit={submit} busy={busy}/>}
  </>
}

export function Follow({kind, id}: Target) {
  return <Favorites key={id} target={{kind, id: id.toLowerCase()}}/>
}
