import {app, session, sourcePath, ReadError, type ReadScope} from "./networks"

export type RecordData = Record<string, unknown>
export const height = (s: string) => /^(0|[1-9]\d{0,19})$/.test(s) && BigInt(s) < 2n ** 64n

export function check(valid: unknown, code = "INVALID_RESPONSE"): asserts valid {
  if (!valid) throw new ReadError(code)
}

export function object(value: unknown): RecordData {
  check(value && typeof value === "object" && !Array.isArray(value))
  return value as RecordData
}

export function text(value: unknown, pattern: RegExp) {
  check(typeof value === "string" && pattern.test(value))
  return value
}

export function decimal(value: unknown, bits = 64) {
  check(typeof value === "string" || Number.isSafeInteger(value))
  const n = text(String(value), /^(0|[1-9]\d{0,77})$/)
  check(BigInt(n) < 2n ** BigInt(bits))
  return n
}

export function timestamp(value: unknown) {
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
    if (response.status === 404 && !["ANCHOR_NOT_FOUND", "SOURCE_UNKNOWN", "BLOCK_NOT_FOUND", "BITCOIN_TX_NOT_FOUND"].includes(error?.error?.code))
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

export function get(path: string, scope: ReadScope) {
  return request(sourcePath(path, scope.sourceId), scope.signal)
}

export const passId = (value: string) =>
  /^[0-9a-f]{64}i(0|[1-9]\d{0,9})$/.test(value) && BigInt(value.slice(65)) < 2n ** 32n
export const snapshotPath = (ref: {height:string, state:string, snapshot:string, btcHash:string}) =>
  [ref.height, ref.state, ref.snapshot, ref.btcHash].join("/")
export const digest = /^[0-9a-f]{64}$/
export const bitcoinRef = (ref: string) => digest.test(ref) || (height(ref) && BigInt(ref) < 2n ** 32n)
