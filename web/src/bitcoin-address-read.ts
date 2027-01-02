import {base58check, bech32, bech32m, hex} from "@scure/base"
import {sha256} from "@noble/hashes/sha2.js"
import {app, identity, registry, ReadError, type ReadScope} from "./networks"
import {check, decimal, digest, get, object, text, passId, snapshotPath, type RecordData} from "./read-common"
import {genesis, matchAnchor, sats, uint} from "./bitcoin-read"
import type {Overview, Snapshot} from "./read"

const legacy = base58check(sha256)
export function mainnetAddress(input: string) {
  const raw = input.trim()
  if (!/^[a-zA-Z0-9]{14,90}$/.test(raw)) return
  try {
    let script: number[], address = raw
    if (/^bc1/i.test(raw)) {
      const codec = /^bc1q/i.test(raw) ? bech32 : bech32m
      const {prefix, words} = codec.decode(raw as `${string}1${string}`)
      const [v, ...data] = words, program = codec.fromWords(data)
      if (prefix !== "bc" || v > 16 || program.length < 2 || program.length > 40 ||
          (!v && ![20,32].includes(program.length))) return
      script = [v ? 80 + v : 0, program.length, ...program]
      address = raw.toLowerCase()
    } else {
      const [version, ...payload] = legacy.decode(raw)
      if (payload.length !== 20 || (version !== 0 && version !== 5)) return
      script = version ? [0xa9,20,...payload,0x87] : [0x76,0xa9,20,...payload,0x88,0xac]
    }
    return {address, script: hex.encode(sha256(Uint8Array.from(script)).reverse())}
  } catch { return }
}

export function addressCapabilities(value: unknown) {
  const caps = value as RecordData | undefined
  const enabled = caps?.version === 1
  return {passes: enabled && caps.miner_passes === true, balance: enabled && caps.balance === true,
    history: enabled && caps.balance === true && caps.balance_history === true, transactions:enabled && caps.transactions === true,
    utxos:enabled && caps.utxos === true, mempool:enabled && caps.mempool === true}
}

const activityOps = {transactions:"btc-address-txs", utxos:"btc-utxos", mempool:"btc-mempool"}
export type ActivityKind = keyof typeof activityOps
const operations = {...activityOps, passes:"btc-owner", balance:"btc-balance", history:"btc-history"}
type Target = NonNullable<ReturnType<typeof mainnetAddress>>
function reader(target: Target, view: Overview, scope: ReadScope) {
  return async (op: keyof typeof operations, params = "") => {
    const path = app ? `/client/v1/${identity.bundle_id}/${operations[op]}?address=${target.address}` + (params ? "&" + params : "") :
      `/api/usdb/v1/bitcoin/addresses/${target.address}/${op}` + (params ? "?" + params : "")
    const data = await get(path, scope)
    check(data.schema_version === "usdb-explorer-public:v1", "UNSUPPORTED_VERSION")
    check(data.network === "btc-mainnet" && data.network === identity.btc_network, "BITCOIN_NETWORK_MISMATCH")
    check(data.address === target.address && data.script_hash === target.script)
    const n = uint(data.btc_height), btcHash = text(data.bitcoin_hash, digest)
    matchAnchor(view, n, btcHash)
    return {data, n, btcHash}
  }
}

type Read = ReturnType<typeof reader>

