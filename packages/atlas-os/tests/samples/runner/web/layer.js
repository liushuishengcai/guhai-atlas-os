// 图层：export function draw(facts, ctx) → { lines, boxes, markers, legend }；facts 是引擎（demo_runner.engine:compute）的结果
export function draw(facts, ctx) {
  return { lines: [], legend: [[true, ctx.theme && ctx.theme.text, '最新收盘 ' + facts.last + '（' + facts.n + ' 根）']] }
}
