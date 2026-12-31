import {useEffect, useRef, useState} from "react"
import {ArrowLeft} from "lucide-react"
import {app, height, snapshotPath, type Page} from "./read"
import {format, prefix, short} from "./shared"

// Desktop attaches this nonce to bare App URLs. Never copy it into an object link.
const frameLaunch = /^#bfp=[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
export const current = () => !location.hash || (app && frameLaunch.test(location.hash)) ? "" :
  location.hash.startsWith(prefix) ? location.hash.slice(prefix.length) : "invalid"

const home = {path: "", label: "概览"}
const blocks = {path: "blocks", label: "区块列表"}
const transactions = {path: "transactions", label: "交易列表"}
const accounts = {path: "accounts", label: "账户排行"}
const bitcoin = {path: "bitcoin", label: "Bitcoin"}
const passes = {path: "passes", label: "矿工证中心"}
const economics = {path: "economics", label: "区块经济"}

function describe(route: string, page?: Page) {
  const path = route.split("?")[0]
  const [kind, id] = path.split("/")
  const subject = page?.details?.length === 1 ? page.details[0] : undefined
  const number = subject?.kind === "block" ? subject.height : page?.bitcoin?.n
  const suffix = number ? "#" + format(number) : id && height(id) ? "#" + format(id) : ""
  const detail = subject?.kind === "block" ? "block" : subject?.kind === "tx" ? "transaction" : kind
  if (path.endsWith("/internal-transactions")) {
    const parent = page?.callSubject
    return {active: "internal-transactions", label: "内部交易", group: "USDB",
      parent: parent ? {path: kind + "/" + parent.id, label: kind === "address" ? "地址详情" : "交易详情"} :
        {path: "internal-transactions", label: "全部内部交易"}}
  }
  switch (detail) {
    case "block":
      if (kind === "anchor") return {active: "bitcoin", label: "USDB 锚点 " + suffix, parent: bitcoin}
      if (kind === "economics") return {active: kind, label: "分账 " + suffix, parent: economics}
      return {active: blocks.path, label: suffix || "区块详情", parent: blocks, group: "USDB"}
    case "transaction": return {active: transactions.path, label: subject?.kind === "tx" ? "交易 " + short(subject.id) : "交易详情", parent: transactions, group: "USDB"}
    case "address": return {active: accounts.path, label: subject?.kind === "address" ? "地址 " + short(subject.id) : "地址详情", parent: accounts, group: "USDB"}
    case "blocks": return {active: kind, label: blocks.label, group: "USDB"}
    case "transactions": return {active: kind, label: transactions.label, group: "USDB"}
    case "accounts": return {active: kind, label: accounts.label, group: "USDB"}
    case "internal-transactions": return {active: kind, label: "内部交易", group: "USDB"}
    case "trends": return {active: kind, label: "统计与趋势", group: "USDB"}
    case "anchor": return {active: "bitcoin", label: "USDB 锚点", parent: bitcoin}
    case "btc": return {active: "bitcoin", label: "区块 " + suffix, parent: bitcoin}
    case "bitcoin": {
      if (id === "address") return {active: kind, parent: bitcoin, label: "地址详情"}
      if (id === "stats") return {active: kind, parent: bitcoin, label: "网络统计"}
      const core = page?.core
      if (core?.kind === "tx") return {active: kind, group: bitcoin.label, label: "交易 " + short(core.id),
        parent: {path: "bitcoin/block/" + core.header.hash, label: "区块 #" + format(String(core.header.n))}}
      if (id) return {active: kind, parent: bitcoin, label: id === "search" ? "选择查询类型" : id === "tx" ?
        "交易详情" : core?.kind === "block" ? "区块 #" + format(String(core.header.n)) : "区块详情"}
      return {active: kind, label: bitcoin.label}
    }
    case "passes": return {active: kind, label: id ? "历史候选集" : passes.label, parent: id ? passes : undefined}
    case "pass": return {active: "passes", label: "矿工证详情", parent: page?.pass && path.split("/").length > 2 ?
      {path: "passes/" + snapshotPath(page.pass), label: "历史候选集"} : passes}
    case "history": return {active: "passes", label: "历史事件", parent: page?.events ?
      {path: "pass/" + page.events.id + "/" + snapshotPath(page.events), label: "矿工证详情"} : passes}
    case "economics": return {active: kind, label: id ? "单块分账" : economics.label, parent: id ? economics : undefined}
    case "saved": return {active: kind, label: "我的收藏"}
    case "search": return {active: kind, label: "查询结果", group: "USDB"}
    default: return {active: kind, label: route ? "未知页面" : home.label}
  }
}

