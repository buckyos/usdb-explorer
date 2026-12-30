import {app, identity, registry, session, sourcePath, ReadError, type ReadScope} from "./networks"
export {app, identity, ReadError} from "./networks"

type RecordData = Record<string, unknown>
type Operation = Listing | "pass" | "economics" | "overview" | "block" | "transaction" | "address"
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

async function request(url: string, signal: AbortSignal) {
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
    if (code && response.status !== 404) throw new ReadError(code)
    const error = await response.json().catch(() => null)
    if (response.status === 404 && !["ANCHOR_NOT_FOUND", "SOURCE_UNKNOWN"].includes(error?.error?.code))
      throw new ReadError("NOT_FOUND")
    throw new ReadError(typeof error?.error?.code === "string" ? error.error.code : "SOURCE_UNAVAILABLE")
  }
  check(response.headers.get("Content-Type")?.includes("application/json"))
  const raw = await response.text().catch(() => { throw new ReadError("SOURCE_UNAVAILABLE") })
  check(raw.length <= 8 * 1024 * 1024)
  // Keep integer tokens lossless on browsers with JSON parse source context.
  // Reject unsafe numeric values on older engines instead of rounding an amount.
  try {
    return object(JSON.parse(raw, (_key: string, value: unknown, context?: {source?: string}) => {
      if (typeof value === "number" && !Number.isSafeInteger(value) && context?.source) return context.source
      return value
    }))
  } catch {
    throw new ReadError("INVALID_RESPONSE")
  }
}

export async function readDirectory(signal: AbortSignal) {
  return session(app ? await request("/client/v1/session", signal) : null, "default")
}

function get(path: string, scope: ReadScope) {
  return request(sourcePath(path, scope.sourceId), scope.signal)
}

type CallListing = "internal-transactions" | "address-internal-transactions" | "transaction-internal-transactions"
type Listing = "blocks" | "transactions" | "block-transactions" | "address-transactions" | "accounts" | CallListing
type Selection = {height: string, state: string}
export const passId = (value: string) =>
  /^[0-9a-f]{64}i(0|[1-9]\d{0,9})$/.test(value) && BigInt(value.slice(65)) < 2n ** 32n
const digest = /^[0-9a-f]{64}$/
export const bitcoinRef = (ref: string) => digest.test(ref) || (height(ref) && BigInt(ref) < 2n ** 32n)
const callFields = ["block_number", "transaction_index", "index", "items_count"]
const cursorFields: Record<Listing, string[]> = {
  accounts: ["hash", "fetched_coin_balance", "transactions_count", "items_count"],
  "internal-transactions": callFields,
  "address-internal-transactions": callFields,
  "transaction-internal-transactions": callFields,
  blocks: ["block_number", "items_count"],
  transactions: ["block_number", "index", "items_count"],
  "block-transactions": ["block_number", "index", "items_count"],
  "address-transactions": ["block_number", "index", "items_count", "hash", "inserted_at", "value", "fee"],
}

function cursor(kind: Listing, input: unknown) {
  const fields = object(input)
  const keys = kind === "accounts" && !Object.hasOwn(fields, "transactions_count") ?
    ["hash", "fetched_coin_balance", "items_count"] : cursorFields[kind]
  check(Object.keys(fields).length === keys.length)
  const query = new URLSearchParams()
  for (const key of keys) {
    check(Object.hasOwn(fields, key))
    const value = fields[key]
    if (key === "hash") query.set(key, text(value, kind === "accounts" ? address : hash))
    else if (key === "transactions_count" && (value === null || value === "")) query.set(key, "")
    else if (key === "inserted_at") query.set(key, timestamp(text(value, /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z$/)))
    else if (kind === "address-transactions" && ["index", "block_number"].includes(key) &&
      (value === null || value === "")) query.set(key, "")
    else query.set(key, decimal(value, ["value", "fee", "fetched_coin_balance"].includes(key) ? 256 : 64))
  }
  check(query.get("items_count") !== "0")
  if (kind === "accounts" || kind === "address-internal-transactions") check(BigInt(query.get("items_count")!) <= 50n)
  return query.toString()
}

function read(operation: Operation, scope: ReadScope, id = "", page = "", pinned?: Selection) {
  const paths = {
    accounts: "/api/v2/addresses/",
    "internal-transactions": "/api/v2/internal-transactions",
    "transaction-internal-transactions": "/api/v2/transactions/" + id + "/internal-transactions",
    "address-internal-transactions": "/api/v2/addresses/" + id + "/internal-transactions",
    overview: "/api/usdb/v1/overview", blocks: "/api/v2/blocks",
    transactions: "/api/v2/transactions", block: "/api/v2/blocks/" + id,
    transaction: "/api/v2/transactions/" + id, address: "/api/v2/addresses/" + id,
    "block-transactions": "/api/v2/blocks/" + id + "/transactions",
    "address-transactions": "/api/v2/addresses/" + id + "/transactions",
    economics: "/api/usdb/v1/blocks/" + id + "/economics", pass: "/api/usdb/v1/passes/" + id,
  }
  const params = new URLSearchParams()
  if (["block", "block-transactions", "economics"].includes(operation)) {
    check(hash.test(id) || (operation === "block" && height(id)), "INVALID_QUERY")
    if (app) params.set("ref", id)
  } else if (operation === "transaction" || operation === "transaction-internal-transactions") {
    check(hash.test(id), "INVALID_QUERY")
    if (app) params.set("hash", id)
  } else if (operation === "address" || operation === "address-transactions" || operation === "address-internal-transactions") {
    check(address.test(id), "INVALID_QUERY")
    if (app) params.set("address", id)
  } else if (operation === "pass") {
    check(passId(id), "INVALID_QUERY")
    if (app) params.set("id", id)
    if (pinned) {
      params.set("height", decimal(pinned.height, 32))
      params.set("state", text(pinned.state, digest))
    }
  }
  if (!app && operation === "blocks") params.set("type", "block")
  if (!app && operation === "transactions") params.set("filter", "validated")
  if (page) {
    check(page.length <= 600 && Object.hasOwn(cursorFields, operation), "INVALID_QUERY")
    const input = new URLSearchParams(page)
    try {
      check(cursor(operation as Listing, Object.fromEntries(input)) === page, "INVALID_QUERY")
    } catch {
      throw new ReadError("INVALID_QUERY")
    }
    input.forEach((value, key) => params.set(key, value))
  }
  const path = app ? `/client/v1/${identity.bundle_id}/${operation}` : paths[operation]
  return get(path + (params.size ? "?" + params : ""), scope)
}

