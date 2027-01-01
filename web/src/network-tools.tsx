import {corePath} from "./bitcoin-read"
import {useEffect, useRef, useState} from "react"
import {Check, ChevronDown, ClipboardCheck, Globe, Link2, Server} from "lucide-react"
import {activeNetwork, app, identity, networks, type Directory} from "./networks"
import {readDirectory, snapshotPath, type Overview, type Page} from "./read"
import {Info, format, prefix} from "./shared"
import {AddressFeatures, SourceManager} from "./source-manager"
import {version} from "../package.json"

type PickerProps = {
  id: string, view?: Overview, saved: boolean, select: (id: string) => void
}

export function NetworkPicker({id, view, saved, select}: PickerProps) {
  const [open, setOpen] = useState(false)
  const [local, update] = useState<Directory>()
  const [failed, setFailed] = useState(false)
  const [attempt, retry] = useState(0)
  const dialog = useRef<HTMLDialogElement>(null)
  const directory = app ? local : view?.auth.directory ?? local
  function expired() {
    setFailed(true)
    update(undefined)
  }
  function reload() {
    setFailed(false)
    update(undefined)
    retry(n => n+1)
  }

  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    let expiry: number, verify: number
    const hide = () => {if (document.hidden) dialog.current?.close()}
    const close = () => dialog.current?.close()
    window.addEventListener("pagehide", close)
    document.addEventListener("visibilitychange", hide)
    // Fetch private settings locally, including while the selected source is offline.
    readDirectory(controller.signal).then(auth => {
      if (controller.signal.aborted) return
      if (app) {
        const ms = auth.expires - Date.now()
        if (ms <= 0) return expired()
        expiry = window.setTimeout(expired, Math.min(ms, 2147483647))
        // Recheck the session while private names and LAN origins are visible.
        // Keep the original revision while editing so stale writes fail closed.
        async function checkOwner() {
          try {
            const next = await readDirectory(controller.signal)
            if (controller.signal.aborted) return
            if (next.directory.settings?.csrf !== auth.directory.settings?.csrf ||
                next.expires <= Date.now()) return expired()
            verify = window.setTimeout(checkOwner, 15000)
          } catch { if (!controller.signal.aborted) expired() }
        }
        verify = window.setTimeout(checkOwner, 15000)
      }
      update(auth.directory)
    }).catch(() => {if (!controller.signal.aborted) expired()})
    return () => {
      window.removeEventListener("pagehide", close)
      document.removeEventListener("visibilitychange", hide)
      window.clearTimeout(verify)
      controller.abort()
      window.clearTimeout(expiry)
    }
  }, [open, attempt])

  return <>
    <button className="network" onClick={() => {
      setFailed(false)
      setOpen(true)
      dialog.current?.showModal()
    }} aria-haspopup="dialog" title="网络与数据源">
      <b className={saved ? "local" : view ? "" : "paused"}/>{activeNetwork.name}<ChevronDown/>
    </button>
    <dialog ref={dialog} className="directory" aria-label="网络与数据源" onClose={() => {setOpen(false); update(undefined)}}>
      <div className="section"><h2><Globe/>网络与数据源</h2><button onClick={() => dialog.current?.close()}>关闭</button></div>
      <div className="network-tabs">{networks.map(item => item === activeNetwork ?
        <div className="choice" key={item.name}>{item.name}<Check aria-label="已选择"/></div> :
        <button className="choice" key={item.name} disabled>{item.name}<small>待开放</small></button>)}</div>
      <div className="section source-heading"><h2><Server/>数据源</h2>
        <span className={view ? "pill" : "warn"}>{saved ? "收藏独立存储" : view ? "身份已核对" : "尚未核对"}</span>
      </div>
      {directory ? <>
        {app ? <SourceManager id={id} directory={directory} select={select} update={update}
          expired={expired} reload={reload}/> : <>
          {directory.sources.map(item => <button className="source-option" key={item.id}
            aria-pressed={item.id === id} disabled={item.id === id} onClick={() => select(item.id)}>
            <span>{item.id === "default" ? "默认来源" : item.id}<small>{item.origin}</small></span>
            {item.id === id ? <span>使用中</span> : <span>切换</span>}
          </button>)}
          <small>{directory.sources.length === 1 ? "此版本只配置了一个来源。" : "手动切换后返回概览并重新核验。仅在本标签页生效。"}</small>
        </>}
        {app && directory.sources.some(item => item.origin.startsWith("http://")) &&
          <small className="warn">HTTP 来源未加密，仅适合可信内网。回环地址指向应用自身。</small>}
        {view && <p>当前链头 #{format(view.head)}　·　{view.indexed ? "已索引 #" + format(view.indexed) : "索引不可用"}</p>}
        {view && <AddressFeatures caps={view.addresses}/>}
        {view?.bitcoinAvailable && <small>当前来源已启用 Bitcoin 浏览接口 v1{view.bitcoinStats && " · 网络统计"}</small>}
      </> : <small role="status">{failed ? "无法加载来源目录，请核对配置或重新登录。" : "正在读取来源目录…"}{failed && <button onClick={reload}>重试</button>}</small>}
      <details><summary>核对网络标识</summary>
        <Info rows={[["预期网络", identity.bundle_id], ["Chain ID", identity.chain_id],
          ["创世哈希", identity.genesis_hash], ["Bitcoin 网络", "主网 · 只读"]]}/>
      </details>
      <small>公开分享站点 · {directory?.publicBase ?? "未配置"}</small>
      <div className="about-client">
        <b>{app ? "BuckyOS App" : "公开网站"} · USDB Explorer {version}</b>
        <small>链上数据只读。节点管理请使用 USDB Node。</small>
      </div>
    </dialog>
  </>
}

