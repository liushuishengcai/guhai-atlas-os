// 开源版加的（O4 第 2 批）：拷自平台 pages/sub-switch.jsx；接口改成本地网关转发的 /api/v1/signals/works/{id}/sub（订阅只限本机），
// 积分在平台账号上：「去充值」打开平台网页的积分页（marketUrl）。
// 策略订阅开关（2026-12-01 用户定，需求文档 10.9）：只有上架成作品的策略能订阅（自己的也一样）；
// 一个开关打开 / 关掉盘中推送（每个交易日 14:40 前推送当天 14:30 的调仓），打开、关掉都先弹提示；
// 没有使用期时打开要选天数、付积分（只能用普通积分），积分不够提示去充值；可以勾选「到期自动续订」，积分不够时到期前两天会发消息提醒。
// 用在作品页、策略中心「我的 → 每天调仓」、策略市场卡片上。接口：GET/POST /api/v1/works/{id}/sub（creation/subs.py）。
import { useState } from 'preact/hooks'
import { authApi } from '../lib/auth.js'
import { marketUrl } from '../lib/market.js'
import { newIdem, pts, withConsent } from '../lib/billing.js'
import { Button, Modal, confirmDialog, toast } from '../ui/index.jsx'

const ymd = (s) => (s ? s.slice(5) : '')

// 没有使用期时打开：选天数、看积分够不够、勾自动续订
function BuyDialog({ st, onClose, onDone }) {
  const tiers = (st.price && st.price.per_day) || []
  const [days, setDays] = useState(tiers.length ? tiers[0].days : 0)
  const [auto, setAuto] = useState(false)
  const [busy, setBusy] = useState(false)
  const opt = tiers.filter((o) => o.days === days)[0]
  const short = opt && st.balance < opt.points
  const ok = () => {
    setBusy(true)
    withConsent(() => authApi.post('/api/v1/signals/works/' + st.work_id + '/sub', { on: true, days: days, auto_renew: auto, idem: newIdem() }))
      .then((r) => { toast('已订阅「' + st.name + '」到 ' + (r.until || '') + '：每个交易日 14:40 前推送当天调仓' + (r.auto_renew ? '，到期自动续订' : '')); onDone(r) })
      .catch((e) => toast(e.code === 'insufficient' ? '积分不够，请先充值（找管理员兑换积分）' : e.message)).then(() => setBusy(false))
  }
  const sellable = st.price && st.price.sellable && tiers.length
  return (
    <Modal open title={'订阅「' + st.name + '」'} onClose={onClose}
      footer={<span class="row hs-2"><Button onClick={onClose}>取消</Button>{sellable ? <Button kind="primary" disabled={busy || !opt || short} onClick={ok} data-sub-confirm>订阅并打开推送</Button> : null}</span>}>
      {!sellable ? <div class="small">{st.price && st.price.problems.length ? st.price.problems.join('；') : '作者还没有开放订阅。'}</div> : <div class="vs-3" data-sub-dialog>
        <div class="small">每个交易日 14:40 前，把这个策略当天 14:30 的调仓（卖出、买入、价格、股数）推给你，赶在收盘前跟着操作；订阅期间能看当前持仓和全部交易。
          会员也要单独订阅；积分全部给作者。今天算第 1 天。</div>
        <div class="row wrap hs-2">{tiers.map((o) => <label class={'sub-tier' + (o.days === days ? ' on' : '')} data-sub-days={o.days}>
          <input type="radio" name="sub-days" checked={o.days === days} onChange={() => setDays(o.days)} /> {o.days} 天 · {pts(o.points)} 积分</label>)}</div>
        <label class="small row hs-1" data-sub-auto-pick><input type="checkbox" checked={auto} onChange={(e) => setAuto(e.currentTarget.checked)} />到期自动续订（同样的天数；积分不够时到期前两天发消息提醒）</label>
        <div class={'small ' + (short ? 'err-text' : 'muted')} data-sub-balance>你的普通积分：{pts(st.balance)}{short ? '，不够订阅这一档。' : ''}
          {short ? <a href={marketUrl('/#/wallet')} target="_blank" rel="noopener"> 去平台充值</a> : null}</div>
      </div>}
    </Modal>
  )
}

