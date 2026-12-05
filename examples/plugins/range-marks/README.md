# 波段高低点（示例插件）

K 线主图上标出确认过的波段高点、低点（前后各 5 根里最高、最低），并画出最近 60 根 K 线的最高价、最低价。
支持日线、周线、30 分钟线。只画结构，不给买卖结论。

演示的写法：
- **K 线引擎**（`atlas_examples_range_marks/engine.py`）：在本机插件进程里算，结果是 JSON 能表示的普通结构；
  同样的输入逐字节相同（不用系统时钟、随机数，价格保留 2 位小数）；
- **前端图层**（`web/layer.js`）：只导出 `options`（显示设置，用户在 K 线页「指标」面板里勾）和 `draw(facts, ctx)`，
  返回要画的标记、线、图例，外壳统一画；
- **测试**：手工造的序列、「多给几根 K 线已确认的点不变」、金样（`tests/golden`，`atlas_sdk.testing.write_golden` 生成）。

```
atlas plugin test examples/plugins/range-marks
```

许可证 MIT。
