import {app, identity, ReadError, type ReadScope} from "./networks"
import {bitcoinRef, check, decimal, digest, get, height, object, text, timestamp, type RecordData} from "./read-common"
import type {Overview} from "./read"

export const genesis = "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f"
const maxSats = 21000000n * 100000000n
const steps = {stats: "btc-stats", status: "btc-status", blocks: "btc-blocks", block: "btc-block", transactions: "btc-tx"}

export function uint(value: unknown, min = 0, max = 0xffffffff) {
  check(typeof value === "number" && Number.isInteger(value) && value >= min && value <= max)
  return value
}

export function sats(value: unknown) {
  check(typeof value === "string" && BigInt(decimal(value)) <= maxSats)
  return value
}

// The website contacts the Gateway directly. Apply the same checks as the Worker
// before rendering identifiers or constructing links from either response.
async function fetchCore(op: keyof typeof steps, view: Overview, scope: ReadScope,
  cursor = "", ref = "", block = "") {
  const params = new URLSearchParams()
  if (app && ref) params.set("ref", ref)
  if (block) params.set("block", block)
  if (cursor) params.set("cursor", cursor)
  const path = app ? `/client/v1/${identity.bundle_id}/${steps[op]}` :
    "/api/usdb/v1/bitcoin/" + op + (ref ? "/" + ref : "")
  const data = await get(path + (params.size ? "?" + params : ""), scope)
  check(data.schema_version === "usdb-explorer-public:v1" && data.bitcoin_version === 1, "UNSUPPORTED_VERSION")
  check(data.network === identity.btc_network && data.network === "btc-mainnet" && data.genesis === genesis,
    "BITCOIN_NETWORK_MISMATCH")
  const raw = object(data.tip)
  const tip = {n: uint(raw.height, 1), hash: text(raw.hash, digest)}
  check(tip.hash !== genesis)
  matchAnchor(view, tip.n, tip.hash)
  return {data, tip, updated: timestamp(data.updated_at)}
}

function compatible(a: Tip, b: Tip) {
  check((a.n === b.n) === (a.hash === b.hash), "CHAIN_CONFLICT")
}

export function matchAnchor({anchors}: Overview, n: number, hash: string) {
  if (anchors?.tip) compatible({n, hash}, {n: Number(anchors.tip.n), hash: anchors.tip.hash})
  if (anchors?.latest && anchors.btcHash) compatible({n, hash}, {n: Number(anchors.latest.btc), hash: anchors.btcHash})
}

type Tip = {n: number, hash: string}
function header(raw: unknown, tip: Tip, view: Overview) {
  const h = object(raw), n = uint(h.height), hash = text(h.hash, digest)
  const previous = n ? text(h.previousblockhash, digest) : undefined
  check(n ? hash !== genesis && previous !== hash && (n !== 1 || previous === genesis) :
    hash === genesis && !("previousblockhash" in h), "BITCOIN_NETWORK_MISMATCH")
  const confirmations = uint(h.confirmations, 1)
  check(confirmations === tip.n - n + 1 && (n !== tip.n || hash === tip.hash), "STATE_CHANGED")
  compatible({n, hash}, tip)
  matchAnchor(view, n, hash)
  if (previous) matchAnchor(view, n - 1, previous)
  return {n, hash, previous, confirmations, count: uint(h.nTx, 1, 100000),
    time: new Date(uint(h.time, 1) * 1000).toISOString()}
}

function nextPage(data: RecordData, expected?: string) {
  check(data.next_cursor === expected)
  return expected
}

async function status(view: Overview, scope: ReadScope) {
  const {data, tip, updated} = await fetchCore("status", view, scope)
  check(typeof data.pruned === "boolean" && (data.pruned || data.prune_height === null))
  const oldest = data.pruned ? uint(data.prune_height, 0, tip.n) : null
  const index = text(data.txindex, /^(ready|disabled|syncing|unavailable)$/)
  nextPage(data)
  return {tip, updated, oldest, index}
}

async function timeline(cursor: string, view: Overview, scope: ReadScope) {
  const {data, tip, updated} = await fetchCore("blocks", view, scope, cursor)
  const [hash, first, skip] = cursor ? cursor.split(".") : [tip.hash, String(tip.n), "0"]
  const offset = Number(skip), start = Number(first) - offset
  check(Number(first) <= tip.n && (Number(first) !== tip.n || hash === tip.hash), "STATE_CHANGED")
  matchAnchor(view, Number(first), hash)
  check(Array.isArray(data.items) && data.items.length === Math.min(10, start + 1))
  const items = data.items.map(raw => header(raw, tip, view))
  items.forEach((row, i) => check(row.n === start - i && (!i || items[i-1].previous === row.hash), "STATE_CHANGED"))
  check(new Set(items.map(row => row.hash)).size === items.length)
  return {tip, updated, items, next: nextPage(data, start >= 10 ? `${hash}.${first}.${offset + 10}` : undefined)}
}