async function sampleOverview(scope: ReadScope) {
  const data = await read("overview", scope)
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
  }
  const state = text(btc.status, /^(ready|syncing|unavailable)$/)
  let stable = null, committed = null
  if (state !== "unavailable") {
    check(typeof btc.query_ready === "boolean" && typeof btc.consensus_ready === "boolean")
    for (const h of [btc.btc_height, btc.btc_stable_height])
      check(h === null || (typeof h === "number" && Number.isInteger(h) && h >= 0 && h < 2**32))
    if (state === "ready") check(btc.query_ready && btc.consensus_ready && btc.btc_height !== null)
    if (btc.btc_stable_height !== null) stable = decimal(btc.btc_stable_height, 32)
    if (btc.btc_height !== null) committed = decimal(btc.btc_height, 32)
  }
  return {auth: session(data.client_session, scope.sourceId), head, headHash, time: decimal(chain.timestamp), status, indexed, indexedHash,
    bitcoinAvailable: data.bitcoin_version === 1, stable, committed, state, updated: timestamp(data.updated_at), anchors: summary(data.anchors, head, headHash)}
}
export type Overview = Awaited<ReturnType<typeof sampleOverview>>

// The gateway samples RPC before the index. A new block can appear between reads.
async function recheck(scope: ReadScope, previous?: Overview) {
  const fresh = await sampleOverview(scope)
  if (previous) {
    check(fresh.auth.source === previous.auth.source, "SOURCE_UNKNOWN")
    checkBlockHash(previous.head, previous.headHash, fresh)
    if (previous.indexed !== null) checkBlockHash(previous.indexed, previous.indexedHash!, fresh)
  }
  check(fresh.indexed === null || BigInt(fresh.indexed) <= BigInt(fresh.head), "RECHECK_HEAD")
  return fresh
}

type Sample = {view: Overview, rechecked: boolean}

export async function overview(scope: ReadScope): Promise<Sample> {
  let view: Overview | undefined
  try {
    view = await sampleOverview(scope)
    if (view.indexed === null || BigInt(view.indexed) <= BigInt(view.head))
      return {view, rechecked: false}
  } catch (error) {
    // The Worker already rejects inverted checkpoints without exposing the sample.
    if (codeOf(error) !== "RECHECK_HEAD" || scope.signal.aborted) throw error
  }
  return {view: await recheck(scope, view), rechecked: true}
}

function party(value: unknown) {
  return value == null ? null : text(object(value).hash, address)
}

const optional = (value: unknown, bits = 64) => value == null ? null : decimal(value, bits)
const gas = (row: RecordData) => ({used: optional(row.gas_used), limit: optional(row.gas_limit)})

function checkBlockHash(n: string, id: string, view: Overview) {
  check(n !== view.indexed || id === view.indexedHash, "CHAIN_CONFLICT")
  check(n !== view.head || id === view.headHash, "CHAIN_CONFLICT")
}

function block(row: RecordData, view: Overview) {
  const id = text(row.hash, hash), n = decimal(row.height)
  check(n !== "0" || id === identity.genesis_hash, "NETWORK_MISMATCH")
  checkBlockHash(n, id, view)
  return {kind: "block" as const, id, height: n, miner: party(row.miner), ...gas(row),
    parent: row.parent_hash == null ? null : text(row.parent_hash, hash),
    count: decimal(row.transactions_count), time: timestamp(row.timestamp)}
}

function transaction(row: RecordData) {
  const fee = row.fee == null ? null : object(row.fee)
  const n = optional(row.block_number ?? row.block)
  check(n !== null || (row.block_number === null && row.status == null && row.timestamp == null))
  return {kind: "tx" as const, id: text(row.hash, hash), block: n,
    blockHash: row.block_hash == null ? null : text(row.block_hash, hash),
    from: party(row.from), to: party(row.to), created: party(row.created_contract), amount: decimal(row.value, 256),
    fee: fee?.type === "actual" ? decimal(fee.value, 256) : null,
    nonce: optional(row.nonce), position: optional(row.position), price: optional(row.gas_price, 256), ...gas(row),
    input: row.raw_input == null ? null : text(row.raw_input, /^0x(?:[a-fA-F0-9]{2})*$/),
    status: n === null ? "待打包" : row.status === "ok" ? "执行成功" : row.status === "error" ? "执行失败" : "执行结果未知",
    time: n === null ? null : timestamp(row.timestamp)}
}

export type Block = ReturnType<typeof block>
export type Tx = ReturnType<typeof transaction>
export type Detail = Block | Tx | {kind: "address", id: string, balance: string | null}

