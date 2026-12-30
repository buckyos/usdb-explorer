import catalog from "../../explorer/networks/usdb-testnet-v1.json"

export const app = import.meta.env.MODE === "buckyos"
export const identity = {
  bundle_id: catalog.bundle_id,
  chain_id: String(catalog.chain_id),
  chain_id_hex: "0x" + catalog.chain_id.toString(16),
  genesis_hash: catalog.genesis_block_hash,
  btc_network: catalog.btc_network_id,
  btc_index_origin_height: catalog.btc_index_origin_height,
}

export class ReadError extends Error {}
type RecordData = Record<string, unknown>
type Operation = "overview" | "blocks" | "transactions" | "block" | "transaction" | "address"
export const hash = /^0x[0-9a-f]{64}$/
export const address = /^0x[0-9a-f]{40}$/i
export const height = (s: string) => /^(0|[1-9]\d{0,19})$/.test(s) && BigInt(s) < 2n ** 64n

function check(valid: unknown, code = "INVALID_RESPONSE"): asserts valid {
  if (!valid) throw new ReadError(code)
}

function object(value: unknown): RecordData {
  check(value && typeof value === "object" && !Array.isArray(value))
  return value as RecordData
}

function text(value: unknown, pattern: RegExp) {
  check(typeof value === "string" && pattern.test(value))
  return value
}

function decimal(value: unknown, bits = 64) {
  check(typeof value === "string" || Number.isSafeInteger(value))
  const n = text(String(value), /^(0|[1-9]\d{0,77})$/)
  check(BigInt(n) < 2n ** BigInt(bits))
  return n
}

function timestamp(value: unknown) {
  const time = text(value, /^\d{4}-\d\d-\d\dT[0-9:.]+Z$/)
  check(Number.isFinite(Date.parse(time)))
  return time
}

async function get(url: string, signal: AbortSignal) {
  let response: Response
  try {
    response = await fetch(url, {
      cache: "no-store", redirect: "error", credentials: app ? "same-origin" : "omit",
      signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
    })
  } catch {
    throw new ReadError("SOURCE_UNAVAILABLE")
  }
  if (!response.ok) {
    const codes: Record<number, string> = {401:"LOGIN_REQUIRED", 403:"OWNER_REQUIRED", 404:"NOT_FOUND", 429:"RATE_LIMITED"}
    const code = codes[response.status]
    if (code) throw new ReadError(code)
    const error = await response.json().catch(() => null)
    throw new ReadError(typeof error?.error?.code === "string" ? error.error.code : "SOURCE_UNAVAILABLE")
  }
  check(response.headers.get("Content-Type")?.includes("application/json"))
  const raw = await response.text()
  check(raw.length <= 8 * 1024 * 1024)
  // Keep integer tokens lossless on browsers with JSON parse source context.
  // Reject unsafe numeric values on older engines instead of rounding an amount.
  return object(JSON.parse(raw, (_key: string, value: unknown, context?: {source?: string}) => {
    if (typeof value === "number" && !Number.isSafeInteger(value) && context?.source) return context.source
    return value
  }))
}

export async function session(signal: AbortSignal) {
  if (!app) return {source: location.origin, expires: 0}
  const data = await get("/client/v1/session", signal)
  check(data.network === identity.bundle_id && Number.isSafeInteger(data.expires_at), "NETWORK_MISMATCH")
  return {source: text(data.source, /^https:\/\/[a-z0-9.-]+(:[0-9]+)?$/), expires: Number(data.expires_at) * 1000}
}

function read(operation: Operation, signal: AbortSignal, id = "") {
  const params = {block: "ref", transaction: "hash", address: "address"}
  const ids = {block: height(id) || hash.test(id), transaction: hash.test(id), address: address.test(id)}
  const detail = operation === "block" || operation === "transaction" || operation === "address"
  if (detail) check(ids[operation], "INVALID_QUERY")
  const query = detail ? "?" + params[operation] + "=" + id : ""
  if (app) return get(`/client/v1/${identity.bundle_id}/${operation}${query}`, signal)
  const paths = {
    overview: "/api/usdb/v1/overview", blocks: "/api/v2/blocks?type=block",
    transactions: "/api/v2/transactions?filter=validated", block: "/api/v2/blocks/" + id,
    transaction: "/api/v2/transactions/" + id, address: "/api/v2/addresses/" + id,
  }
  return get(paths[operation], signal)
}

