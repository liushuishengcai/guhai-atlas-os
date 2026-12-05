// 计费的前端公共部分（需求文档第 3 节）：请求编号（幂等键）、需要同意协议时弹窗、插件按次扣费的确认弹窗。
// 积分 10 = 1 元。所有扣费请求带 idem：每次点击生成一个，网络重试用同一个，服务端保证不重复扣。
import { h, render } from 'preact'
import { useState } from 'preact/hooks'
import { authApi, consent } from './auth.js'
import { Button, Input, Modal, Switch } from '../ui/index.jsx'

export function newIdem() {
  const a = new Uint8Array(12)
  ;(window.crypto || window.msCrypto).getRandomValues(a)
  return Array.prototype.map.call(a, (x) => ('0' + x.toString(16)).slice(-2)).join('')
}

export const pts = (n) => (n == null ? '--' : Number(n).toLocaleString('zh-CN'))
export const yuan = (points) => (points / 10).toLocaleString('zh-CN', { minimumFractionDigits: 0, maximumFractionDigits: 2 })
export const SUBTYPE = { bound: '绑定积分', normal_exchange: '普通积分（兑换）', normal_earned: '普通积分（赚取）' }
export const SOURCE = { grant: '赠送', exchange: '兑换', earn: '赚取', spend: '消费', refund: '退款', withdraw: '提现', settle: '结算', admin_adjust: '管理员调整' }
export const UNIT = { symbol_day: '每只股票每天', call: '每次调用', run: '每次运行', content: '每份内容' }
// 四种计量单位怎么算一次（需求文档 3.4.2）：插件详情「按次」一行和扣费确认框里显示
export const UNIT_HINT = {
  symbol_day: '按股票按天算：当天第一次在某只股票上用计 1 次，同一只股票当天再打开、刷新、在行情软件里来回切换都不再扣，换一只股票另算',
  call: '按你点的次数算：每主动点一次（例如「诊断」「开始研究」）计 1 次，不管看几只股票、结果有多长',
  run: '按执行次数算：每选一次股、定时任务每执行一轮计 1 次（你设的自动运行也算）',
  content: '按内容份数算：每份报告或研究结果第一次打开计 1 次，之后反复看不再扣，别人也在看不影响你',
}

// 弹一个对话框，返回 Promise（关掉时 resolve(null)）
function dialog(render_) {
  return new Promise((resolve) => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const done = (v) => { render(null, host); host.remove(); resolve(v) }
    render(h(render_, { done: done }), host)
  })
}

// 服务端要求先同意协议（409 consent_required）：弹窗勾选 → 记录同意 → 重试。用户取消返回 null。
// 开源版加的：协议全文的地址用市场给的 url（市场网页上的协议页）
export function withConsent(fn) {
  return fn().catch((e) => {
    if (e.code !== 'consent_required' || !e.docs) throw e
    return dialog(function ConsentDialog({ done }) {
      const [ok, setOk] = useState({})
      const keys = Object.keys(e.docs)
      const all = keys.every((k) => ok[k])
      return h(Modal, { open: true, title: '请先阅读并同意', onClose: () => done(false), footer: [
        h(Button, { onClick: () => done(false) }, '取消'),
        h(Button, { kind: 'primary', disabled: !all, 'data-consent-ok': '1', onClick: () => {
          const agreed = {}; keys.forEach((k) => { agreed[k] = e.docs[k].version })
          consent(agreed).then(() => done(true), () => done(false))
        } }, '同意并继续')] },
      h('div', { class: 'vs-2' }, keys.map((k) => h('label', { class: 'row hs-2 small' },
        h('input', { type: 'checkbox', checked: !!ok[k], onChange: (ev) => setOk(Object.assign({}, ok, { [k]: ev.currentTarget.checked })) }),
        h('span', null, '我已阅读并同意', h('a', { href: e.docs[k].url || '#/docs/' + k, target: '_blank', rel: 'noopener' }, '《' + e.docs[k].title + '》'),
          h('span', { class: 'muted' }, '（' + e.docs[k].version + '）'))))))
    }).then((agreed) => (agreed ? fn() : null))
  })
}

