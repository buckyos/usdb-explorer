import {address, app, identity, passId} from "./read"

export type Favorite = {kind: "address" | "pass", id: string, label: string, note: string}
type Collection = {version: 1, revision: number, items: Favorite[]}
export type Saved = {collection: Collection, csrf?: string, expires?: number}

export const maximum = 200
const {bundle_id, chain_id, genesis_hash} = identity
const network = {bundle_id, chain_id, genesis_hash}
const key = JSON.stringify(network)
const conflict = "收藏已在其他窗口中更新。请重新载入后再编辑。"
const invalid = "收藏格式异常或版本不兼容，原始数据已保留。"
const unavailable = "无法访问此浏览器的收藏。请检查站点存储权限和可用空间。"
const expired = "BuckyOS 会话已变化，请重新登录或重新载入收藏。"
const failure = "无法确认收藏状态，请重新载入后核对。"

export class SavedError extends Error {}

export function identify(id: string) {
  return address.test(id) ? "address" : passId(id) ? "pass" : null
}

export function validText(value: string, limit: number) {
  return typeof value === "string" && Array.from(value).length <= limit &&
    !/[\x00-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]/u.test(value)
}

function validate(data: Collection) {
  if (data?.version !== 1 || Object.keys(data).length !== 3 ||
      !Number.isSafeInteger(data.revision) || data.revision < 0 || data.revision >= Number.MAX_SAFE_INTEGER ||
      !Array.isArray(data.items) || data.items.length > maximum) throw new SavedError(invalid)
  const ids = new Set<string>()
  for (const row of data.items) {
    if (typeof row?.id !== "string" || Object.keys(row).length !== 4 || ids.has(row.id) ||
        row.id !== row.id.toLowerCase() || !row.kind || identify(row.id) !== row.kind ||
        !validText(row.label, 40) || !validText(row.note, 160)) throw new SavedError(invalid)
    ids.add(row.id)
  }
  return data
}

// Read and compare revisions inside a single transaction across tabs, even on LAN HTTP.
function browserStore(next?: Collection): Promise<Saved> {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open("usdb-explorer-favorites", 1)
    open.onupgradeneeded = () => open.result.createObjectStore("networks")
    open.onerror = () => reject(new SavedError(unavailable))
    let blocked = false
    open.onblocked = () => {
      blocked = true
      reject(new SavedError("其他窗口正在使用收藏数据库，请关闭后重试。"))
    }
    open.onsuccess = () => {
      const db = open.result
      if (blocked) return db.close()
      try {
        const tx = db.transaction("networks", next ? "readwrite" : "readonly")
        const store = tx.objectStore("networks")
        const read = store.get(key)
        let collection: Collection
        read.onsuccess = () => {
          try {
            collection = validate(read.result === undefined ? {version: 1, revision: 0, items: []} : read.result)
            if (next) {
              if (collection.revision !== next.revision) throw new SavedError(conflict)
              collection = validate({...next, revision: next.revision + 1})
              store.put(collection, key)
            }
          } catch (error) {
            reject(error)
            tx.abort()
          }
        }
        tx.oncomplete = () => resolve({collection})
        tx.onabort = () => reject(new SavedError(unavailable))
      } catch {
        reject(new SavedError(unavailable))
      } finally {
        db.close()
      }
    }
  })
}

async function appStore(signal: AbortSignal, next?: Collection, csrf?: string): Promise<Saved> {
  const response = await fetch("/client/v1/" + bundle_id + "/favorites", {
    cache: "no-store", redirect: "error", credentials: "same-origin",
    signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
    ...(next ? {method: "PUT", headers: {"Content-Type": "application/json", "X-Explorer-CSRF": csrf!},
      body: JSON.stringify(next)} : {}),
  })
  if (response.status === 401 || response.status === 403) throw new SavedError(expired)
  if (response.status === 409) throw new SavedError(conflict)
  const data = await response.json()
  if (!response.ok) {
    if (data?.error?.code === "FAVORITES_INVALID_STORE") throw new SavedError(invalid)
    if (data?.error?.code === "FAVORITES_UNAVAILABLE") throw new SavedError("应用数据目录不可用，请检查 BuckyOS 持久存储。")
    throw new SavedError(failure)
  }
  if (data.network?.bundle_id !== bundle_id || data.network.chain_id !== chain_id ||
      data.network.genesis_hash !== genesis_hash) throw new SavedError("收藏网络不匹配，已停止展示。")
  if (!Number.isSafeInteger(data.expires_at) || data.expires_at * 1000 <= Date.now() ||
      typeof data.csrf !== "string" || !/^[a-f0-9]{64}$/.test(data.csrf)) throw new SavedError(expired)
  return {collection: validate(data.collection), csrf: data.csrf, expires: data.expires_at * 1000}
}

export async function favorites(signal: AbortSignal, current?: Saved, items?: Favorite[]) {
  const next = current && items ? validate({...current.collection, items}) : undefined
  try {
    return app ? await appStore(signal, next, current?.csrf) : await browserStore(next)
  } catch (error) {
    if (error instanceof SavedError) throw error
    throw new SavedError(app ? failure : unavailable)
  }
}

export function download({collection}: Saved) {
  const blob = new Blob([JSON.stringify({network, ...collection}, null, 2)], {type: "application/json"})
  const link = document.createElement("a")
  link.href = URL.createObjectURL(blob)
  link.download = "usdb-favorites-" + bundle_id + ".json"
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(link.href), 30000)
}