// Construct every public identifier from validated output. Never copy the current URL.
function objectPath(route: string, page: Page) {
  if (page.btcAddress) {
    const {address, pinned, passes} = page.btcAddress
    if (!passes.value && (pinned || (!page.btcAddress.point.value && !page.btcAddress.enabled.length))) return
    return "bitcoin/address/" + address + (pinned && passes.value ? "/" + snapshotPath(passes.value) : "")
  }
  if (page.core) return corePath(page.core)
  if (page.bitcoin) return "btc/" + page.bitcoin.id
  if (page.events) return "history/" + page.events.id + "/" + snapshotPath(page.events)
  if (page.pass) return "pass/" + page.pass.id + "/" + snapshotPath(page.pass)
  if (page.candidates) return "passes/" + snapshotPath(page.candidates)
  const item = page.callSubject ?? (page.details?.length === 1 && !page.partial ? page.details[0] : null)
  if (!item) return
  if (item.kind === "block") {
    const kind = route.startsWith("anchor/") ? "anchor" : route.startsWith("economics/") ? "economics" : "block"
    return kind + "/" + item.id
  }
  return (item.kind === "tx" ? "transaction/" : "address/") + item.id.toLowerCase() +
    (page.callSubject ? "/internal-transactions" : "")
}

export function PublicLink({route, page, view}: {route: string, page: Page, view: Overview}) {
  const path = objectPath(route, page)
  if (!path) return null
  const base = view.auth.directory.publicBase
  return <Share key={String(base) + path} path={path} base={base} expires={view.auth.expires}/>
}

function Share({path, base, expires}: {path: string, base: string | null, expires: number}) {
  const [copied, setCopied] = useState(false)
  const dialog = useRef<HTMLDialogElement>(null)
  const [manual, setManual] = useState("")
  async function copy() {
    if (app && Date.now() >= expires) return
    if (!base) return dialog.current?.showModal()
    const value = base + prefix + path
    try {
      await navigator.clipboard.writeText(value)
      setCopied(true)
    } catch {
      setManual(value)
      dialog.current?.showModal()
    }
  }
  const label = base ? "复制公开链接" : "公开链接未配置"
  return <>
    <button className="share" aria-label={label} title={label} onClick={copy} onBlur={() => setCopied(false)}>
      {copied ? <ClipboardCheck/> : <Link2/>}<span aria-live="polite">{copied ? "已复制公开链接" : label}</span>
    </button>
    <dialog className="public-link" aria-label="公开链接" ref={dialog}>
      <div className="section"><h2>公开链接</h2><button onClick={() => dialog.current?.close()}>关闭</button></div>
      {base ? <><small>当前环境无法写入剪贴板，请手动复制。</small>
        <textarea readOnly rows={5} value={manual} onFocus={event => event.target.select()} aria-label="公开链接地址"/></> :
        <small>尚未配置公开分享站点，无法生成公开链接。</small>}
    </dialog>
  </>
}