// 安装插件（连同依赖）。插件申请了个人数据或发消息的权限时，服务端返回 409 grant_required：
// 弹窗逐条列出每个插件要什么，用户勾选同意后带上 grant 再装；取消返回 null。
// 收费插件先购买再安装（2026-11-28）：按天的买天数（买完直接装）；只按次收费的选「按次付费」，用的时候再扣，
// 默认每次使用前确认；自动扣费要用户自己勾，勾的时候写清楚风险和每天上限。返回 true（可以接着装）、false（取消）
function purchaseDialog(need) {
  return dialog(function BuyDialog({ done }) {
    const [busy, setBusy] = useState('')
    const [perUse, setPerUse] = useState({})            // 选了按次付费的插件 → { auto, cap }
    const [bought, setBought] = useState({})            // 已经买了天数的插件
    const ready = (b, p) => need.every((n) => b[n.plugin] || p[n.plugin])
    const buy = (n, o) => {
      setBusy(n.plugin)
      withConsent(() => authApi.post('/api/v1/me/plugins/' + n.plugin + '/buy', { days: o.days, idem: newIdem() }))
        .then((r) => {
          if (!r) return
          const b = Object.assign({}, bought, { [n.plugin]: r.until || true })
          setBought(b)
          if (ready(b, perUse)) done({ perUse: perUse })          // 都买好了：直接装
        })
        .catch((e) => alert(e.code === 'insufficient' ? (n.platform ? '积分不足：请先充值或获取积分' : '普通积分不足：请找管理员兑换积分（绑定积分不能买第三方插件）') : e.message))
        .then(() => setBusy(''))
    }
    const setPU = (pid, v) => setPerUse(Object.assign({}, perUse, { [pid]: v }))
    return h(Modal, { open: true, title: '收费插件：先购买再安装', onClose: () => done(null), footer: [
      h(Button, { onClick: () => done(null) }, '取消'),
      h(Button, { kind: 'primary', 'data-buy-continue': '1', disabled: !ready(bought, perUse), onClick: () => done({ perUse: perUse }) }, '安装')] },
    h('div', { class: 'vs-3', 'data-buy-dialog': '1' },
      need.map((n) => h('div', { class: 'vs-2', 'data-buy-plugin': n.plugin },
        h('div', null, h('b', null, '「' + n.name + '」'), bought[n.plugin] ? h('span', { class: 'small' }, '　已购买，到 ' + bought[n.plugin]) : null),
        !n.sellable ? h('div', { class: 'small muted' }, '暂时不能购买：' + (n.problems || []).join('；')) : null,
        n.per_day && n.per_day.length ? h('div', { class: 'row wrap hs-2' }, h('span', { class: 'small' }, '按天（期间不限次）：'),
          n.per_day.map((o) => h(Button, { size: 'sm', disabled: !!busy || !n.sellable, 'data-buy-days': o.days, onClick: () => buy(n, o) },
            '买 ' + o.days + ' 天 · ' + pts(o.points) + ' 积分'))) : null,
        n.per_use ? h('div', { class: 'vs-1' },
          h('label', { class: 'row hs-2 small' }, h('input', { type: 'checkbox', 'data-buy-peruse': n.plugin, checked: !!perUse[n.plugin],
            onChange: (ev) => setPU(n.plugin, ev.currentTarget.checked ? { auto: false, cap: n.per_use.price * 10 } : null) }),
            h('span', null, '按次付费：' + (n.ai_points ? '合计 ' + (n.per_use.price + n.ai_points) + ' 积分 / ' + (UNIT[n.per_use.unit] || n.per_use.unit) + '（调用 ' + n.per_use.price + ' + AI 算力 ' + n.ai_points + '）'
              : n.per_use.price + ' 积分 / ' + (UNIT[n.per_use.unit] || n.per_use.unit)) + '，用的时候才扣')),
          perUse[n.plugin] ? h('div', { class: 'vs-1', style: { paddingLeft: '22px' } },
            h(Switch, { checked: perUse[n.plugin].auto, label: '自动扣费（默认关）', onChange: (v) => setPU(n.plugin, Object.assign({}, perUse[n.plugin], { auto: v })) }),
            perUse[n.plugin].auto ? h('div', { class: 'small notice warning' }, '打开后使用时不再逐次确认、直接扣积分，每天最多扣 ',
              h(Input, { type: 'number', min: '1', value: String(perUse[n.plugin].cap), style: { width: 80 },
                onInput: (e) => setPU(n.plugin, Object.assign({}, perUse[n.plugin], { cap: parseInt(e.currentTarget.value, 10) || 0 })) }),
              ' 积分；随时可以在插件详情里关掉') : h('div', { class: 'small muted' }, '每次使用前弹窗确认价格')) : null) : null)),
      h('div', { class: 'small muted' }, (need.every((n) => n.platform) ? '系统自带插件可用绑定积分和充值积分购买' : '第三方插件只能用充值/赚取的普通积分购买，系统自带插件可用绑定积分') + '。会员使用全部插件不扣插件费。')))
  })
}

