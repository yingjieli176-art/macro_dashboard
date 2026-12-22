# Source update timing

Daily market/interest-rate data is overdue after two weekdays, rather than seven.
Weekly WALCL/reserve-balance sources retain a ten-calendar-day deadline.
Monthly HK monetary statistics use the end of the following publication cycle plus one day.
These rules detect delay; they do not claim a successful HTTP response contains the newest published value.
Charts always show actual observation dates and never synthesize a more recent date.

GitHub scheduled runs were observed starting over four hours after their configured time on 2026-10-20.
Source jobs now have several non-round-minute catch-up opportunities after publication, including next-morning US retries.
GitHub schedules remain best-effort, not a guaranteed service-level deadline.
Repeated jobs start from current main, preserve concurrent updates, and never cancel a publisher already running.

The daily HKMA updater retains history, refreshes a 30-day overlap in parallel, and requests the original endpoint before the relay.
Failure of an individual history endpoint does not prevent a current HKAB fixing from being saved.
Failures remain visible as Actions warnings and source_errors; good historical observations are preserved.
The monthly monetary backup preserves verified main-snapshot updates even if its independent live request times out.
TGA runtime snapshots are rechecked after six hours instead of waiting 72 hours.

Post-publish checks validate the relevant per-field observation dates, after saving any good updates.
The independent source audit runs every three hours and requires all four Hong Kong market series.
An old daily value cannot be made current by a new download timestamp or null observation.

Validation: full production regression suite and browser checks run on the pull request.

Daily Treasury nominal/real constant-maturity yields and Cboe VIX/VIX3M/GVZ closes now try the original publisher before FRED's mirror, preserving the same series definition and source date. FRED remains a fallback.

The dashboard uses one primary publisher or data channel per series. Its release schedule defines the expected observation date. The chart view, scheduled collectors and source check prefer the same primary path when the publisher exposes an original feed. A same-definition mirror or a previously verified snapshot can keep a chart accessible during an outage. Separately defined references retain their own source labels.

The source check records the actual endpoint that returned the observation. Schedules and fallback copies never advance the observation date. Multiple hostnames of one provider are alternate transports. A newer date from a differently defined instrument does not replace the original series.

### 2026-12-22：图 4、5、6、7、9 时效修正

- Cboe 收盘 CSV 从两个官方 CDN 比较已完成观测日，必要时补取经相同指数标识及交叠收盘验证的日线；审计与采集共用同一通道。不同风险指数不可相互替代。
- 期权成交量报告按日期获取；各分类独立核对成交量与 P/C，SPX+SPXW 仍须在 SPXO 扩展后与 OCC 清算量核对，不以全指数、持仓量或期权链代替。未获数据保留缺失。审计不把只有分类数据的报告认作 SPX P/C 已更新。
- Brent/WTI 仍使用 EIA 原始现货基准（FRED 同序列备援）。它们是日度观察、通常按周批次发布；不把每日快照新闻、期货或非同口径数据拼接。
- CFTC ES/NQ 杠杆基金空头按官方 2026 年末新日程每周两次公布；页面增量检查，不再因旧仓位不足一周而跳过。保留统计日和发布日区别。
- 关键风险采集不再依赖不相关的其他采集成功/完成；全源审计等待相关采集完成。同一指标的实际观测日、源站核对时间、状态分别显示。
