// 实时报价（需求文档 14「报价合并」、15.5 订阅式推送）：先取一次快照，再用 SSE 收变动。
// 一次最多 50 只（网关的上限）；页面离开或股票列表变了就断开重连。
// 没拿到的、过期的、出错的如实标出来，不拿昨收或旧价冒充现价（附录 B 第 2 条）。
import { useEffect, useState } from 'preact/hooks'

// 价格显示几位小数：场内基金（ETF、LOF，沪 50–58、深 15–18 开头）到厘，3 位；其余 2 位（开源版加的）
const FUND = /^(sh5[0-8]|sz1[5-8])\d{4}$/
export const priceDigits = (symbol) => (FUND.test(symbol || '') ? 3 : 2)

// seed：已经拿到的报价（通达信模式的启动接口带回来的），有它就不再单独取快照（SSE 连上后也会先推一遍当前值）
export function useQuotes(symbols, seed) {
  const key = (symbols || []).slice(0, 50).join(',')
  const [state, setState] = useState({ quotes: {}, errors: {}, pending: [] })
  useEffect(() => {
    if (!key) { setState({ quotes: {}, errors: {}, pending: [] }); return }
    let closed = false
    let es = null
    const quotes = {}
    const errors = {}
    Object.keys(seed || {}).forEach((s) => { const q = seed[s]; if (q && q.error) errors[s] = q.error; else if (q && q.s) quotes[s] = q })
    const push = () => { if (!closed) setState({ quotes: Object.assign({}, quotes), errors: Object.assign({}, errors), pending: key.split(',').filter((s) => !quotes[s] && !errors[s]) }) }
    if (seed) push()
    else fetch('/api/v1/quotes?symbols=' + key, { credentials: 'same-origin', cache: 'no-store' })
      .then((r) => r.json()).then((o) => {
        Object.keys(o.data || {}).forEach((s) => { quotes[s] = o.data[s] })
        Object.keys(o.errors || {}).forEach((s) => { errors[s] = o.errors[s] })
        push()
      }).catch(() => {})
    if (typeof EventSource !== 'undefined') {
      es = new EventSource('/api/v1/stream/quotes?symbols=' + key)
      es.onmessage = (ev) => {
        let it
        try { it = JSON.parse(ev.data) } catch (e) { return }
        if (!it || !it.s) return
        if (it.error) { errors[it.s] = it.error; delete quotes[it.s] } else { quotes[it.s] = it; delete errors[it.s] }
        push()
      }
    }
    // 页面离开时关掉推送：新版浏览器会把离开的页面整页留在内存里（往返缓存），推送连接不关的话还占着，
    // 同一个网站最多 6 个连接，通达信每切一只股票重开一次页面，几次之后新页面就打不开了（Edge 实测第 8 次卡住）。
    // 从往返缓存回来的页面整页刷新：报价要实时，不拿旧的冒充。
    const onHide = () => { if (es) { es.close(); es = null } }
    const onShow = (e) => { if (e.persisted) location.reload() }
    window.addEventListener('pagehide', onHide)
    window.addEventListener('pageshow', onShow)
    return () => { closed = true; if (es) es.close(); window.removeEventListener('pagehide', onHide); window.removeEventListener('pageshow', onShow) }
  }, [key])
  return state
}

// 报价是否还有效（valid_until 由行情接收进程给出；过了就是过期，不能当现价）
export function fresh(q) {
  return !!q && (!q.valid_until || q.valid_until * 1000 > Date.now())
}

export const PHASE = { live: '盘中', auction: '集合竞价', break: '午间休市', closed: '已收盘' }