export function installPlugin(pid, extra) {
  const post = (grant) => authApi.post('/api/v1/me/plugins/' + pid, Object.assign({}, extra || {}, grant ? { grant: grant } : {}))
  return post(null).catch((e) => {
    const buyNeed = e.code === 'need_purchase' && e.detail && e.detail.need
    if (buyNeed) {
      return purchaseDialog(buyNeed).then((r) => {
        if (!r) return null
        const ids = Object.keys(r.perUse || {}).filter((k) => r.perUse[k])
        const prefs = ids.filter((k) => r.perUse[k].auto && r.perUse[k].cap > 0)
          .map((k) => authApi.post('/api/v1/me/plugins/' + k + '/billing-prefs', { auto: true, daily_cap: r.perUse[k].cap }))
        return Promise.all(prefs).then(() => installPlugin(pid, Object.assign({}, extra || {}, { per_use: ids })))
      })
    }
    const need = e.code === 'grant_required' && e.detail && e.detail.need
    if (!need) throw e
    return dialog(function GrantDialog({ done }) {
      const [ok, setOk] = useState(false)
      return h(Modal, { open: true, title: '安装前请确认授权', onClose: () => done(false), footer: [
        h(Button, { onClick: () => done(false) }, '取消'),
        h(Button, { kind: 'primary', disabled: !ok, 'data-grant-ok': '1', onClick: () => done(true) }, '同意并安装')] },
      h('div', { class: 'vs-2' },
        need.map((n) => h('div', { 'data-grant-plugin': n.plugin },
          h('div', null, h('b', null, '「' + n.name + '」'), ' 需要：'),
          h('ul', { class: 'small', style: { margin: '4px 0 0 18px', padding: 0 } }, n.perms.map((p) => h('li', { 'data-grant': p.key }, p.text))))),
        h('div', { class: 'small muted' }, '只在这个插件里使用，不会给别的插件；卸载插件即收回授权。'),
        h('label', { class: 'row hs-2 small' },
          h('input', { type: 'checkbox', 'data-grant-check': '1', checked: ok, onChange: (ev) => setOk(ev.currentTarget.checked) }),
          h('span', null, '我已了解并同意以上授权'))))
    }).then((agreed) => (agreed ? post(need.reduce((a, n) => a.concat(n.perms.map((p) => p.key)), [])) : null))
  })
}

// 插件按次扣费的确认弹窗（3.4.3）：价格、计量方式、免责提示，可以顺手开自动扣费（带每天上限）
export function confirmCharge(pid, info) {
  return dialog(function ChargeDialog({ done }) {
    const [auto, setAuto] = useState(false)
    const [cap, setCap] = useState(String(Math.max(info.price * 10, info.daily_cap || 0)))
    const title = info.why === 'cap' ? '今天的自动扣费已到上限' : '确认扣费'
    return h(Modal, { open: true, title: title, onClose: () => done(null), footer: [
      h(Button, { onClick: () => done(null) }, '不用了'),
      h(Button, { kind: 'primary', 'data-charge-ok': '1', onClick: () => done({ auto: auto, cap: parseInt(cap, 10) || 0 }) }, '确认使用（' + (info.price + (info.ai_points || 0)) + ' 积分）')] },
    h('div', { class: 'vs-3', 'data-charge-dialog': '1' },
      // AI 类插件：用户看到的是合计（调用费 + AI 算力费，2026-11-28 用户定）；算力费在运行时扣，可以用绑定积分
      info.ai_points ? h('div', { 'data-charge-total': info.price + info.ai_points }, '本次合计 ', h('b', null, (info.price + info.ai_points) + ' 积分'),
        '：调用费 ' + info.price + ' 积分（' + yuan(info.price) + ' 元，' + (UNIT[info.unit] || info.unit) + '）+ AI 算力费 ' + info.ai_points + ' 积分（运行时扣，可用绑定积分；会员先用每月赠送次数）。')
        : h('div', null, '本次使用扣 ', h('b', null, info.price + ' 积分'), '（' + yuan(info.price) + ' 元），计费方式：' + (UNIT[info.unit] || info.unit) + '。'),
      h('div', { class: 'small muted' }, UNIT_HINT[info.unit] || ''),
      info.why === 'cap' ? h('div', { class: 'small' }, '今天已扣 ' + info.spent_today + ' 积分，自动扣费上限 ' + info.daily_cap + ' 积分。') : null,
      h('div', { class: 'small muted' }, (info.platform ? '可用绑定积分或普通积分支付' : '第三方插件只能用普通积分支付') + '；会员使用全部插件不扣费。插件结果依赖数据和算法，可能出错，仅供参考，不构成投资建议。'),
      info.why !== 'cap' ? h('div', { class: 'row wrap hs-2' },
        h(Switch, { checked: auto, onChange: setAuto, label: '以后自动扣费' }),
        auto ? h('span', { class: 'row hs-1 small' }, '每天最多', h(Input, { type: 'number', min: '1', value: cap, style: { width: 90 }, onInput: (e) => setCap(e.currentTarget.value) }), '积分') : null) : null))
  })
}