// Core may still be synchronizing while the independent USDB anchor index is healthy.
async function optional<T>(task: Promise<T>) {
  try {
    return {value: await task}
  } catch (error) {
    if (!(error instanceof ReadError) || !["BITCOIN_NOT_READY", "BITCOIN_UNAVAILABLE", "BITCOIN_DISABLED",
      "SOURCE_UNAVAILABLE", "BUSY", "RATE_LIMITED"].includes(error.message)) throw error
    return {issue: error.message}
  }
}

async function overview(cursor: string, view: Overview, scope: ReadScope) {
  if (cursor) {
    const [hash, first, skip, ...extra] = cursor.split(".")
    check(!extra.length && digest.test(hash) && height(first) && Number(first) <= 0xffffffff &&
      height(skip) && Number(skip) > 0 && Number(skip) <= Number(first) && Number(skip) % 10 === 0, "INVALID_QUERY")
  }
  const [node, blocks] = await Promise.all([optional(status(view, scope)), optional(timeline(cursor, view, scope))])
  const tip = node.value?.tip, list = blocks.value
  if (tip && list) {
    compatible(tip, list.tip)
    for (const item of list.items) {
      compatible(item, tip)
      if (item.n === tip.n + 1) check(item.previous === tip.hash, "CHAIN_CONFLICT")
    }
  }
  const head = node.value && (!list || node.value.tip.n > list.tip.n) ? node.value : list
  return {kind: "overview" as const, tip: head?.tip, updated: head?.updated,
    node: node.value, list, issue: node.issue ?? blocks.issue}
}

async function statistics(view: Overview, scope: ReadScope) {
  check(view.bitcoinStats, "BITCOIN_STATS_DISABLED")
  const {data, tip, updated} = await fetchCore("stats", view, scope)
  check(data.bitcoin_stats_version === 1, "UNSUPPORTED_VERSION")
  nextPage(data)
  const pool = object(data.mempool), mining = object(data.mining)
  const status = text(pool.status, /^(ready|loading|unavailable)$/)
  let mempool
  if (status === "ready") {
    const count = uint(pool.transactions), size = uint(pool.vbytes, count, Number.MAX_SAFE_INTEGER)
    const total = sats(pool.total_fee_sats), minimum = sats(pool.min_sat_kvb)
    check(count || (size === 0 && total === "0"))
    mempool = {count, size, total, minimum}
  } else {
    check(["transactions", "vbytes", "total_fee_sats", "min_sat_kvb"].every(key => !(key in pool)))
  }
  const targets = [2, 6, 12]
  check(Array.isArray(data.fees) && data.fees.length === targets.length)
  const fees = data.fees.map((item, i) => {
    const row = object(item), target = targets[i]
    check(row.target === target)
    if (!("sat_kvb" in row || "blocks" in row)) return {target}
    return {target, blocks: uint(row.blocks, 2, 1008), rate: sats(row.sat_kvb)}
  })
  const window = Math.min(tip.n, 120)
  check(mining.window === window)
  const difficulty = mining.difficulty === undefined ? undefined :
    text(mining.difficulty, /^[1-9][0-9]{0,31}(?:\.[0-9]{1,3})?$/)
  const hashes = mining.hashes_per_second === undefined ? undefined :
    text(mining.hashes_per_second, /^[1-9][0-9]{0,31}$/)
  // Compare server timestamps so a device clock does not change sample validity.
  const skew = Date.parse(view.updated) - Date.parse(updated)
  return {kind: "stats" as const, updated, tip, status, mempool, fees, window, difficulty, hashes,
    stale: Math.abs(skew) > 120000}
}

function output(row: RecordData) {
  const address = row.address === undefined ? undefined :
    text(row.address, /^(?:[13][1-9A-HJ-NP-Za-km-z]{24,34}|bc1[0-9a-z]{8,87})$/)
  return {address, value: sats(row.value_sats), type: text(row.type, /^[a-z][a-z0-9_]{0,39}$/)}
}

function slice(raw: unknown, count: number, offset: number) {
  check(Array.isArray(raw) && raw.length === Math.max(0, Math.min(25, count - offset)))
  return raw.map((item, i) => {
    const row = object(item)
    check(uint(row.index) === offset + i)
    return {row, index: offset + i}
  })
}

