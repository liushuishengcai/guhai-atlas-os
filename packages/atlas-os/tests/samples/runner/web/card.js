// 卡片：export function mount(el, ctx)；ctx.value 是清单 card.data 指的数据函数（hello）的结果
export function mount(el, ctx) {
  const v = ctx.value || {}
  el.textContent = '数据函数 hello 返回 ' + (v.items || []).length + ' 项：' + (v.items || []).join('、')
}
