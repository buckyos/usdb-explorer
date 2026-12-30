import {useEffect, useRef, useState} from "react"
import {ArrowUpRight, Droplets, Wallet} from "lucide-react"
import {app, identity, type Overview, type Page} from "./read"

function classicPath(route: string, page: Page) {
  const item = page.details?.length === 1 ? page.details[0] : page.callSubject
  if (item) {
    if (item.kind === "block" && (route.startsWith("anchor/") || route.startsWith("economics/")))
      return "/usdb/economics?block=" + item.id
    return "/" + item.kind + "/" + item.id
  }
  const pass = page.pass ?? page.events
  if (pass) return "/usdb/passes?" + new URLSearchParams({id: pass.id, height: pass.height, state: pass.state})
  if (page.candidates) return "/usdb/passes?" + new URLSearchParams({height: page.candidates.height, state: page.candidates.state})
  if (page.accounts) return "/accounts"
  if (page.calls) return "/internal-txs"
  if (page.blocks) return "/blocks"
  if (page.txs) return "/txs"
  return "/"
}

type Provider = {request: (request: {method: string, params: unknown[]}) => Promise<unknown>}

// Only website builds can initiate a request. Never pass upstream-provided URLs to a wallet.
async function verifiedNetwork(signal: AbortSignal) {
  const origin = location.origin
  const options: RequestInit = {credentials: "omit", redirect: "error", cache: "no-store",
    signal: AbortSignal.any([signal, AbortSignal.timeout(8000)])}
  async function read(path: string, body?: object) {
    const response = await fetch(path, body ? {...options, method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body)} : options)
    if (!response.ok) throw Error()
    return response.json()
  }
  const [config, chain, genesis] = await Promise.all([
    read("/network.json"),
    read("/rpc", {jsonrpc: "2.0", id: 1, method: "eth_chainId", params: []}),
    read("/rpc", {jsonrpc: "2.0", id: 2, method: "eth_getBlockByNumber", params: ["0x0", false]}),
  ])
  const one = (values: unknown, url: string) => Array.isArray(values) && values.length === 1 && values[0] === url
  if (config.chainId !== identity.chain_id_hex || config.chainName !== "USDB Testnet" ||
      config.nativeCurrency?.name !== "USDB" || config.nativeCurrency?.symbol !== "USDB" || config.nativeCurrency?.decimals !== 18 ||
      !one(config.rpcUrls, origin + "/rpc") || !one(config.blockExplorerUrls, origin) ||
      chain.jsonrpc !== "2.0" || chain.id !== 1 || chain.error || chain.result !== identity.chain_id_hex ||
      genesis.jsonrpc !== "2.0" || genesis.id !== 2 || genesis.error || genesis.result?.hash !== identity.genesis_hash) throw Error()
  return {chainId: identity.chain_id_hex, chainName: "USDB Testnet",
    nativeCurrency: {name: "USDB", symbol: "USDB", decimals: 18}, rpcUrls: [origin + "/rpc"],
    blockExplorerUrls: [origin], iconUrls: [origin + "/assets/usdb/logo.png"]}
}

function WalletAction() {
  const active = useRef<AbortController | null>(null)
  const [pending, setPending] = useState(false)
  const [message, setMessage] = useState("")
  useEffect(() => () => active.current?.abort(), [])
  if (location.protocol !== "https:") return <small>添加钱包网络需要 HTTPS</small>
  async function add() {
    if (active.current) return
    const controller = active.current = new AbortController()
    setPending(true)
    setMessage("正在核对测试网与 RPC…")
    let verified = false
    try {
      const wallet = (window as Window & {ethereum?: Provider}).ethereum
      if (typeof wallet?.request !== "function") return setMessage("未检测到浏览器钱包。")
      const network = await verifiedNetwork(controller.signal)
      if (controller.signal.aborted) return
      verified = true
      setMessage("请在钱包中核对 USDB 测试网信息。")
      await wallet.request({method: "wallet_addEthereumChain", params: [network]})
      setMessage("请求已完成，请在钱包中选择 USDB 测试网。")
    } catch {
      setMessage(verified ? "钱包请求未完成，可稍后重试。" : "无法核实 RPC 和测试网身份，已停止添加。")
    } finally {
      active.current = null
      setPending(false)
    }
  }
  return <>
    <button onClick={add} disabled={pending}><Wallet/>添加测试网到钱包</button>
    {message && <small role="status">{message}</small>}
  </>
}

export function Portals({view, page, route}: {view: Overview, page: Page, route: string}) {
  const {classic, faucet} = view.auth.directory
  if (!classic) return null
  const external = {target: "_blank", rel: "noopener noreferrer"}
  const path = route ? classicPath(route, page) : "/"
  return <div className="portals">
    <a href={classic + path} {...external}>{path === "/" ? "经典版与合约工具" : "在经典版查看"}<ArrowUpRight/></a>
    {!route && identity.bundle_id === "usdb-testnet-v1" && <>
      {faucet && <a href={classic + "/usdb/faucet"} {...external}><Droplets/>测试网水龙头</a>}
      {app ? <a href={classic + "/usdb"} {...external}><Wallet/>前往网站添加网络<ArrowUpRight/></a> :
        view.auth.source === classic && <WalletAction/>}
    </>}
  </div>
}
