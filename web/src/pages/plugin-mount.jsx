// 开源版加的（O2 第 3 批 3c）：插件页面的挂载，工作台（pages/plugins.jsx 的 PluginPage）和通达信模式（tdx-main.jsx）共用。
//
// mountPage、unmountPage、COMPONENTS 原来在 plugins.jsx 里（拷自平台 web/src/pages/plugins.jsx，提交 2d95cad），挪到这里是为了
// 通达信的轻量入口不用把「我的插件」整页打进包里。对照平台更新时，平台 plugins.jsx 里的 mountPage 改动要改到这里。
// 本地版对平台的改动：ctx 去掉计费、管理员重跑；data、run / runStatus / lastRun 接本机接口；加了 symbol、tdx、jump（见下）。
//
// 插件页面约定（page 类型）：前端模块 export function mount(el, ctx) { ...; return 卸载函数 }。
// ctx：plugin { id, name, version }、page { id, title }、me、api.get / post / del、data、run / runStatus / lastRun、
//      ui（Preact 和组件库）、navigate、header、embed / embedded、mobile，以及开源版加的：
//      - tdx：是不是在通达信版面的网页单元里打开的（/tdx?page=…）；
//      - symbol：通达信里当前的股票（sh600519 这样的代码；工作台里是 null）。通达信切股票时整页重开，mount 会再调一次；
//      - jump(代码)：通达信里让通达信切到这只；工作台里打开这只的 K 线页。
import { h, render, Fragment } from 'preact'
import { useEffect, useMemo, useRef, useState } from 'preact/hooks'
import * as UI from '../ui/index.jsx'
import { auth, authApi } from '../lib/auth.js'
import { loadData } from '../lib/billing.js'
import { tdxJump } from '../lib/tdx.js'

export const COMPONENTS = {}
Object.keys(UI).forEach((k) => { if (/^[A-Z]/.test(k) || k === 'toast' || k === 'confirmDialog' || k === 'tone') COMPONENTS[k] = UI[k] })

// 工作台里的默认环境；通达信模式传 { tdx: true, symbol, navigate, jump }
const WORKBENCH = {
  tdx: false,
  symbol: null,
  navigate: (hash) => { location.hash = hash },
  jump: (symbol) => { location.hash = '#/kline?symbol=' + encodeURIComponent(symbol) },
}

// 挂载一个插件页面：import 插件的 web 入口，调 mount(el, ctx)。st = { alive, subs, off }（卸载时用）；
// header 为 null 表示嵌在别的插件页面里（embed，没有页头，ctx.embedded = true）；env 见上（不给就是工作台）
export function mountPage(info, el, st, header, env) {
  const e = env || WORKBENCH
  const url = '/plugins/' + info.plugin + '/' + info.entry + '?v=' + encodeURIComponent(info.version)
  return import(/* @vite-ignore */ url).then((mod) => {
    if (!st.alive) return
    if (!mod || typeof mod.mount !== 'function') throw new Error('插件页面没有导出 mount(el, ctx)')
    st.off = mod.mount(el, {
      plugin: { id: info.plugin, name: info.name, version: info.version },
      page: { id: info.page, title: info.title },
      me: auth.me,
      api: { get: authApi.get, post: authApi.post, del: authApi.del },
      // 插件自己的数据函数（清单 provides.data）：插件子进程里算。返回 { value, cached, billing }（本机不计费）
      data: (id, params) => loadData(info.plugin, id, params),
      // 用户自己运行插件的任务（清单 job.on_demand）：本机起一个任务进程只跑这一轮。run → {id, state}；runStatus(id)；lastRun(任务) → 最近一次或 null
      run: (job, params) => authApi.post('/api/v1/plugin-runs/' + info.plugin + '/' + job, { params: params || {} }),
      runStatus: (id) => authApi.get('/api/v1/plugin-run/' + id),
      lastRun: (job) => authApi.get('/api/v1/plugin-runs/' + info.plugin + '/' + job + '/last').then((o) => o.run),
      ui: { h: h, render: render, Fragment: Fragment, useState: useState, useEffect: useEffect, useRef: useRef, useMemo: useMemo, components: COMPONENTS },
      navigate: e.navigate,
      header: (o) => { if (st.alive && header) header(o) },
      embedded: !header,
      // 嵌入别的插件的页面：embed(插件 id, 页面 id, 元素) → Promise<true | false>（没装那个插件给 false、什么都不画）
      embed: (pid, pageId, target) => authApi.get('/api/v1/me/plugins/' + pid + '/pages/' + pageId).then((sub) => {
        if (!st.alive) return false
        const s2 = { alive: true, subs: [] }
        st.subs.push([s2, target])
        return mountPage(sub, target, s2, null, e).then(() => true)
      }, () => false),
      mobile: window.matchMedia ? window.matchMedia('(max-width: 760px)').matches : false,
      tdx: e.tdx,
      symbol: e.symbol,
      jump: e.jump,
    })
  })
}

export function unmountPage(st, el) {
  st.alive = false
  st.subs.forEach((x) => unmountPage(x[0], x[1]))
  try { if (typeof st.off === 'function') st.off() } catch (e) { /* 插件自己的卸载出错不影响外壳 */ }
  render(null, el); el.innerHTML = ''
}

// 通达信模式的环境：跳转离开通达信的轻量页、回到工作台；jump 让通达信切股票（不在通达信里时打开工作台的 K 线页）
export function tdxEnv(symbol) {
  return {
    tdx: true,
    symbol: symbol || null,
    navigate: (hash) => { location.href = '/' + (hash.charAt(0) === '#' ? hash : '#' + hash) },
    jump: (s) => { if (!tdxJump(s)) location.href = '/#/kline?symbol=' + encodeURIComponent(s) },
  }
}

// 通达信版面网页单元里打开插件页面的地址（「我的插件」里给用户复制）。通达信切股票时会带上 code、sc 重开网页
export function tdxPageUrl(origin, plugin, page) {
  return origin + '/tdx?page=' + plugin + '/' + page
}
