// 消息类别（插件发消息时给的 tag，见 notify/service.py）：标签文字、配色、紧急程度（数字越小越急）。
// 今日总览「今天要处理」和顶栏消息抽屉共用。没给 tag 的按 kind 兜底。
const GROUPS = [
  [['离场', '止损', '清仓'], 'k-sell', 0],
  [['卖点', '卖出', '减仓'], 'k-sell', 1],
  [['预警', '风险', '到价', '异动'], 'k-warn', 2],
  [['买点', '买入', '加仓'], 'k-buy', 3],
  [['信号'], 'k-signal', 4],
  [['计划', '复盘', '尾盘', '报告'], 'k-plan', 5],
  [['账户'], 'k-acct', 6],
]

export function tagOf(m) {
  const t = m.tag || (m.kind === 'account' ? '账户' : m.kind === 'signal' ? '提醒' : '消息')
  for (let i = 0; i < GROUPS.length; i++) {
    if (GROUPS[i][0].indexOf(t) >= 0) return { text: t, cls: GROUPS[i][1], rank: GROUPS[i][2] }
  }
  return { text: t, cls: 'k-other', rank: 7 }
}

// 未读在前，未读里按紧急程度、再按时间新到旧；已读的按时间
export function byUrgency(items) {
  const un = items.filter((x) => !x.read_at).map((x, i) => [x, tagOf(x).rank, i])
  un.sort((a, b) => a[1] - b[1] || a[2] - b[2])
  return un.map((x) => x[0]).concat(items.filter((x) => x.read_at))
}