export async function overview(signal: AbortSignal) {
  const data = await read("overview", signal)
  check(data.schema_version === "usdb-explorer-public:v1", "UNSUPPORTED_VERSION")
  const network = object(data.network)
  check(Object.entries(identity).every(([key, expected]) => network[key] === expected), "NETWORK_MISMATCH")
  const chain = object(data.chain), explorer = object(data.explorer), btc = object(data.indexer)
  const head = decimal(chain.height), headHash = text(chain.hash, hash)
  check(typeof chain.height === "string" && typeof chain.timestamp === "string")
  const status = text(explorer.status, /^(ready|empty|unavailable)$/)
  const indexed = status === "ready" ? decimal(explorer.height) : null
  const indexedHash = indexed ? text(explorer.hash, hash) : null
  if (indexed !== null) {
    check(typeof explorer.height === "string")
    check(head !== indexed || headHash === indexedHash, "CHAIN_CONFLICT")
    check(BigInt(indexed) <= BigInt(head), "RECHECK_HEAD")
  }
  const state = text(btc.status, /^(ready|syncing|unavailable)$/)
  let stable = null
  if (state !== "unavailable") {
    check(typeof btc.query_ready === "boolean" && typeof btc.consensus_ready === "boolean")
    for (const h of [btc.btc_height, btc.btc_stable_height])
      check(h === null || (typeof h === "number" && Number.isInteger(h) && h >= 0 && h < 2**32))
    if (state === "ready") check(btc.query_ready && btc.consensus_ready && btc.btc_height !== null)
    if (btc.btc_stable_height !== null) stable = decimal(btc.btc_stable_height, 32)
  }
  return {head, headHash, time: decimal(chain.timestamp), status, indexed, indexedHash,
    stable, state, updated: timestamp(data.updated_at)}
}
export type Overview = Awaited<ReturnType<typeof overview>>

function party(value: unknown) {
  return value == null ? null : text(object(value).hash, address)
}

function block(row: RecordData, view: Overview) {
  const id = text(row.hash, hash), n = decimal(row.height)
  check(n !== view.indexed || id === view.indexedHash, "CHAIN_CONFLICT")
  return {kind: "block" as const, id, height: n, miner: party(row.miner),
    count: decimal(row.transactions_count), time: timestamp(row.timestamp)}
}

function transaction(row: RecordData) {
  const fee = row.fee == null ? null : object(row.fee)
  return {kind: "tx" as const, id: text(row.hash, hash), block: decimal(row.block_number ?? row.block),
    from: party(row.from), to: party(row.to), amount: decimal(row.value, 256),
    fee: fee?.type === "actual" ? decimal(fee.value, 256) : null,
    status: row.status === "ok" ? "执行成功" : row.status === "error" ? "执行失败" : "执行结果未知",
    time: timestamp(row.timestamp)}
}

export type Block = ReturnType<typeof block>
export type Tx = ReturnType<typeof transaction>
export type Detail = Block | Tx | {kind: "address", id: string, balance: string | null}

async function detail(kind: "block" | "transaction" | "address", id: string, view: Overview, signal: AbortSignal) {
  const row = await read(kind, signal, id)
  if (kind === "block") {
    const b = block(row, view)
    check(id === b.id || id === b.height)
    return b
  }
  check(typeof row.hash === "string" && row.hash.toLowerCase() === id.toLowerCase())
  if (kind === "transaction") return transaction(row)
  return {kind: "address" as const, id: text(row.hash, address),
    balance: row.coin_balance == null ? null : decimal(row.coin_balance, 256)}
}

export type Page = {blocks?: Block[], txs?: Tx[], details?: Detail[], partial?: boolean}

export async function load(route: string, view: Overview, signal: AbortSignal): Promise<Page> {
  if (route === "" || route === "blocks" || route === "transactions") {
    if (view.indexed == null) return {}
    const [blocks, txs] = await Promise.all(["blocks", "transactions"].map(async key => {
      if (route && key !== route) return []
      try {
        const {items} = await read(key === "blocks" ? "blocks" : "transactions", signal)
        check(Array.isArray(items) && items.length <= 100)
        return items.map(object)
      } catch (error) {
        if (error instanceof ReadError && error.message === "SOURCE_UNAVAILABLE") return undefined
        throw error
      }
    }))
    return {blocks: blocks?.map(row => block(row, view)), txs: txs?.map(transaction)}
  }
  check(view.indexed != null, "INDEX_UNAVAILABLE")
  const [kind, id, ...extra] = route.split("/")
  check(id && !extra.length, "INVALID_QUERY")
  if (kind === "search" && hash.test(id)) {
    const results = await Promise.allSettled([detail("block", id, view, signal), detail("transaction", id, view, signal)])
    const details: Detail[] = []
    let partial = false
    for (const result of results) {
      if (result.status === "fulfilled") details.push(result.value)
      else if (result.reason?.message !== "NOT_FOUND") {
        if (!["SOURCE_UNAVAILABLE", "RATE_LIMITED"].includes(result.reason?.message)) throw result.reason
        partial = true
      }
    }
    check(details.length, partial ? "SOURCE_UNAVAILABLE" : "NOT_FOUND")
    return {details, partial}
  }
  check(kind === "block" || kind === "transaction" || kind === "address", "INVALID_QUERY")
  return {details: [await detail(kind, id, view, signal)]}
}