function transaction(data: RecordData, id: string, offset: number, weight: number) {
  const inputCount = uint(data.input_count, 1, 100000), outputCount = uint(data.output_count, 1, 100000)
  const total = Math.max(inputCount, outputCount), coinbase = data.coinbase, vsize = uint(data.vsize)
  check(data.txid === id && typeof coinbase === "boolean" && offset < total && vsize === Math.ceil(weight / 4))
  check(!coinbase || inputCount === 1 && !("fee_sats" in data))
  const inputs = slice(data.inputs, inputCount, offset).map(({row, index}) => {
    if (coinbase) {
      check(row.coinbase === true && !("txid" in row || "vout" in row || "prevout" in row))
      return {index}
    }
    check(!("coinbase" in row))
    return {index, id: text(row.txid, digest), vout: uint(row.vout),
      prevout: row.prevout === undefined ? undefined : output(object(row.prevout))}
  })
  const outputs = slice(data.outputs, outputCount, offset).map(({row, index}) => ({index, ...output(row)}))
  const amount = sats(data.output_sats), fee = data.fee_sats === undefined ? undefined : sats(data.fee_sats)
  const partial = outputs.reduce((sum, item) => sum + BigInt(item.value), 0n)
  check(partial <= BigInt(amount) && (offset || outputCount > 25 || partial === BigInt(amount)))
  const known = !coinbase && inputs.every(item => item.prevout)
  const spent = inputs.reduce((sum, item) => sum + BigInt(item.prevout?.value ?? "0"), 0n)
  check(spent <= maxSats && (fee === undefined || known && BigInt(amount) + BigInt(fee) <= maxSats))
  if (!offset && inputCount <= 25 && known) check(fee !== undefined && BigInt(amount) + BigInt(fee) === spent)
  return {id, inputs, inputCount, outputs, outputCount, total, fee, amount, coinbase, vsize}
}

export async function readBitcoin(path: string, page: string, view: Overview, scope: ReadScope) {
  check(!page || /^cursor=[0-9a-f.]{1,150}$/.test(page), "INVALID_QUERY")
  const cursor = page.slice(7)
  if (path === "bitcoin") return overview(cursor, view, scope)
  if (path === "bitcoin/stats") {
    check(!page, "INVALID_QUERY")
    return statistics(view, scope)
  }
  const [, kind, ref, block, ...extra] = path.split("/")
  check(ref && !extra.length && (kind === "tx" ? block === undefined || digest.test(block) : block === undefined),
    "INVALID_QUERY")
  if (kind === "search") {
    check(digest.test(ref) && !cursor, "INVALID_QUERY")
    return {kind, ref} as const
  }
  check(kind === "block" ? bitcoinRef(ref) : kind === "tx" && digest.test(ref), "INVALID_QUERY")
  const pin = kind === "block" ? ref : block + "." + ref
  const offset = cursor ? Number(cursor.split(".").at(-1)) : 0
  if (cursor) check(digest.test(ref) && (kind === "block" || block) && cursor === pin + "." + offset &&
    offset > 0 && offset < 100000 && offset % 25 === 0, "INVALID_QUERY")
  const result = await fetchCore(kind === "block" ? "block" : "transactions", view, scope, cursor, ref, block)
    .catch(error => {
      if (kind === "tx" && !block && error instanceof ReadError && error.message === "BITCOIN_UNCONFIRMED")
        return null
      throw error
    })
  if (!result) return {kind: "pending" as const, id: ref, updated: view.updated}
  const {data, tip, updated} = result
  const h = header(data.header, tip, view)
  const size = uint(data.size, 1), weight = uint(data.weight, size, Math.min(4000000, size * 4))
  check(uint(data.offset) === offset)
  const info = {header: h, offset, size, weight, updated}
  if (kind === "block") {
    check(ref === String(h.n) || ref === h.hash, "STATE_CHANGED")
    check(Array.isArray(data.txids) && data.txids.length > 0 && data.txids.length === Math.min(25, h.count - offset))
    const ids = data.txids.map(id => text(id, digest))
    check(new Set(ids).size === ids.length)
    const fee = data.total_fee_sats === undefined ? undefined : sats(data.total_fee_sats)
    return {kind, ...info, ids, fee, next: nextPage(data, offset + 25 < h.count ? h.hash + "." + (offset + 25) : undefined)} as const
  }
  check(!block || block === h.hash, "STATE_CHANGED")
  const tx = transaction(data, ref, offset, weight)
  return {kind: "tx", ...info, ...tx, next: nextPage(data, offset + 25 < tx.total ?
    `${h.hash}.${ref}.${offset + 25}` : undefined)} as const
}

export type CorePage = Awaited<ReturnType<typeof readBitcoin>>
export function corePath(page: CorePage) {
  if (page.kind === "block") return "bitcoin/block/" + page.header.hash
  if (page.kind === "tx") return "bitcoin/tx/" + page.id + "/" + page.header.hash
}