async function detail(kind: "block" | "transaction" | "address", id: string, view: Overview, scope: ReadScope) {
  const row = await read(kind, scope, id)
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

function stateRef(row: RecordData) {
  check(row.activation_registry_id === registry, "NETWORK_MISMATCH")
  check(typeof row.btc_height === "number" && row.btc_height >= identity.btc_index_origin_height)
  return {height: decimal(row.btc_height, 32), snapshot: text(row.snapshot_id, digest),
    state: text(row.system_state_id, digest), registry}
}

const btcAddress = (value: unknown) => value == null ? null : text(value, /^[a-zA-Z0-9]{1,128}$/)
function inscriptionId(value: unknown) {
  check(typeof value === "string" && passId(value))
  return value
}

function profile(row: RecordData, candidate = false) {
  const kind = text(row.pass_kind, /^(standard|collab)$/), status = text(row.state, /^(active|dormant|consumed|burned|invalid)$/)
  check(!candidate || (kind === "standard" && status === "active"))
  let stats
  if (candidate || ["raw_energy", "collab_contribution", "level", "difficulty_factor_bps", "collab_breakdown_count"].some(k => k in row)) {
    const level = row.level, bps = row.difficulty_factor_bps, count = row.collab_breakdown_count
    check(typeof level === "number" && typeof bps === "number" && typeof count === "number" && bps <= 10000)
    stats = {level: decimal(level, 8), bps: decimal(bps, 32), count: decimal(count, 53),
      raw: decimal(row.raw_energy, 128), contribution: decimal(row.collab_contribution, 128)}
  }
  return {id: inscriptionId(row.pass_id), kind, status, stats, energy: decimal(row.effective_energy, 128),
    owner: btcAddress(row.owner_btc_addr), reward: row.usdb_main == null ? null : text(row.usdb_main, address)}
}

type Snapshot = ReturnType<typeof stateRef> & {btcHash: string}
export const snapshotPath = (ref: Snapshot) => [ref.height, ref.state, ref.snapshot, ref.btcHash].join("/")
function pinned(parts: string[]): Snapshot {
  const [n, state, snapshot, btcHash] = parts
  check(parts.length === 4 && height(n) && bitcoinRef(n) && Number(n) >= identity.btc_index_origin_height &&
    [state, snapshot, btcHash].every(id => digest.test(id)), "INVALID_QUERY")
  return {height: n, state, snapshot, btcHash, registry}
}

function passState(data: RecordData, expected?: ReturnType<typeof stateRef> & {btcHash?: string}) {
  check(data.schema_version === "usdb-explorer-public:v1", "UNSUPPORTED_VERSION")
  const external = object(data.external_state), ref = stateRef(external)
  const btcHash = text(external.stable_block_hash, digest)
  check(!expected || (expected.snapshot === ref.snapshot && expected.state === ref.state &&
    expected.height === ref.height && (!expected.btcHash || expected.btcHash === btcHash)), "STATE_CHANGED")
  return {...ref, btcHash}
}

async function minerPass(id: string, scope: ReadScope, expected?: ReturnType<typeof stateRef> & {btcHash?: string}) {
  const data = await read("pass", scope, id, "", expected)
  const ref = passState(data, expected)
  const pass = profile(object(data.pass)), inscription = object(data.inscription)
  check(pass.id === id && inscription.inscription_id === id &&
    inscription.state === pass.status && inscription.pass_kind === pass.kind &&
    decimal(inscription.resolved_height, 32) === ref.height, "STATE_CHANGED")
  const minted = decimal(inscription.mint_block_height, 32), previous = inscription.prev ?? []
  check(BigInt(minted) <= BigInt(ref.height) && Array.isArray(previous) && previous.length <= 100)
  return {...ref, ...pass, minted, previous: previous.map(inscriptionId),
    leader: inscription.leader_pass_id == null ? null : inscriptionId(inscription.leader_pass_id),
    leaderAddress: btcAddress(inscription.leader_btc_addr)}
}

const cursorText = /^[!-~]{1,4096}$/
const encodeToken = (token: string) => "cursor=" + encodeURIComponent(token).replace(/[!'()*]/g,
  c => "%" + c.charCodeAt(0).toString(16).toUpperCase())

async function candidates(parts: string[], page: string, scope: ReadScope) {
  const expected = parts.length > 1 ? pinned(parts) : undefined
  const n = parts[0]
  check(!parts.length || (height(n) && bitcoinRef(n) && Number(n) >= identity.btc_index_origin_height), "INVALID_QUERY")
  let query = n ? "?height=" + n : ""
  if (expected) query += "&state=" + expected.state
  if (page) {
    const token = new URLSearchParams(page).get("cursor")
    check(expected && token && cursorText.test(token) && page === encodeToken(token) &&
      query.length + page.length <= 5000, "INVALID_QUERY")
    query += "&" + page
  }
  const url = app ? "/client/v1/" + identity.bundle_id + "/passes" : "/api/usdb/v1/passes"
  const data = await get(url + query, scope)
  const ref = passState(data, expected)
  check(!n || ref.height === n, "STATE_CHANGED")
  check(data.selection_rule === "uip-0006:effective-energy-desc-pass-id-asc:v1", "UNSUPPORTED_VERSION")
  const total = decimal(data.total)
  check(Array.isArray(data.items) && data.items.length <= 25 && BigInt(data.items.length) <= BigInt(total))
  const rows = data.items.map(row => profile(object(row), true))
  // Continuation metadata is local to this navigation. A shared link carries no trusted global rank.
  const previous = page && history.state?.continuation
  if (previous) {
    const first = rows[0]
    check(first && previous.total === total && (BigInt(decimal(previous.energy, 128)) > BigInt(first.energy) ||
      (previous.energy === first.energy && inscriptionId(previous.id) < first.id)), "STATE_CHANGED")
    if (previous.offset !== undefined) {
      const end = BigInt(decimal(previous.offset)) + BigInt(rows.length)
      check(data.next_cursor === null ? end === BigInt(total) : end < BigInt(total), "STATE_CHANGED")
    }
  }
  check(new Set(rows.map(row => row.id)).size === rows.length)
  rows.forEach((row, i) => {
    if (i) {
      const prev = rows[i - 1]
      check(BigInt(prev.energy) > BigInt(row.energy) || (prev.energy === row.energy && prev.id < row.id))
    }
  })
  const next = data.next_cursor === null ? undefined : encodeToken(text(data.next_cursor, cursorText))
  check(next ? rows.length > 0 && next !== page && BigInt(rows.length) < BigInt(total) &&
    next.length + ("?height=" + ref.height + "&state=" + ref.state).length <= 5000 :
    !!page || String(rows.length) === total)
  return {...ref, rows, total, next, updated: timestamp(data.updated_at)}
}
export type Candidates = Awaited<ReturnType<typeof candidates>>
export type MinerPass = Awaited<ReturnType<typeof minerPass>>

function feeBreakdown(report: RecordData, b: Block, emission: string, miner: string, dao: string) {
  const amounts = object(report.amounts)
  if (!("transactions" in report || "issued_before_atoms" in amounts || "issued_after_atoms" in amounts ||
    "miner" in report || "dividend" in report || "feeSplitPolicyVersion" in object(report.versions))) return null
  const version = object(report.versions).feeSplitPolicyVersion
  check(version === 0 || version === 1, "UNSUPPORTED_VERSION")
  const recipient = text(report.miner, address), dividend = text(report.dividend, address)
  check(!b.miner || b.miner.toLowerCase() === recipient.toLowerCase(), "CHAIN_CONFLICT")
  const before = decimal(amounts.issued_before_atoms, 256), after = decimal(amounts.issued_after_atoms, 256)
  check(BigInt(before) + BigInt(emission) === BigInt(after))
  check(Array.isArray(report.transactions) && report.transactions.length <= 2000 &&
    String(report.transactions.length) === b.count)
  let gas = 0n, minerSum = 0n, daoSum = 0n
  const rows = report.transactions.map(raw => {
    const row = object(raw), id = text(row.hash, hash), route = row.fee_route
    check(row.status === 0 || row.status === 1)
    const used = decimal(row.gas_used, 256), price = decimal(row.effective_gas_price_atoms, 256)
    const fee = decimal(row.fee_atoms, 256), share = decimal(row.miner_fee_atoms, 256), fund = decimal(row.dao_fee_atoms, 256)
    check(BigInt(used) * BigInt(price) === BigInt(fee) && BigInt(share) + BigInt(fund) === BigInt(fee))
    check((route === "miner_only" && fund === "0") ||
      (route === "miner_and_dividend" && version === 1 && BigInt(dividend) !== 0n))
    gas += BigInt(used)
    minerSum += BigInt(share)
    daoSum += BigInt(fund)
    return {id, success: row.status === 1, used, price, fee, share, fund, split: route === "miner_and_dividend"}
  })
  check(new Set(rows.map(row => row.id)).size === rows.length &&
    minerSum === BigInt(miner) && daoSum === BigInt(dao) && (b.used === null || gas === BigInt(b.used)))
  return {version, recipient, dividend, before, after, rows, gas: String(gas)}
}

async function anchor(b: Block, scope: ReadScope, view: Overview) {
  if (b.height === "0") return null
  const data = await read("economics", scope, b.id)
  const report = object(data.economics)
  check(data.schema_version === "usdb-explorer-public:v1" &&
    report.schema_version === "usdb-block-economics:v1", "UNSUPPORTED_VERSION")
  check(report.block_hash === b.id && report.block_number === b.height &&
    (!b.parent || report.parent_hash === b.parent), "BLOCK_NOT_CANONICAL")
  check(report.status === "verified" && object(report.versions).btcAnchorPolicyVersion === 1)
  const s = object(report.selector), ref = stateRef(s), amounts = object(report.amounts)
  const id = text(s.pass_id, /^[0-9a-f]{64}i\d+$/)
  check(passId(id) && typeof s.btc_anchor_age_blocks === "number")
  const age = decimal(s.btc_anchor_age_blocks, 32)
  const latest = view.anchors?.latest
  const indexed = latest?.hash === b.id ? latest : null
  if (indexed) {
    check(indexed.n === b.height && indexed.parent === report.parent_hash && indexed.id === id &&
      indexed.btc === ref.height && indexed.age === age && indexed.snapshot === ref.snapshot &&
      indexed.state === ref.state, "STATE_CHANGED")
  }
  const emission = decimal(amounts.emission_atoms, 256), fees = decimal(amounts.fees_atoms, 256)
  const miner = decimal(amounts.miner_fees_atoms, 256), dao = decimal(amounts.dao_fees_atoms, 256)
  check(emission === decimal(amounts.miner_emission_atoms, 256) && BigInt(fees) === BigInt(miner) + BigInt(dao))
  const breakdown = feeBreakdown(report, b, emission, miner, dao)
  let profile: MinerPass | undefined, issue: string | undefined
  try {
    check(view.state === "ready", "INDEXER_NOT_READY")
    const pass = await minerPass(id, scope, ref)
    if (indexed && view.anchors?.btcHash) check(pass.btcHash === view.anchors.btcHash, "STATE_CHANGED")
    profile = pass
  } catch (error) {
    issue = codeOf(error)
    if (fatal(issue)) throw error
  }
  return {...ref, id, age, emission, fees, miner, dao, profile, issue, breakdown}
}

export function codeOf(error: unknown) {
  return error instanceof ReadError ? error.message : "INVALID_RESPONSE"
}
function fatal(code: string) {
  return ["LOGIN_REQUIRED", "OWNER_REQUIRED", "AUTH_UNAVAILABLE", "CHAIN_IDENTITY_UNAVAILABLE",
    "NETWORK_MISMATCH", "INDEXER_NETWORK_MISMATCH", "CHAIN_CONFLICT", "BLOCK_NOT_CANONICAL",
    "RECHECK_HEAD", "INVALID_QUERY", "SOURCE_UNKNOWN", "INVALID_DIRECTORY"].includes(code)
}

function account(row: RecordData) {
  const contract = row.is_contract
  check(contract == null || typeof contract === "boolean")
  return {id: text(row.hash, address), balance: decimal(row.coin_balance, 256), contract,
    count: row.transactions_count === "" ? null : optional(row.transactions_count)}
}

function internalCall(row: RecordData) {
  const success = row.success
  check(success == null || typeof success === "boolean")
  check(row.error == null || (typeof row.error === "string" && success !== true))
  return {tx: text(row.transaction_hash, hash), block: decimal(row.block_number), position: optional(row.transaction_index),
    index: decimal(row.index), blockIndex: optional(row.block_index), limit: optional(row.gas_limit),
    type: text(row.type, /^(call|callcode|delegatecall|staticcall|create|create2|selfdestruct|stop|reward|invalid)$/),
    success: row.error != null ? false : success, from: party(row.from), to: party(row.to),
    created: party(row.created_contract), amount: decimal(row.value, 256), time: timestamp(row.timestamp)}
}
export type RankedAccount = ReturnType<typeof account>
export type InternalCall = ReturnType<typeof internalCall>

function accountPage(items: RecordData[], start: URLSearchParams, end: URLSearchParams | null) {
  const rows = items.map(account)
  // v9 address routes may reset items_count to the page size. Only a continuous visit has a rank offset.
  const stored = history.state?.rankOffset
  const offset = !start.size ? "0" : typeof stored === "string" && height(stored) ? stored : null
  const seen = new Set<string>()
  let previous: {id: string, balance: string} | null = null
  if (start.size) {
    previous = {id: start.get("hash")!.toLowerCase(), balance: start.get("fetched_coin_balance")!}
    seen.add(previous.id)
  }
  for (const row of rows) {
    const id = row.id.toLowerCase()
    check(!seen.has(id) && (!previous || BigInt(row.balance) < BigInt(previous.balance) ||
      (row.balance === previous.balance && id > previous.id)))
    seen.add(id)
    previous = {id, balance: row.balance}
  }
  if (end) {
    const last = rows.at(-1)!
    check(end.get("hash")?.toLowerCase() === last.id.toLowerCase() &&
      end.get("fetched_coin_balance") === last.balance &&
      (!end.has("transactions_count") || end.get("transactions_count") === (last.count ?? "")))
  }
  return {rows, offset}
}

function callProgress(previous: bigint[], current: bigint[], ascending: boolean) {
  const [b, t, i] = current, [pb, pt, pi] = previous
  check(ascending ? b === pb && t === pt && i > pi :
    b < pb || (b === pb && (t < pt || (t === pt && i < pi))))
}

const callPosition = (params: URLSearchParams) => callFields.slice(0, 3).map(key => BigInt(params.get(key)!))

function callPage(items: RecordData[], subject: Detail | undefined, start: URLSearchParams, end: URLSearchParams | null) {
  const rows = items.map(internalCall)
  const seen = new Set<string>(), parents = new Map<string, string>(), locations = new Map<string, string>()
  const indices = new Map<string, bigint>()
  if (subject?.kind === "tx") {
    for (const params of [start, end]) {
      if (params?.size) check(params.get("block_number") === subject.block &&
        (subject.position === null || params.get("transaction_index") === subject.position), "CALL_MISMATCH")
    }
  }
  let previous = start.size ? callPosition(start) : null
  let block = previous?.[0]
  for (const row of rows) {
    if (subject?.kind === "tx") {
      check(row.tx === subject.id && row.block === subject.block &&
        (row.position === null || subject.position === null || row.position === subject.position), "CALL_MISMATCH")
    } else if (subject?.kind === "address") {
      check([row.from, row.to, row.created].some(id => id?.toLowerCase() === subject.id.toLowerCase()))
    }
    const key = row.tx + "/" + row.index, pos = row.block + "/" + row.position
    check(!seen.has(key) && (!parents.has(row.tx) || parents.get(row.tx) === pos))
    seen.add(key)
    parents.set(row.tx, pos)
    const prior = indices.get(row.tx)
    if (subject?.kind !== "tx") {
      check((block === undefined || BigInt(row.block) <= block) && (prior === undefined || BigInt(row.index) < prior))
      indices.set(row.tx, BigInt(row.index))
      block = BigInt(row.block)
    }
    if (row.position !== null) {
      check(!locations.has(pos) || locations.get(pos) === row.tx)
      locations.set(pos, row.tx)
      const current = [row.block, row.position, row.index].map(BigInt)
      if (previous) callProgress(previous, current, subject?.kind === "tx")
      previous = current
    } else if (subject?.kind === "tx") {
      check(!previous || (BigInt(row.block) === previous[0] && BigInt(row.index) > previous[2]))
      previous = [BigInt(row.block), 0n, BigInt(row.index)]
    }
  }
  if (end) {
    const last = rows.at(-1)!
    check(end.get("block_number") === last.block && end.get("index") === last.index &&
      (last.position === null || end.get("transaction_index") === last.position))
  }
  return rows
}

async function blockchainList(kind: "accounts" | CallListing, scope: ReadScope, page: string, subject?: Detail): Promise<Page> {
  const data = await read(kind, scope, subject?.id, page)
  check(Array.isArray(data.items) && data.items.length <= 100)
  const items = data.items.map(object)
  const next = data.next_page_params == null ? undefined : cursor(kind, data.next_page_params)
  const start = new URLSearchParams(page), end = next ? new URLSearchParams(next) : null
  if (end) {
    const count = BigInt(end.get("items_count")!), size = BigInt(items.length)
    const byAddress = kind === "accounts" || kind === "address-internal-transactions"
    check(items.length && next !== page &&
      (count === BigInt(start.get("items_count") ?? 0) + size || (byAddress && count === size)))
  }
  if (kind === "accounts") return {accounts: accountPage(items, start, end), next}
  if (start.size && end) callProgress(callPosition(start), callPosition(end), subject?.kind === "tx")
  return {calls: callPage(items, subject, start, end), callSubject: subject, next}
}

const trendIssues = ["ECONOMICS_HISTORY_UNAVAILABLE", "ECONOMICS_NODE_UPGRADE_REQUIRED",
  "ECONOMICS_POLICY_UNSUPPORTED", "ECONOMICS_REPLAY_LIMIT", "ECONOMICS_VERIFICATION_FAILED",
  "ECONOMICS_TIMEOUT", "BUSY", "TRENDS_UNAVAILABLE"]

function trendPoint(value: unknown, view: Overview) {
  const row = object(value), amounts = object(row.amounts)
  function integer(value: unknown, bits = 64) {
    check(typeof value === "string")
    return BigInt(decimal(value, bits))
  }
  const n = integer(row.height), stamp = integer(row.timestamp), gas = integer(row.gas_used)
  const id = text(row.hash, hash), parent = text(row.parent_hash, hash)
  check(n > 0n && stamp <= 253402300799n && id !== identity.genesis_hash && (n === 1n) === (parent === identity.genesis_hash))
  check(n <= BigInt(view.head), "RECHECK_HEAD")
  check((row.height !== view.head || (id === view.headHash && row.timestamp === view.time)) &&
    (row.height !== view.indexed || id === view.indexedHash), "CHAIN_CONFLICT")
  const count = row.transactions, failed = row.failed
  check(typeof count === "number" && Number.isInteger(count) && count >= 0 && count <= 2000 &&
    typeof failed === "number" && Number.isInteger(failed) && failed >= 0 && failed <= count)
  const before = integer(amounts.issued_before_atoms, 256), after = integer(amounts.issued_after_atoms, 256)
  const emission = integer(amounts.emission_atoms, 256), fees = integer(amounts.fees_atoms, 256)
  const miner = integer(amounts.miner_fees_atoms, 256), dao = integer(amounts.dao_fees_atoms, 256)
  check(before + emission === after && emission === integer(amounts.miner_emission_atoms, 256) &&
    miner + dao === fees && (count > 0 || (fees === 0n && gas === 0n)))
  return {n, id, parent, stamp, gas, count: BigInt(count), failed: BigInt(failed), before, after, emission, fees, miner, dao}
}

async function trends(scope: ReadScope, view: Overview) {
  const data = await get(app ? "/client/v1/" + identity.bundle_id + "/trends" : "/api/usdb/v1/trends", scope)
  check(data.schema_version === "usdb-explorer-public:v1", "UNSUPPORTED_VERSION")
  const status = text(data.status, /^(ready|collecting|partial)$/)
  const issue = data.issue
  check(status === "partial" ? typeof issue === "string" && trendIssues.includes(issue) : issue === undefined)
  check(Array.isArray(data.items) && data.items.length > 0 && data.items.length <= 120)
  const rows = data.items.map(row => trendPoint(row, view))
  const seen = new Set<string>()
  rows.forEach((row, i) => {
    check(!seen.has(row.id))
    seen.add(row.id)
    check(!seen.has(row.parent))
    if (i) {
      const child = rows[i-1]
      check(child.n === row.n + 1n && child.parent === row.id &&
        child.stamp > row.stamp && child.before === row.after, "STATE_CHANGED")
    }
  })
  check((status === "ready") === (rows.length === 120 || rows.at(-1)!.n === 1n))
  return {status, rows, issue: typeof issue === "string" ? issue : undefined, updated: timestamp(data.updated_at)}
}
export type TrendData = Awaited<ReturnType<typeof trends>>

export type Page = {
  trends?: TrendData,
  accounts?: ReturnType<typeof accountPage>, calls?: InternalCall[], callSubject?: Detail,
  bitcoin?: BitcoinPage, events?: Events,
  blocks?: Block[], txs?: Tx[], details?: Detail[], partial?: boolean, next?: string, issue?: string,
  candidates?: Candidates, pass?: MinerPass, anchor?: Awaited<ReturnType<typeof anchor>>, blockError?: string, txError?: string,
}

async function list(kind: Listing, view: Overview, scope: ReadScope, page = "", subject?: Detail): Promise<Page> {
  try {
    const data = await read(kind, scope, subject?.id, page)
    check(Array.isArray(data.items) && data.items.length <= 100)
    const items = data.items.map(object)
    const next = data.next_page_params == null ? undefined : cursor(kind, data.next_page_params)
    check(!next || (items.length > 0 && next !== page))
    if (kind === "blocks") return {blocks: items.map(row => block(row, view)), next}
    const txs = items.map(transaction)
    if (subject?.kind === "block") {
      check(txs.every(t => t.block === subject.height && (!t.blockHash || t.blockHash === subject.id)), "CHAIN_CONFLICT")
    }
    if (subject?.kind === "address") {
      check(txs.every(t => [t.from, t.to, t.created].some(id => id?.toLowerCase() === subject.id.toLowerCase())))
    }
    return {txs, next}
  } catch (error) {
    const code = codeOf(error)
    if (fatal(code)) throw error
    return kind === "blocks" ? {blockError: code} : {txError: code}
  }
}

// Check the first page only. Share one extra overview request with the initial
// sample, never repeat lists, pagination or historical replay.
export async function reconcileIndex(sample: Sample, blocks: Block[], scope: ReadScope) {
  let {view} = sample
  const latest = blocks[0]
  if (!latest || view.indexed === null || BigInt(latest.height) <= BigInt(view.indexed))
    return {view, unsettled: false}
  if (latest.height !== view.head && !sample.rechecked) {
    view = await recheck(scope, view)
    for (const row of blocks) checkBlockHash(row.height, row.id, view)
  }
  check(view.indexed !== null, "INDEX_UNAVAILABLE")
  check(BigInt(latest.height) <= BigInt(view.head), "RECHECK_HEAD")
  // An intermediate row has no matching checkpoint. Keep the verified heights.
  if (latest.height !== view.head)
    return {view, unsettled: BigInt(latest.height) > BigInt(view.indexed)}
  check(latest.id === view.headHash, "CHAIN_CONFLICT")
  return {view: {...view, indexed: latest.height, indexedHash: latest.id}, unsettled: false}
}

export async function load(route: string, view: Overview, scope: ReadScope): Promise<Page> {
  const [path, page = "", ...extras] = route.split("?")
  check(!extras.length && (!route.includes("?") || page.length > 0), "INVALID_QUERY")
  if (path === "" || path === "bitcoin") {
    check(!page, "INVALID_QUERY")
    if (path || view.indexed === null) return {}
    const [blocks, txs] = await Promise.all([list("blocks", view, scope), list("transactions", view, scope)])
    return {...blocks, ...txs, next: undefined}
  }
  const [kind, id, ...extra] = path.split("/")
  if (kind === "btc" && id && !extra.length) return {bitcoin: await bitcoinPage(id, page, view, scope)}
  if (kind === "history" && id && extra.length === 4) return {events: await eventPage(id, extra, page, scope)}
  if (kind === "passes") {
    check(view.state === "ready", "INDEXER_NOT_READY")
    return {candidates: await candidates(path.split("/").slice(1), page, scope)}
  }
  if (path === "trends" && !page) {
    try {
      return {trends: await trends(scope, view)}
    } catch (error) {
      const issue = codeOf(error)
      if (issue === "NOT_FOUND") throw new ReadError("TRENDS_UNSUPPORTED")
      throw error
    }
  }
  if (path === "economics" && !page) return {}
  if (kind === "pass" && id && !page) {
    check(view.state === "ready", "INDEXER_NOT_READY")
    return {pass: await minerPass(id, scope, extra.length ? pinned(extra) : undefined)}
  }
  check(view.indexed != null, "INDEX_UNAVAILABLE")
  if (path === "blocks" || path === "transactions") return list(path, view, scope, page)
  if (path === "accounts" || path === "internal-transactions") return blockchainList(path, scope, page)
  if ((kind === "transaction" || kind === "address") && id && extra.length === 1 && extra[0] === "internal-transactions") {
    const subject = await detail(kind, id, view, scope)
    if (subject.kind === "tx" && subject.block === null) {
      check(!page, "INVALID_QUERY")
      return {calls: [], callSubject: subject}
    }
    return blockchainList(kind === "address" ? "address-internal-transactions" : "transaction-internal-transactions",
      scope, page, subject)
  }
  check(id && !extra.length && (!page || kind === "address" || kind === "block"), "INVALID_QUERY")
  if (kind === "search" && hash.test(id)) {
    const results = await Promise.allSettled([detail("block", id, view, scope), detail("transaction", id, view, scope)])
    const details: Detail[] = []
    let partial = false
    for (const result of results) {
      if (result.status === "fulfilled") details.push(result.value)
      else if (codeOf(result.reason) !== "NOT_FOUND") {
        if (!["SOURCE_UNAVAILABLE", "RATE_LIMITED"].includes(codeOf(result.reason))) throw result.reason
        partial = true
      }
    }
    check(details.length, partial ? "SOURCE_UNAVAILABLE" : "NOT_FOUND")
    if (details.length === 1 && details[0].kind === "block") {
      const item = details[0]
      const activity = item.count === "0" ? {txs: []} : await list("block-transactions", view, scope, "", item)
      return {details, partial, ...activity}
    }
    return {details, partial}
  }
  if (kind === "anchor" || kind === "economics") {
    const item = await detail("block", id, view, scope)
    check(item.kind === "block")
    try {
      return {details: [item], anchor: await anchor(item, scope, view)}
    } catch (error) {
      const issue = codeOf(error)
      if (fatal(issue)) throw error
      return {details: [item], issue}
    }
  }
  check(kind === "block" || kind === "transaction" || kind === "address", "INVALID_QUERY")
  const item = await detail(kind, id, view, scope)
  if (item.kind === "tx") return {details: [item]}
  const activity = item.kind === "block" && item.count === "0" ? {txs: []} :
    await list(item.kind === "block" ? "block-transactions" : "address-transactions", view, scope, page, item)
  return {details: [item], ...activity}
}


function coverage(raw: unknown) {
  const row = object(raw)
  const through = decimal(row.through), head = decimal(row.head)
  check(BigInt(through) <= BigInt(head))
  return {through, head, hash: text(row.hash, hash)}
}

function indexedAnchor(raw: unknown) {
  const row = object(raw)
  const n = decimal(row.height), age = decimal(row.age, 32), btc = decimal(row.btc_height, 32)
  const id = text(row.pass_id, /^[0-9a-f]{64}i\d+$/)
  check(passId(id) && BigInt(n) > BigInt(age) && Number(age) <= 6650 && Number(btc) >= identity.btc_index_origin_height)
  return {id, n, age, btc, hash: text(row.hash, hash), parent: text(row.parent_hash, hash),
    snapshot: text(row.snapshot_id, digest), state: text(row.system_state_id, digest)}
}

function summary(raw: unknown, head: string, headHash: string) {
  if (raw == null) return null
  try {
    const data = object(raw), status = text(data.status, /^(ready|backfilling)$/)
    const limit = coverage(data.coverage)
    check(BigInt(limit.through) <= BigInt(head) && (limit.through !== head || limit.hash === headHash))
    const latest = limit.through !== "0" ? indexedAnchor(data.latest) : null
    check(!latest || (latest.n === limit.through && latest.hash === limit.hash))
    const recent: {btc: string, first: string, last: string}[] = []
    if (data.recent !== undefined) {
      check(latest && Array.isArray(data.recent) && data.recent.length > 0 && data.recent.length <= 6)
      let through = BigInt(limit.through), previous = Number(latest.btc) + 1
      for (const raw of data.recent) {
        const span = object(raw), btc = decimal(span.btc_height, 32), first = decimal(span.first), last = decimal(span.last)
        check(Number(btc) >= identity.btc_index_origin_height && Number(btc) < previous &&
          BigInt(first) > 0n && BigInt(last) === through && BigInt(first) <= through && through - BigInt(first) <= 6650n)
        recent.push({btc, first, last})
        through = BigInt(first) - 1n
        previous = Number(btc)
      }
      check(recent[0].btc === latest.btc && BigInt(latest.n) - BigInt(recent[0].first) === BigInt(latest.age))
    }
    let tip
    if (data.tip != null) {
      const t = object(data.tip)
      check(t.chain === "main" && t.initialblockdownload === false && t.blocks === t.headers && t.blocks !== 0)
      tip = {n: decimal(t.blocks, 32), hash: text(t.bestblockhash, digest)}
    }
    return {status, limit, latest, recent, tip, updated: timestamp(data.updated_at),
      btcHash: data.bitcoin_hash == null ? null : text(data.bitcoin_hash, digest)}
  } catch {
    // An optional index failure must not hide the independently identified USDB chain.
    return {status: "unavailable", latest: null, recent: [], tip: undefined, btcHash: null, limit: null, updated: null}
  }
}

async function bitcoinPage(ref: string, page: string, view: Overview, scope: ReadScope) {
  check(bitcoinRef(ref) && (!page || digest.test(ref) && /^cursor=0x[0-9a-f]{64}\.[1-9][0-9]{0,18}$/.test(page)), "INVALID_QUERY")
  const path = app ? `/client/v1/${identity.bundle_id}/bitcoin?ref=${ref}` : "/api/usdb/v1/bitcoin/blocks/" + ref
  const data = await get(path + (page ? (app ? "&" : "?") + page : ""), scope)
  check(data.schema_version === "usdb-explorer-public:v1", "UNSUPPORTED_VERSION")
  const n = decimal(data.btc_height, 32), id = text(data.bitcoin_hash, digest)
  check(ref === id || ref === n, "STATE_CHANGED")
  const limit = coverage(data.coverage)
  check(limit.through !== view.head || limit.hash === view.headHash, "CHAIN_CONFLICT")
  check(limit.through !== view.indexed || limit.hash === view.indexedHash, "CHAIN_CONFLICT")
  const latest = view.anchors?.latest
  if (latest?.btc === n && view.anchors?.btcHash) check(view.anchors.btcHash === id, "STATE_CHANGED")
  let header
  if (data.header != null) {
    const h = object(data.header)
    check(h.hash === id && decimal(h.height, 32) === n)
    const time = decimal(h.time, 32), txs = decimal(h.nTx, 32), confirmations = decimal(h.confirmations, 32)
    check(time !== "0" && txs !== "0" && confirmations !== "0")
    header = {time: new Date(Number(time) * 1000).toISOString(), txs, confirmations,
      previous: n === "0" ? null : text(h.previousblockhash, digest)}
  }
  const count = Number(decimal(data.references, 32))
  check(count <= 6651 && Array.isArray(data.items) && data.items.length <= 25)
  const first = optional(data.first), last = optional(data.last)
  const items = data.items.map(indexedAnchor)
  let next
  if (count) {
    check(first && last && BigInt(first) > 0n && BigInt(last) <= BigInt(limit.through) &&
      BigInt(last) - BigInt(first) + 1n === BigInt(count))
    const [end, before] = page.slice(7).split(".")
    const top = page ? BigInt(before) - 1n : BigInt(last)
    check(!page || (end === limit.hash && top < BigInt(last) && top >= BigInt(first)), "STATE_CHANGED")
    check(items.length === Math.min(25, Number(top - BigInt(first) + 1n)))
    for (const [i, b] of items.entries()) {
      check(b.btc === n && BigInt(b.n) === top - BigInt(i) && BigInt(b.age) === BigInt(b.n) - BigInt(first))
      check(b.n !== limit.through || b.hash === limit.hash, "CHAIN_CONFLICT")
      if (b.n === latest?.n) {
        check(b.hash === latest.hash && b.parent === latest.parent, "CHAIN_CONFLICT")
        check(b.id === latest.id && b.btc === latest.btc && b.age === latest.age &&
          b.state === latest.state && b.snapshot === latest.snapshot, "STATE_CHANGED")
      }
      check(!i || (items[i-1].parent === b.hash && b.state === items[0].state && b.snapshot === items[0].snapshot))
    }
    const tail = items[items.length-1].n
    if (tail !== first) next = limit.hash + "." + tail
  } else check(header && !page && !items.length && !first && !last)
  check(data.next_cursor === next)
  return {n, id, header, limit, count, first, last, items, next}
}
export type BitcoinPage = Awaited<ReturnType<typeof bitcoinPage>>

async function eventPage(id: string, extra: string[], page: string, scope: ReadScope) {
  const [n, state, snapshot, btcHash] = extra
  check(passId(id) && height(n) && BigInt(n) < 2n ** 32n && Number(n) >= identity.btc_index_origin_height &&
    [state, snapshot, btcHash].every(x => digest.test(x)) && (!page || /^cursor=[1-9]\d{0,4}$/.test(page)), "INVALID_QUERY")
  const path = app ? `/client/v1/${identity.bundle_id}/history?id=${id}&` : "/api/usdb/v1/passes/" + id + "/history?"
  const data = await get(path + "height=" + n + "&state=" + state + (page ? "&" + page : ""), scope)
  check(data.schema_version === "usdb-explorer-public:v1", "UNSUPPORTED_VERSION")
  check(data.pass_id === id && decimal(data.btc_height, 32) === n && data.system_state_id === state &&
    data.snapshot_id === snapshot && data.bitcoin_hash === btcHash, "STATE_CHANGED")
  const total = decimal(data.total), index = Number(page.slice(7))
  check(Array.isArray(data.items) && data.items.length === Math.min(25, Number(BigInt(total) - 25n * BigInt(index))))
  let prev = Number(n) + 1, prevId = 0n
  const items = data.items.map(raw => {
    const row = object(raw)
    const h = decimal(row.block_height, 32), event = decimal(row.event_id, 63)
    check(event !== "0" && Number(h) >= identity.btc_index_origin_height &&
      (Number(h) < prev || (Number(h) === prev && BigInt(event) < prevId)))
    prev = Number(h)
    prevId = BigInt(event)
    return {h, event, kind: text(row.event_type, /^(mint|invalid_mint|owner_transfer|state_update|satpoint_update)$/),
      status: text(row.state, /^(active|dormant|consumed|burned|invalid)$/)}
  })
  const next = index < 99999 && (index+1)*25 < BigInt(total) ? String(index+1) : undefined
  check(data.next_cursor === next)
  return {id, n, total, items, next, height: n, state, snapshot, btcHash, registry}
}
export type Events = Awaited<ReturnType<typeof eventPage>>