// Keep just a page type, never search terms or object IDs.
function originKind(route: string) {
  if (route === "invalid") return undefined
  const path = route.split("?")[0]
  if (path.endsWith("/internal-transactions")) return "internal-transactions"
  if (path === "bitcoin/stats") return path
  if (/^bitcoin\/(search|tx|block|address)\//.test(path)) return path.split("/").slice(0, 2).join("/")
  return path.split("/")[0]
}

// Only entries created by this document's own links or searches have a known predecessor.
function activeRoute(sourceId: string) {
  const route = current()
  if (history.state?.sourceId !== undefined && history.state.sourceId !== sourceId) {
    const first = route.split("?")[0]
    history.replaceState(null, "", route === "invalid" ? location.href : prefix + first)
    return first
  }
  if (route.includes("?") && !history.state?.sourceId)
    history.replaceState({...history.state, sourceId}, "")
  return route
}

export function useRoute(sourceId: string) {
  const [route, navigate] = useState(() => activeRoute(sourceId))
  const restore = useRef<number | null>(null)
  useEffect(() => {
    const original = history.scrollRestoration
    history.scrollRestoration = "manual"
    function follow(event: MouseEvent) {
      if (event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
      const link = event.target instanceof Element && event.target.closest("a")
      if (!link || link.target || !link.getAttribute("href")?.startsWith(prefix)) return
      event.preventDefault()
      if (link.hash === location.hash) return
      if (link.hasAttribute("data-parent")) {
        // A deep link has no known predecessor. Replace it so Back cannot create a loop.
        history.replaceState(null, "", link.hash)
        change()
        return
      }
      // Keep Back on the same snapshot after leaving a live list.
      const live = current() === "passes" || /^bitcoin\/address\/[a-zA-Z0-9]+$/.test(current())
      const back = live ? link.dataset.return : undefined
      const {offset, total, energy, id, rankOffset} = link.dataset
      const paging = link.hasAttribute("data-next") ? {previous: true, rankOffset,
        continuation: total ? {offset, total, energy, id} : undefined} : {}
      visit(link.hash, back, paging)
    }
    function visit(href: string, back?: string, paging = {}) {
      if (href === location.hash || !href.startsWith(prefix)) return
      const from = current()
      history.replaceState({...history.state, sourceId, y: window.scrollY}, "", back ?? location.href)
      location.hash = href
      history.replaceState({...paging, sourceId, from: originKind(from)}, "")
    }
    function search(event: Event) {
      visit((event as CustomEvent<string>).detail)
    }
    function change() {
      const target = activeRoute(sourceId)
      restore.current = history.state?.y ?? 0
      navigate(target)
    }
    document.addEventListener("click", follow)
    window.addEventListener("explorer-search", search)
    window.addEventListener("hashchange", change)
    return () => {
      document.removeEventListener("click", follow)
      window.removeEventListener("explorer-search", search)
      window.removeEventListener("hashchange", change)
      history.scrollRestoration = original
    }
  }, [sourceId])
  function restorePosition() {
    if (restore.current === null) return
    document.querySelector("main")?.focus({preventScroll: true})
    window.scrollTo(0, restore.current)
    restore.current = null
  }
  return {route, restorePosition}
}

export function submitSearch(href: string) {
  window.dispatchEvent(new CustomEvent("explorer-search", {detail: href}))
}

export function trail(route: string, page?: Page) {
  const {active, label, parent, group} = describe(route, page)
  const up = parent ?? home
  const from = history.state?.from
  const known = typeof from === "string" && route !== "invalid" && history.length > 1
  const previous = !known ? up.label : history.state.previous ? "上一页" : describe(from).label
  const caption = "返回" + previous
  const content = <><ArrowLeft aria-hidden="true"/>返回</>
  const props = {className: "back", "aria-label": caption, "data-destination": previous}
  return {active, path: route && <>
    {known ? <button {...props} onClick={() => history.back()}>{content}</button> :
      <a {...props} data-parent href={prefix + up.path}>{content}</a>}
    <ol className="breadcrumbs" aria-label="页面路径">
      {group && <li>{group}</li>}
      {parent && <li><a href={prefix + up.path}>{up.label}</a></li>}
      <li aria-current="page">{label}</li>
    </ol>
  </>}
}