// 插件报一次使用（插件页面通过 ctx.billing.use 调）。需要确认就弹窗；返回 { ok, charged?, why?, code? }
export function useOnce(pid, key) {
  const call = (confirm, idem) => withConsent(() => authApi.post('/api/v1/me/plugins/' + pid + '/use', { key: key, idem: idem, confirm: confirm }))
  const idem = newIdem()
  return call(false, idem).then((r) => {
    if (!r || r.ok || r.code !== 'confirm') return r || { ok: false, code: 'cancelled' }
    return confirmCharge(pid, r).then((choice) => {
      if (!choice) return { ok: false, code: 'cancelled' }
      const pre = choice.auto && choice.cap > 0 ? authApi.post('/api/v1/me/plugins/' + pid + '/billing-prefs', { auto: true, daily_cap: choice.cap }) : Promise.resolve()
      return pre.then(() => call(true, newIdem())).then((x) => x || { ok: false, code: 'cancelled' })
    })
  })
}

// 插件的数据函数（网关 /api/v1/plugin-data）：要确认扣费时弹窗，确认后带 confirm=1 再取。返回 { value, cached, billing }；取消返回 null
export function loadData(pid, id, params) {
  const idem = newIdem()
  const qs = Object.keys(params || {}).filter((k) => params[k] != null && params[k] !== '').map((k) => encodeURIComponent(k) + '=' + encodeURIComponent(params[k])).join('&')
  const url = (c) => '/api/v1/plugin-data/' + pid + '/' + id + '?idem=' + idem + (qs ? '&' + qs : '') + (c ? '&confirm=1' : '')
  const get = (c) => withConsent(() => authApi.get(url(c)))
  return get(false).catch((e) => {
    if (e.status !== 402 || e.code !== 'confirm') throw e
    return confirmCharge(pid, e.detail).then((choice) => {
      if (!choice) return null
      const pre = choice.auto && choice.cap > 0 ? authApi.post('/api/v1/me/plugins/' + pid + '/billing-prefs', { auto: true, daily_cap: choice.cap }) : Promise.resolve()
      return pre.then(() => get(true))
    })
  })
}

// 取插件结果（K 线图层等，网关 /api/v1/facts）：要扣费时弹确认框，确认后带 confirm=1 再取；算失败的服务端不扣费。
// 返回结果对象；用户取消返回 null；需要按天购买的抛 code=need_purchase。
export function loadFacts(pid, period, symbol, adjust) {
  const idem = newIdem()
  const url = (c) => '/api/v1/facts/' + pid + '/' + period + '/' + symbol + '?adjust=' + adjust + '&idem=' + idem + (c ? '&confirm=1' : '')
  const get = (c) => withConsent(() => authApi.get(url(c)))
  return get(false).catch((e) => {
    if (e.status !== 402 || !e.detail || e.detail.code !== 'confirm') throw e
    return confirmCharge(pid, e.detail).then((choice) => {
      if (!choice) return null
      const pre = choice.auto && choice.cap > 0 ? authApi.post('/api/v1/me/plugins/' + pid + '/billing-prefs', { auto: true, daily_cap: choice.cap }) : Promise.resolve()
      return pre.then(() => get(true))
    })
  })
}