async function owner(read: Read, page: number, pin?: Snapshot) {
  const params = pin ? `height=${pin.height}&state=${pin.state}` + (page ? "&cursor=" + page : "") : ""
  const {data, n, btcHash} = await read("passes", params)
  const ref = {height:String(n), btcHash, state:text(data.system_state_id, digest), snapshot:text(data.snapshot_id, digest), registry}
  check(!pin || snapshotPath(pin) === snapshotPath(ref), "STATE_CHANGED")
  const total = uint(data.total, 0, 1000000), offset = page * 10
  check(n >= identity.btc_index_origin_height && (!page || offset < total) && typeof data.ever_valid_owner === "boolean")
  check(Array.isArray(data.items) && data.items.length === Math.min(10, total - offset))
  let last = n
  const seen = new Set<string>()
  const rows = data.items.map(item => {
    const row = object(item), id = row.inscription_id
    check(typeof id === "string" && passId(id) && !seen.has(id))
    seen.add(id)
    const mint = uint(row.mint_block_height, identity.btc_index_origin_height, last)
    last = uint(row.latest_event_height, mint, last)
    return {id, kind:text(row.pass_kind, /^(standard|collab)$/), event:last,
      status:text(row.state, /^(active|dormant|consumed|burned|invalid)$/)}
  })
  const next = offset + 10 < total ? String(page+1) : undefined
  check((data.next_cursor ?? undefined) === next)
  return {...ref, rows, page, next, total, ever:data.ever_valid_owner}
}

async function balance(read: Read) {
  const {data, n, btcHash} = await read("balance")
  return {n, btcHash, commit:text(data.commit, digest), floor:uint(data.balance_floor, 0, n),
    historyFloor:uint(data.history_floor), value:sats(data.balance_sat)}
}
type Point = Awaited<ReturnType<typeof balance>>

async function history(read: Read, point: Point, window: number) {
  const {data, n, btcHash} = await read("history", `height=${point.n}&commit=${point.commit}&window=${window}`)
  check(n === point.n && btcHash === point.btcHash && data.commit === point.commit &&
    data.balance_sat === point.value && data.history_floor === point.historyFloor && data.balance_floor === point.floor, "STATE_CHANGED")
  let start = Math.max(n + 1 - window, point.historyFloor)
  const size = window / 24
  check(data.window === window && Array.isArray(data.buckets) && data.buckets.length === Math.ceil((n+1-start)/size))
  let previous: bigint | undefined
  const rows = data.buckets.map(raw => {
    const row = object(raw)
    const left = start, end = Math.min(n+1, left+size)
    check(row.start === left && row.end === end)
    const changes = uint(row.changes,0,end-left)
    const amount = (v: unknown) => {
      check(typeof v === "string" && BigInt(decimal(v)) <= BigInt(changes) * 2100000000000000n)
      return BigInt(v)
    }
    const value = BigInt(sats(row.balance_sat)), incoming = amount(row.in_sat), outgoing = amount(row.out_sat)
    const initial = value - incoming + outgoing
    check(initial >= 0n && initial <= 2100000000000000n && (previous === undefined || previous === initial))
    previous = value
    start = end
    return {left, end, changes, value, incoming, outgoing}
  })
  check(previous === BigInt(point.value), "STATE_CHANGED")
  return rows
}

async function panel<T>(enabled: boolean, fn: () => Promise<T>): Promise<{value?: T, error?: string}> {
  if (!enabled) return {}
  try { return {value:await fn()} }
  catch (e) {
    if (!(e instanceof ReadError) || ["LOGIN_REQUIRED","OWNER_REQUIRED","SOURCE_UNKNOWN","NETWORK_MISMATCH",
      "CHAIN_IDENTITY_UNAVAILABLE","CHAIN_CONFLICT","RECHECK_HEAD"].includes(e.message)) throw e
    return {error:e.message}
  }
}

