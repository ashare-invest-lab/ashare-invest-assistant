# 2026-12-11（周五）A 股六大指数全天成交额｜公开网页对照

- 用途：给本机开发组核对 8080 指数成交额字段的单位（IDXUNIT 阶段 B）。只采集公开网页，未调麦蕊，未读取密钥或私有样本。
- 采集时间：2026-12-12 约 04:30–04:50 MST。
- 六指数的确定：tmux/board 分支 docs/tmux/8080-FULLAUDIT-1212/idxunit-phaseb-precheck-ai0.md 没有列出代码。改从 main 代码确定：src/backend/app/ingest/benchmark_close.py 开头写明「six-index updates」，其中 CODES 为 000001.SH、399001.SZ、399006.SZ、000300.SH、000905.SH、000688.SH；src/backend/app/cli/index_bars_backfill.py 的 _resolve_codes 也只允许这 6 个代码。（ingest/index_bars.py 的 APPROVED 另含 000852.SH 中证1000，共 7 个，不属于这六个。）
- 单位说明：中证指数官网 tradingValue 单位为亿元（与其他来源的元值除以 1e8 后四舍五入到 2 位小数一致）；深交所官网、新浪、腾讯、东方财富为元；搜狐为万元。

## 结果表

| 指数代码 | 名称 | 成交额 | 单位 | 来源 URL | 是否两源一致 |
|---|---|---|---|---|---|
| 000001.SH | 上证指数 | 851878483470（=8518.78 亿） | 元 | https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode=000001&startDate=20261211&endDate=20261211 （tradingValue 8518.78 亿元）；腾讯 https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh000001,day,2026-12-11,2026-12-11,3, （851878483470 元）；新浪 https://hq.sinajs.cn/list=sh000001 （851878483471 元）；搜狐 https://q.stock.sohu.com/hisHq?code=zs_000001&start=20261211&end=20261211 （85187848 万元） | 是（中证、腾讯、搜狐一致；新浪差 1 元，属取整） |
| 399001.SZ | 深证成指 | 862334786079（=8623.35 亿） | 元 | 深交所 https://www.szse.cn/api/market/ssjjhq/getHistoryData?cycleType=32&marketId=1&code=399001 （862334786079.0 元）；腾讯 https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sz399001,day,2026-12-11,2026-12-11,3, （862334786079 元）；新浪 https://hq.sinajs.cn/list=sz399001 （862334786078.640 元）；搜狐 https://q.stock.sohu.com/hisHq?code=zs_399001&start=20261211&end=20261211 （86233480 万元） | 是 |
| 399006.SZ | 创业板指 | 深交所口径 391944805816（=3919.45 亿）；行情商口径 388032166343（=3880.32 亿） | 元 | 深交所 https://www.szse.cn/api/market/ssjjhq/getHistoryData?cycleType=32&marketId=1&code=399006 （391944805816.0 元，成交量 173531788）；深交所分时 https://www.szse.cn/api/market/ssjjhq/getTimeData?marketId=1&code=399006 （日成交额同上，241 个分钟额求和相等）；搜狐 https://q.stock.sohu.com/hisHq?code=zs_399006&start=20261211&end=20261211 （39194480 万元，成交量 173531792）；腾讯 https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sz399006,day,2026-12-11,2026-12-11,3, （388032166343 元，成交量 165702715）；新浪 https://hq.sinajs.cn/list=sz399006 （388032166342.590 元） | **否**：深交所与搜狐一致，腾讯与新浪一致，两组相差约 39.13 亿元（约 1.0%），成交量也不同。**创业板指标「未验证」**，比对时须两种口径分别列出 |
| 000300.SH | 沪深300 | 469911555008（=4699.12 亿） | 元 | 中证 https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode=000300&startDate=20261211&endDate=20261211 （4699.12 亿元）；东方财富 https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=1.000300&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61&klt=101&fqt=0&beg=20261210&end=20261211 （469911555007.80 元）；腾讯 https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh000300,day,2026-12-11,2026-12-11,3, （469911555008 元）；新浪 https://hq.sinajs.cn/list=sh000300 （469911555008 元）；搜狐 https://q.stock.sohu.com/hisHq?code=zs_000300&start=20261211&end=20261211 （46991156 万元） | 是 |
| 000905.SH | 中证500 | 336650518647（=3366.51 亿） | 元 | 中证 https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode=000905&startDate=20261211&endDate=20261211 （3366.51 亿元）；腾讯 https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh000905,day,2026-12-11,2026-12-11,3, （336650518647 元）；新浪 https://hq.sinajs.cn/list=sh000905 （336650518647 元）；搜狐 https://q.stock.sohu.com/hisHq?code=zs_000905&start=20261211&end=20261211 （33665052 万元） | 是 |
| 000688.SH | 科创50 | 134881270009（=1348.81 亿） | 元 | 中证 https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode=000688&startDate=20261211&endDate=20261211 （1348.81 亿元）；腾讯 https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh000688,day,2026-12-11,2026-12-11,3, （134881270009 元）；新浪 https://hq.sinajs.cn/list=sh000688 （134881270009 元）；搜狐 https://q.stock.sohu.com/hisHq?code=zs_000688&start=20261211&end=20261211 （13488127 万元） | 是 |

## 备注

1. 上交所官网行情接口 yunhq.sse.com.cn 从本机连接失败（连接被断开），所以上证指数、科创50 没有取到上交所官网原值；改用中证指数官网（指数编制方）加腾讯、新浪、搜狐交叉核对。上交所 query.sse.com.cn 的成交概况只有市场或板块合计，按预检要求不能拿来代替指数数据，未采用。
2. 东方财富 push2his 接口只有沪深300 一次请求成功，之后连接均被断开，其余 5 个指数没有东方财富数据。
3. 国证指数网 https://hq.cnindex.com.cn/market/market/getIndexDailyDataWithDataFormat?indexCode=399006&startDate=2026-12-10&endDate=2026-12-11&frequency=day 返回 399006 的 amount 为 1784.06、399001 为 4558.08，与上面任何口径都对不上，单位不明，未采用。
4. 腾讯行情快照时间戳为 20261211161427，新浪为 2026-12-11 15:43，均为 12-11 收盘后的数据。
5. 来源响应 SHA-256（采集时保存的响应原文）：
   - 中证 000001：132d6666f086ee562dcdca01804814e42465902bbbe8c78ec502e37435c1313a
   - 中证 000300：c6c2aa1a1a0d829d98bd06d3ef35da90d77af841285976421229dcf756ab6128
   - 中证 000905：2ddf7393cc5c59ca60eb17d422708e1b430173e9e250510433ca19581d222038
   - 中证 000688：5092e20b467b924fe6a7b3f67d05012af1a1ff00091aea527927587b87588d2d
   - 深交所日线 399001：656044b0dbe3cb76a11689244efe95a98abe487f9163ba1b251ed1839805995a
   - 深交所日线 399006：be39bf2e39f6dab4d1379c2fcafb45114f77d14f00d32bae12c01a621c4998b2
6. 结论：6 个指数都查到了数；其中 5 个多源一致。创业板指有两种口径，标「未验证」。按预检规则，倍率不唯一即拒绝；若 6/6 同时满足的判定受创业板指影响，应分别用两种口径试算，并在结论中说明。
