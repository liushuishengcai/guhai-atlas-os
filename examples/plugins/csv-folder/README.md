# CSV 文件夹（示例数据源）

从你电脑上一个文件夹里的 CSV 文件读日线、5 分钟线和证券表。没有通达信、数据从别处导出时，用它建 K 线库。

文件夹里放（UTF-8，Excel 另存的带 BOM 也行）：

| 文件 | 列 | 说明 |
|---|---|---|
| `<代码>.csv`（如 `sh600519.csv`） | `date,open,high,low,close,volume,amount` | 日线，不复权，日期升序；volume 按股、amount 按元。**要有上证指数 `sh000001.csv`**（交易日历按它） |
| `5m/<代码>.csv`（可选） | `time,open,high,low,close,volume,amount` | 5 分钟线，time 写收线时刻「2025-01-02 09:35」（北京时间） |
| `securities.csv`（可选） | `symbol,name,kind,industry,list_date` | 证券表；没有时名称先用代码 |

用法：装好后到「本机设置 · 数据源插件」填文件夹、点「试一下」，再到「K 线数据」里把数据来源选成它，点「重新建库」。
K 线按不复权显示（CSV 里没有除权数据）。某个文件有空值、不是数字的，这一只整只不用，原因写在建库结果里，不补零。

演示的写法：数据源的清单（`serves`、设置项 `fields`）、按 `ctx.params["what"]` 分别返回、`ctx.settings` 读设置、
「缺数据如实报错不补零」、用 `atlas_sdk.testing.Plugin.datasource` 按框架的核对规则测返回值。

许可证 MIT。