export async function readAddress(raw: string, pin: Snapshot | undefined, query: string, view: Overview, scope: ReadScope) {
  const target = mainnetAddress(raw)
  check(target && (!query || pin && /^cursor=[1-9]\d{0,4}$/.test(query)), "INVALID_QUERY")
  const read = reader(target,view,scope), caps = view.addresses
  const page = query ? Number(query.slice("cursor=".length)) : 0
  const [passes, point] = await Promise.all([
    panel(caps.passes, () => owner(read, page, pin)),
    panel(caps.balance, () => balance(read)),
  ])
  if (point.value && passes.value)
    check((String(point.value.n) === passes.value.height) === (point.value.btcHash === passes.value.btcHash), "CHAIN_CONFLICT")
  const current = point.value
  const loadHistory = caps.history && current && current.historyFloor <= current.n ?
    (window: number, signal: AbortSignal) => history(reader(target, view, {...scope, signal}), current, window) : undefined
  const enabled = (Object.keys(activityOps) as ActivityKind[]).filter(kind => caps[kind])
  const activity = async (kind:ActivityKind, cursor:string, signal:AbortSignal) => {
    check(enabled.includes(kind), "ADDRESS_DISABLED")
    check(!cursor || kind === "transactions" && /^[0-9a-f]{64}\.[0-9a-f]{64}$/.test(cursor), "INVALID_QUERY")
    const {data,n,btcHash} = await reader(target,view,{...scope,signal})(kind,cursor && "cursor="+cursor)
    const evidence = (height:number, hash:string) => {
      matchAnchor(view,height,hash)
      if (current) check((height === current.n) === (hash === current.btcHash),"CHAIN_CONFLICT")
      if (passes.value) check((height === Number(passes.value.height)) === (hash === passes.value.btcHash),"CHAIN_CONFLICT")
    }
    return activityPage(data,kind,cursor,n,btcHash,evidence)
  }
  return {...target, passes, point, pinned:!!pin, history:loadHistory, enabled, activity, source:scope.sourceId}
}
export type AddressPage = Awaited<ReturnType<typeof readAddress>>
export type AddressBuckets = Awaited<ReturnType<typeof history>>

function activityPage(data:RecordData, kind:ActivityKind, cursor:string, n:number, hash:string,
                      evidence:(height:number, hash:string) => void) {
  check(n && data.genesis === genesis && hash !== genesis, "BITCOIN_NETWORK_MISMATCH")
  check(!cursor || cursor.startsWith(hash+"."), "STATE_CHANGED")
  const limit = {transactions:25,utxos:1000,mempool:50}[kind]
  check(data.kind === kind && Array.isArray(data.items) && data.items.length <= limit)
  const blocks = new Map<number,string>([[0,genesis],[n,hash]]), heights = new Map([[genesis,0],[hash,n]])
  const states = new Map<string,string>(), seen = new Set<string>()
  let previous = n, total = 0n
  evidence(n,hash)
  const rows = data.items.map(raw => {
    const row = object(raw), id = text(row.txid,digest)
    check(typeof row.confirmed === "boolean")
    let block
    if (row.confirmed) {
      const h = uint(row.block_height,0,previous), b = text(row.block_hash,digest)
      check(kind !== "mempool" && (blocks.get(h) ?? b) === b && (heights.get(b) ?? h) === h, "CHAIN_CONFLICT")
      evidence(h,b)
      blocks.set(h,b)
      heights.set(b,h)
      if (kind === "transactions") previous = h
      block = {height:h,hash:b}
    } else check(kind !== "transactions" && !("block_height" in row || "block_hash" in row))
    if (kind === "utxos") {
      const vout = uint(row.vout), value = sats(row.value_sat), key = id+":"+vout
      const status = block?.hash ?? ""
      total += BigInt(value)
      check(total <= 2100000000000000n && !seen.has(key) && (states.get(id) ?? status) === status)
      states.set(id,status)
      seen.add(key)
      return {id,block,key,vout,value}
    }
    check(!seen.has(id) && !cursor.endsWith(id))
    seen.add(id)
    const received = sats(row.received_sat), spent = sats(row.spent_sat), fee = sats(row.fee_sat)
    check(BigInt(received)+BigInt(fee) <= 2100000000000000n)
    return {id,block,key:id,received,spent,fee}
  })
  const next = kind === "transactions" && rows.length === limit ? hash+"."+rows.at(-1)!.id : undefined
  const limited = kind === "mempool" ? rows.length === limit : undefined
  check(data.next_cursor === next && data.limited === limited)
  return {kind,n,hash,rows,next,limited}
}
export type ActivityPage = ReturnType<typeof activityPage>
