import type {Overview} from "./read"

type Observation = {since: number, last: number}
const warnAfter = 60_000
const maxInterval = 45_000

// Only consecutive, visible observations on one source count towards a warning.
// A background tab or a stalled refresh cannot establish persistent lag.
export function indexStatus(view: Overview, previous?: Observation, unsettled = false) {
  const now = performance.now()
  const gap = unsettled || view.indexed === null ? null : BigInt(view.head) - BigInt(view.indexed)
  const large = gap !== null && gap > 10n
  const since = previous && now - previous.last <= maxInterval ? previous.since : now
  const observation = large ? {since, last: now} : undefined
  const delayed = large && now - since >= warnAfter
  const label = unsettled ? "采样更新中" : view.status === "empty" ? "尚未索引" : gap === null ? "暂不可用" :
    gap === 0n ? "已同步" : gap <= 2n ? "正常" : delayed ? "索引延迟" : "同步中"
  return {gap, label, observation, delayed, normal: gap !== null && gap <= 2n}
}

export type IndexStatus = ReturnType<typeof indexStatus>

export function showLag(route: string) {
  return !route || /^(blocks|transactions|accounts|internal-transactions|block|transaction|address|search)(?:[/?]|$)/.test(route)
}