// st：/works/{id}/sub 的状态；列表里的不全（没有价格、积分），点的时候再取一次。compact：卡片、表格里用（不写说明文字）
export function SubControl({ st, onChanged, compact }) {
  const [buy, setBuy] = useState(null)
  const [busy, setBusy] = useState(false)
  const full = () => (st.price !== undefined || st.author || st.free ? Promise.resolve(st) : authApi.get('/api/v1/signals/works/' + st.work_id + '/sub'))
  const post = (body, msg) => {
    setBusy(true)
    return authApi.post('/api/v1/signals/works/' + st.work_id + '/sub', body).then((r) => { toast(msg(r)); onChanged && onChanged(r) })
      .catch((e) => toast(e.message)).then(() => setBusy(false))
  }
  const turnOn = () => full().then((s) => {
    if (s.author) {
      return confirmDialog({ title: '打开推送', body: '每个交易日 14:40 前把「' + s.name + '」当天 14:30 的调仓推给你。你自己上架的策略，不收费。', ok: '打开' })
        .then((y) => y && post({ on: true }, () => '已打开推送：每个交易日 14:40 前推给你'))
    }
    if (s.free) {                       // 不用付的（服务器判断，界面上不写原因）：直接打开
      return confirmDialog({ title: '打开推送', body: '打开后每个交易日 14:40 前把「' + s.name + '」当天 14:30 的调仓推给你，随时可以关掉。', ok: '打开' })
        .then((y) => y && post({ on: true }, () => '已打开推送：每个交易日 14:40 前推给你'))
    }
    if (s.until) {
      return confirmDialog({ title: '打开推送', body: '订阅到 ' + s.until + ' 还有效，打开后每个交易日 14:40 前推送当天调仓，不用再付积分。', ok: '打开' })
        .then((y) => y && post({ on: true }, () => '已打开推送'))
    }
    setBuy(s)
  }).catch((e) => toast(e.message))
  const turnOff = () => confirmDialog({ title: '关闭推送', danger: true, ok: '关闭',
    body: st.author || st.free ? '关闭后 14:40 不再把「' + st.name + '」的调仓推给你，随时可以再打开。'
      : '关闭后不再推送「' + st.name + '」的调仓，也不会自动续订。已付的积分不退；到期（' + st.until + '）前随时可以再打开，不用再付。' })
    .then((y) => y && post({ on: false }, () => '已关闭推送'))
  const setAuto = (v) => full().then((s) => {
    const tiers = (s.price && s.price.per_day) || []
    const plan = tiers.filter((o) => o.days === s.plan_days)[0] || tiers[0]
    if (v && !plan) { toast('作者没有开放订阅档位，不能自动续订'); return }
    const body = v ? '到期（' + s.until + '）那天自动续 ' + plan.days + ' 天，扣 ' + pts(plan.points) + ' 积分（普通积分）。你现在有 ' + pts(s.balance) + ' 积分'
      + (s.balance < plan.points ? '，不够续一次，请先充值；积分不够时到期前两天会发消息提醒。' : '；积分不够时到期前两天会发消息提醒。')
      : '取消后到期不再自动续，推送到 ' + s.until + ' 为止。'
    return confirmDialog({ title: v ? '开启自动续订' : '取消自动续订', body: body, ok: v ? '开启' : '取消自动续订' })
      .then((y) => y && post(v ? { auto_renew: true, days: plan.days } : { auto_renew: false }, () => (v ? '已开启自动续订' : '已取消自动续订')))
  }).catch((e) => toast(e.message))
  return (
    <span class={'sub-ctl' + (compact ? ' compact' : '')} data-sub-ctl={st.work_id} data-sub-on={st.on ? '1' : '0'} onClick={(e) => e.stopPropagation()}>
      {/* 点了先不切换（preventDefault），确认、付完积分后按服务器返回的状态画 */}
      <label class="row hs-2 sub-sw" title={st.on ? '点一下关闭推送' : '点一下打开推送'}><span class="switch"><input type="checkbox" checked={!!st.on} disabled={busy}
        onClick={(e) => { e.preventDefault(); if (!busy) { if (st.on) turnOff(); else turnOn() } }} /><span /></span>
        <b class="small">{st.on ? '推送已开' : st.until ? '推送已关' : '订阅'}</b></label>
      {st.author ? <span class="small muted">自己上架的 · 免费</span>
        : st.until ? <span class="small muted">到 {ymd(st.until)}</span> : null}
      {!st.author && st.until && st.on ? <label class="small sub-auto" data-sub-auto><input type="checkbox" checked={!!st.auto_renew} disabled={busy}
        onClick={(e) => { e.preventDefault(); if (!busy) setAuto(!st.auto_renew) }} />自动续订</label> : null}
      {buy ? <BuyDialog st={buy} onClose={() => setBuy(null)} onDone={(r) => { setBuy(null); onChanged && onChanged(r) }} /> : null}
    </span>
  )
}
