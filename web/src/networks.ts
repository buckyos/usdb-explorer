import catalog from "../../explorer/networks/usdb-testnet-v1.json"

export const app = import.meta.env.MODE === "buckyos"
const testnet = {
  bundle_id: catalog.bundle_id,
  chain_id: String(catalog.chain_id),
  chain_id_hex: "0x" + catalog.chain_id.toString(16),
  genesis_hash: catalog.genesis_block_hash,
  btc_network: catalog.btc_network_id,
  btc_index_origin_height: catalog.btc_index_origin_height,
}
// Unreleased networks have neither routes nor a source or storage namespace.
export const networks = [
  {name: "USDB 测试网", identity: testnet, registry: catalog.btc_activation_registry_id},
  {name: "USDB 主网", identity: null},
] as const
export const activeNetwork = networks[0]
export const {identity, registry} = activeNetwork
export class ReadError extends Error {}
export type ReadScope = {readonly signal: AbortSignal, readonly sourceId: string}
export type Entry = {id: string, origin: string, label?: string}
type Settings = {revision: number, preferred: string | null, csrf: string, error?: string}
export type Directory = {sources: Entry[], settings?: Settings, publicBase: string | null, classic: string | null, faucet: boolean}
const validId = /^[a-z][a-z0-9-]{0,31}$/
const sourceKey = ["usdb-explorer", app ? "app" : "site", location.pathname,
  identity.bundle_id, identity.chain_id, identity.genesis_hash].join(":")

export function preference() {
  try {
    const stored = sessionStorage.getItem(sourceKey)
    return stored === null ? (app ? null : "default") : validId.test(stored) ? stored : ""
  } catch { return app ? null : "default" }
}
export function rememberSource(id: string) {
  try {
    sessionStorage.setItem(sourceKey, id)
    return true
  } catch { return false }
}

function publicMount(value: unknown) {
  if (typeof value !== "string" || value.length > 512) return null
  try {
    const {origin, hostname, pathname} = new URL(value)
    if (value !== origin + pathname || !origin.startsWith("https://") ||
        !/^\/(?:[A-Za-z0-9_-]+\/)*$/.test(pathname) || hostname.length > 253 ||
        !/^[a-z]/.test(hostname.split(".").at(-1)!) || !hostname.includes(".") ||
        hostname.split(".").some(p => !/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(p)) ||
        /\.(?:local|localhost|internal|lan|home\.arpa)$/.test(hostname) ||
        (app && hostname === location.hostname)) return null
    return value
  } catch { return null }
}

function validate(sources: Entry[], base: unknown, classic: unknown, faucet: unknown): Directory {
  if (sources.length < 1 || sources.length > (app ? 12 : 4) || sources[0].id !== "default" ||
      sources.some(s => !validId.test(s.id)) || new Set(sources.map(s => s.id)).size !== sources.length)
    throw new ReadError("INVALID_DIRECTORY")
  const publicBase = publicMount(base)
  const origin = app ? (classic === true && publicBase ? new URL(publicBase).origin : null)
    : classic === location.origin ? location.origin : null
  return {sources, publicBase, classic: origin, faucet: !!origin && faucet === true && identity.bundle_id === "usdb-testnet-v1"}
}

const sitePrefix = (id: string) => id === "default" ? "" : "/sources/" + id
function readSiteConfig() {
  // Only deployment metadata can opt the website into additional same-origin routes.
  const meta = (key: string) => document.head.querySelector<HTMLMetaElement>(`meta[name="usdb-${key}"]`)?.content
  const mirrors = meta("mirrors")
  const ids = ["default", ...(mirrors ? mirrors.split(",") : [])]
  try {
    return validate(ids.map(id => ({id, origin: location.origin + sitePrefix(id)})), meta("public-base"),
      meta("classic"), meta("faucet") === "enabled")
  } catch { return null }
}

const site = app ? null : readSiteConfig()
function siteDirectory() {
  if (!site) throw new ReadError("INVALID_DIRECTORY")
  return site
}

const workerPrefix = "/client/v1/" + identity.bundle_id + "/"
export function sourcePath(path: string, id: string) {
  if (!validId.test(id)) throw new ReadError("SOURCE_UNKNOWN")
  if (app) {
    if (!path.startsWith(workerPrefix)) throw new ReadError("INVALID_QUERY")
    return id === "default" ? path : workerPrefix + "sources/" + id + "/" + path.slice(workerPrefix.length)
  }
  selected(siteDirectory(), id)
  return sitePrefix(id) + path
}

function selected(directory: Directory, id: string) {
  const source = directory.sources.find(entry => entry.id === id)
  if (!source) throw new ReadError("SOURCE_UNKNOWN")
  return source
}

// Session metadata is display-only. All reads go through the same-origin Worker.
export function validSource(value: unknown) {
  if (typeof value !== "string" || value.length > 512) return false
  try {
    const url = new URL(value)
    const host = url.hostname
    const port = url.protocol === "https:" ? ":443" : ":80"
    if (url.port === "0" || (value !== url.origin && (url.port || value !== url.origin + port))) return false
    if (url.protocol === "https:") return true
    if (url.protocol !== "http:") return false
    const ipv4 = /^(?:\d{1,3}\.){3}\d{1,3}$/.test(host)
    return (ipv4 && /^(?:10|127|192\.168|172\.(?:1[6-9]|2\d|3[01]))\./.test(host)) ||
      host === "[::1]" || /^\[f[cd][0-9a-f]{2}:/.test(host)
  } catch { return false }
}

export function session(raw: unknown, id: string) {
  if (!app) {
    const directory = siteDirectory()
    return {directory, source: selected(directory, id).origin, expires: 0}
  }
  const data = raw as Record<string, unknown> | undefined
  if (data?.network !== identity.bundle_id || !Number.isSafeInteger(data.expires_at))
    throw new ReadError("NETWORK_MISMATCH")
  if (!Array.isArray(data.sources) || data.sources.some(item =>
      typeof item?.id !== "string" || !validSource(item.origin) ||
      (item.label !== undefined && (!/^user-[a-f0-9]{24}$/.test(item.id) ||
        typeof item.label !== "string" || !item.label.trim() || Array.from(item.label).length > 32))))
    throw new ReadError("INVALID_DIRECTORY")
  const directory = validate(data.sources, data.public_base, data.classic, data.faucet)
  const {source_revision: revision, source_csrf: csrf, preferred, source_error: error} = data
  if (typeof revision !== "number" || !Number.isSafeInteger(revision) || revision < 0 ||
      typeof csrf !== "string" || !/^[a-f0-9]{64}$/.test(csrf) ||
      (error != null && typeof error !== "string") ||
      !(preferred === null && error || typeof preferred === "string" && validId.test(preferred)))
    throw new ReadError("INVALID_DIRECTORY")
  directory.settings = {revision, csrf, preferred, error: error ?? undefined}
  const source = selected(directory, id).origin
  if (data.source_id !== id || data.source !== source) throw new ReadError("SOURCE_UNKNOWN")
  return {directory, source, expires: Number(data.expires_at) * 1000}
}
