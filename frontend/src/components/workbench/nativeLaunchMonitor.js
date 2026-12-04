export const MONITOR_INTERVAL_MS = 2000
export const MONITOR_WINDOW_MS = 60000

export function startNativeLaunchMonitor(poll, onStop) {
  let stopped = false
  let timer
  let failures = 0
  const expiry = setTimeout(() => stop('manual'), MONITOR_WINDOW_MS)

  function stop(reason) {
    if (stopped) return
    stopped = true
    clearTimeout(expiry)
    clearTimeout(timer)
    if (reason) onStop(reason)
  }

  async function tick() {
    if (stopped) return
    try {
      const result = await poll(() => !stopped)
      if (stopped) return
      if (result !== 'following') { stop(result); return }
      failures = 0
    } catch {
      if (stopped) return
      if (++failures >= 2) { stop('manual'); return }
    }
    timer = setTimeout(tick, MONITOR_INTERVAL_MS)
  }

  timer = setTimeout(tick, MONITOR_INTERVAL_MS)
  return stop
}
