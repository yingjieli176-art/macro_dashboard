"""Short parenthetical display labels, without changing series identities or data."""
import re
from copy import deepcopy


DISPLAY_UNITS = {
    "pts": "pts", "pp": "%", "bp": "基点", "bps": "基点",
    "×": "×", "x": "x", "%": "%", "value": "数值",
    "USD": "美元", "HKD": "港元", "USD bn": "十亿美元", "USD tn": "万亿美元",
    "HK$ bn": "十亿港元", "USD/t": "美元/公吨", "$/t": "美元/公吨",
    "USD/dmt": "美元/干吨", "$/dmt": "美元/干吨", "US cents/lb": "美分/磅", "¢/lb": "美分/磅",
    "USD/oz": "美元/金衡盎司", "USD/bbl": "美元/桶", "$/bbl": "美元/桶",
    "bbl/t": "桶/公吨", "kt": "千公吨", "USD/JPY": "日元/美元", "USD/HKD": "港元/美元",
}
EXPLICIT_TREASURY_YIELD_LABELS = True
VOLATILITY_PERCENT_NAMES = {"VIX", "VIXEQ", "VIX3M", "DSPX", "Gold Volatility · GVZ"}


def readable_display_text(text):
    """Translate display text only; never use this on series identities."""
    text = str(text)
    for raw, label in sorted(DISPLAY_UNITS.items(), key=lambda item: -len(item[0])):
        # Keep ticker/currency pairs and words intact; units occupy complete
        # dot/newline/parenthesis-delimited fields in axis titles.
        if raw in ("USD/JPY", "USD/HKD", "%"):
            continue
        text = re.sub(r"(?<![\w/])" + re.escape(raw) + r"(?![\w/])", lambda _: label, text)
    text = re.sub(r"\b(?:L|Left)\b", "左轴", text)
    return text


def _series_display_unit(name, title):
    key = re.sub(r"\s*\(R\d+\)$", "", str(name)).strip()
    if key in VOLATILITY_PERCENT_NAMES:
        return "年化波动率（%）"
    unit = title.split(" · ")[-1].strip() if " · " in title else ""
    return DISPLAY_UNITS.get(unit, readable_display_text(unit))


def readable_chart_option(option):
    """Isolated presentation copy: data, keys, scales and zoom stay untouched."""
    result = deepcopy(option)
    for layout in [result, *[item.get("option", {}) for item in result.get("media", [])]]:
        for index, axis in enumerate(layout.get("yAxis", [])):
            axis["name"] = readable_display_text(axis.get("name", ""))
            names = [re.sub(r"\s*\(R\d+\)$", "", s["name"]).strip()
                     for s in result.get("series", []) if s.get("yAxisIndex", 0) == index]
            if names and all(name in VOLATILITY_PERCENT_NAMES for name in names):
                marker = re.search(r"\bR\d+\b", axis["name"])
                side = marker.group() if marker else ("左轴" if index == 0 else f"R{index}")
                axis["name"] = side + ("\n年化%" if "\n" in axis["name"] else " · 年化波动率（%）")
    return result

HINTS = {'IORB': '准备金利率', 'ON RRP': '隔夜逆回购利率', 'EFFR': '联邦基金实际利率', 'SOFR': '隔夜抵押融资利率', 'SRF': '常备回购利率', 'SRF 实际用量': '实际成交金额', '10年期名义收益率（DGS10）': '美国10年期普通国债收益率', '10年期实际收益率（TIPS · DFII10，右轴）': '美国10年期通胀保值国债实际收益率', '10年期盈亏平衡通胀率（BEI · T10YIE，右轴）': '10年期盈亏平衡通胀率', '10Y−2Y': '美国10年减2年国债利差', '30Y−10Y': '美国30年减10年国债利差', 'VIX': '30天预期波动', 'VIXEQ': '成分股预期波动', 'VIX3M': '3个月预期波动', 'VIXEQ/VIX': '个股与指数波动比', 'VIX/VIX3M': '近月与3个月波动比', 'COR3M': '3个月隐含相关性', 'SKEW': '尾部风险指数', 'VVIX': 'VIX自身预期波动', 'VVIX/VIX': '波动指数比', 'VIX9D/VIX': '9天与30天波动比', 'SPX P/C': '看跌与看涨成交量比', 'S&P 500': '标普500', 'SPX（标普500市值加权）': '市值加权标普500', 'RSP（标普500等权ETF）': '标普500等权ETF', '比值：标普500 ÷ 日经225': '美日指数点位比', '分子：标普500（S&P 500）': '美国标普500', '分母：日经225（Nikkei 225）': '日本日经225', 'Nikkei 225': '日经225', 'US−Japan 10Y spread': '美日10年国债利差', 'USD/JPY': '美元兑日元', 'JPY 20-session appreciation': '日元20日升值幅度', 'CFTC JPY speculative net': '日元期货投机净仓', 'US 5Y Real · TIPS': '美国5年实际利率', '沪深300': 'A股大盘指数', '中证1000': 'A股小盘指数', '中证2000': 'A股小微盘指数', 'M2 YoY': '港元M2同比', 'M2 MoM': '港元M2环比', 'Monetary Base YoY': '香港货币基础同比', 'Tencent Price': '腾讯股价', 'HKEX Price': '港交所股价', 'HSTECH Index': '恒生科技指数', 'HSI Index': '恒生指数', 'Closing Aggregate Balance': '银行收市总结余', 'Outstanding EFBN': '未偿外汇基金票据债券', 'EFBN Held by Licensed Banks': '银行持有外汇基金票据债券', '1M HIBOR': '港元1个月拆息', 'O/N HIBOR': '港元隔夜拆息', '3M HIBOR': '港元3个月拆息', 'HKMA Base Rate': '香港基本利率', '1M−3M Spread': '1个月减3个月拆息', 'O/N−3M Spread': '隔夜减3个月拆息', 'USD/HKD': '美元兑港元', 'Gold': '黄金期货', 'Silver': '白银期货', 'Gold/Silver Ratio': '金银比', 'Gold Volatility · GVZ': '黄金预期波动', 'COMEX 库存': '美国铜库存', 'LME 库存': '伦敦铜库存', 'LME 3M 铜价': '伦敦3个月铜价', 'COMEX HG 换算价': '美国铜价换算', 'COMEX−LME 3M 价差': '美国减伦敦铜价', 'WTI 原油': '美国原油期货', '铜油比': '铜价除以油价', 'TC 粗炼费 · 周度': '铜精矿粗炼费', 'RC 精炼费 · 按方法计算 · 周度': '精炼费，TC数值÷10', 'BTC · USD': '比特币', 'ETH · USD · R1': '以太币', 'ETH/BTC 强弱 · R2': '以太币与比特币价格比', 'BTC 30D 实际波动率 · R3': '比特币30日历史波动', 'Net Liquidity': '美元净流动性代理', 'Reserve Balances': '银行准备金余额', 'TGA': '美国财政账户余额'}

HINTS.update({
    "VIX": "标普500未来30天隐含波动率",
    "VIX3M": "标普500未来3个月隐含波动率",
    "DSPX": "标普500成分股隐含离散度",
    "VIXEQ": "标普500成分股篮子30天隐含波动率",
    "VIX/VIX3M": "VIX÷VXV，30天相对3个月隐含波动率",
    "VVIX": "VIX期权反映的VIX自身隐含波动率",
    "VVIX/VIX": "VVIX÷VIX，波动率的波动相对VIX水平",
    "VIX9D/VIX": "VIX9D÷VIX，标普500的9天相对30天隐含波动率",
    "VIXEQ/VIX": "成分股篮子30天隐含波动率÷标普500指数VIX",
    "MOVE/VIX": "债市MOVE指数÷股市VIX指数，同日指数点位比",
    "HY OAS": "美国高收益公司债期权调整利差",
    "IG OAS": "美国投资级公司债期权调整利差",
    "SPX P/C 63D MA": "SPX与SPXW看跌÷看涨成交量比，63交易日均值",
    "SKEW 5D MA": "标普500期权尾部风险指数，5交易日均值",
    "COR3M": "标普500成分股3个月隐含相关性指数",
    "ETH/BTC 强弱 · R2": "ETH价格÷BTC价格，相对强弱",
    "BTC 30D 实际波动率 · R3": "比特币日收益率的30天年化历史波动率",
})


HINTS["VXN−VIX"] = "纳斯达克100 VXN减标普500 VIX，30天隐含波动率差"

def _short_parameter_label(name):
    name = str(name)
    key = re.sub(r"\s*\(R\d+\)$", "", name).strip()
    if name == "ON RRP (R2)":
        return "ON RRP（隔夜逆回购余额）"
    direct = {
        "VIX/VIX3M": "VIX/VXV（" + HINTS["VIX/VIX3M"] + "）",
        "NASDAQ-100": "NASDAQ-100（纳斯达克100）",
        "US 10Y - Japan 10Y": "US 10Y - Japan 10Y（美日10年期国债收益率利差）",
        "JPY 3M": "JPY 3M（日本3个月国库短期证券拍卖收益率）",
        "JPY 10Y": "JPY 10Y（日本10年期国债收益率）",
        "JPY 10Y - JPY 3M": "JPY 10Y−3M（日本国债收益率利差）",
        "US 5Y Real · TIPS": "TIPS（美国5年期通胀保值国债实际收益率）",
        "HY OAS": "HY OAS（美国高收益债利差，%）",
        "NVIDIA 1Y": "NVIDIA 1Y（英伟达违约利差）",
        "10年期名义收益率（DGS10）": "DGS10（美国10年期名义国债收益率）",
        "10年期实际收益率（TIPS · DFII10，右轴）": "DFII10（美国10年期通胀保值国债实际收益率）",
        "10年期盈亏平衡通胀率（BEI · T10YIE，右轴）": "T10YIE（美国10年期盈亏平衡通胀率）",
        "分子：标普500（S&P 500）": "S&P 500（标普500）",
        "分母：日经225（Nikkei 225）": "Nikkei 225（日经225）",
        "比值：标普500 ÷ 日经225": "SPX/Nikkei（标普500点位÷日经225点位）",
        "SPX（标普500市值加权）": "SPX（市值加权标普500）",
        "RSP（标普500等权ETF）": "RSP（标普500等权ETF）",
        "SRF 实际用量": "SRF用量（美联储常备回购实际接受金额）",
        "BTC · USD": "BTC（比特币）", "ETH · USD · R1": "ETH（以太币）",
        "ETH/BTC 强弱 · R2": "ETH/BTC（以太币价格÷比特币价格）",
        "BTC 30D 实际波动率 · R3": "BTC 30D（30天日收益率的年化历史波动率）",
    }
    if key in direct:
        return direct[key]
    if key in ("3M", "2Y", "10Y", "30Y"):
        maturity = {"3M": "3个月", "2Y": "2年期", "10Y": "10年期", "30Y": "30年期"}[key]
        return f"{key}（美国{maturity}国债收益率）"
    if match := re.fullmatch(r"(Japan|China) (2Y|10Y|30Y|10Y−2Y|30Y−10Y)", key):
        return match[1] + " " + match[2] + "（" + {"Japan":"日本", "China":"中国"}[match[1]] + ("国债收益率利差" if "−" in match[2] else "国债收益率") + "）"
    if match := re.fullmatch(r"(NVIDIA|AMD|Alphabet|Microsoft|Oracle) 5Y.*", key):
        company={"NVIDIA":"英伟达", "AMD":"超威半导体", "Alphabet":"谷歌", "Microsoft":"微软", "Oracle":"甲骨文"}[match[1]]
        return match[1] + " 5Y（" + company + "违约利差）"
    if "回撤比例" in key:
        return key.replace(" 回撤比例", "") + "（此前高点回撤）"
    hint = HINTS.get(key)
    if hint:
        base = key.split(" · ")[0] if key.startswith(("TC ", "RC ")) else key
        return base + "（" + hint + "）"
    return name

def short_parameter_label(name):
    """Explanations must never discard an explicit source-axis marker."""
    label = _short_parameter_label(name)
    axes = re.findall(r"\bR\d+\b", str(name))
    if axes and axes[-1] not in label:
        label += "（" + axes[-1] + "）"
    return label


def compact_parameter_labels(option):
    names = [s["name"] for s in option.get("series", [])]
    names += ["SPX 回撤比例", "RSP 回撤比例", "沪深300 回撤比例", "中证1000 回撤比例", "中证2000 回撤比例"]
    labels = {name: short_parameter_label(name) for name in names}
    for series in option.get("series", []):
        name = series["name"]
        index = series.get("yAxisIndex", 0)
        axes = option.get("yAxis", [])
        title = axes[index].get("name", "") if index < len(axes) else ""
        marker = re.search(r"\bR\d+\b", title)
        axis = readable_display_text(marker.group()) if marker else ("左轴" if index == 0 else f"R{index}")
        # Bind to the rendered axis, not a guessed name suffix. All display
        # labels keep stable internal series keys for legend state and data.
        label = re.sub(r"\s*\(R\d+\)$|（R\d+）$", "", labels[name])
        unit = _series_display_unit(name, title)
        labels[name] = readable_display_text(label) + "〔" + axis + (" · " + unit if unit else "") + "〕"
    return labels


# Chart-specific definitions and calculation rules. Provider links are shown separately.
CHART_PARAMETER_GUIDES = {
    "normal_corridor_range": (
        ("IORB", "美联储支付给合资格银行的准备金余额利率，单位为年化%。"),
        ("ON RRP", "美联储隔夜逆回购工具利率，单位为年化%。"),
        ("EFFR", "无抵押隔夜联邦基金交易的有效利率，单位为年化%。"),
        ("SOFR", "以美国国债为抵押的隔夜回购融资利率，单位为年化%。"),
        ("SRF 利率", "常备回购工具的操作利率，单位为年化%。"),
        ("SRF 实际用量（R1）", "当日已完成的常备回购操作实际接受金额，右轴以十亿美元显示。各场结果齐全才汇总，已公布的零成交保留。"),
        ("NASDAQ-100（R2）", "纳斯达克100指数日收盘点位，使用独立右轴。"),
    ),
    "normal_yield10_range": (
        ("DGS10", "美国 10 年期名义国债收益率，单位为年化%。"),
        ("DFII10（R1）", "美国 10 年期通胀保值国债实际收益率，单位为年化%。"),
        ("T10YIE（R1）", "10 年期盈亏平衡通胀率，按同期限名义收益率减实际收益率，衡量平均通胀补偿，单位为年化%。"),
    ),
    "normal_treasury_range": (
        ("3M / 2Y / 10Y / 30Y", "美国 3 个月、2 年、10 年及 30 年期名义国债收益率，单位为年化%。"),
        ("10Y−2Y / 30Y−10Y（R1）", "同日长端收益率减短端收益率，单位为百分点。负值表示相应期限倒挂。"),
        ("NASDAQ-100（R2）", "纳斯达克 100 指数日收盘，单位为指数点。"),
    ),
    "us_equity_risk": (
        ("VXN−VIX（R6 · pp）", "同日纳斯达克100的30天隐含波动率VXN减标普500的30天隐含波动率VIX，单位为百分点。正值表示纳指隐含波动率更高，负值表示更低；缺少任一侧则留空，不跨日填充，不是两指数之比。"),
        ("MOVE/VIX（R5）", "同一观测日MOVE收盘指数除以VIX收盘指数，单位为倍；任一缺失、非有限或不为正时留空，不跨日填充。两指数覆盖不同资产和计算方法，本比值仅用于观察相对变化，不代表债券与股票的实际波动率倍数。"),
        ("MOVE 债市波动率（R4）", "ICE BofA MOVE利率隐含波动率指数，单位为指数点，反映美国债市利率波动预期。通过Yahoo ^MOVE已完成日线取得，仅显示实际收盘日期；不作为收益率或VIX百分比解读。"),
        ("VIX", "标普 500 指数期权反映的未来 30 天年化隐含波动率。"),
        ("VIXEQ", "标普 500 成分股篮子的市值加权 30 天隐含波动率。"),
        ("S&P 500（R1）", "标普 500 指数日收盘，单位为指数点。"),
        ("VIXEQ/VIX（R2）", "同日成分股篮子隐含波动率除以指数隐含波动率，单位为倍。"),
        ("COR3M（R3）", "3 个月期隐含相关性指数，衡量成分股预期共同波动程度，单位为指数点。"),
    ),
    "vix_term_structure": (
        ("VIX / VIX3M", "标普 500 指数约未来 30 天和 3 个月的年化隐含波动率。VXV 是 VIX3M 的旧代码。"),
        ("DSPX", "Cboe 根据标普500指数和成分股期权定价，衡量未来30天成分股表现的预期离散程度，按年化百分比表示。"),
        ("VIX/VXV（R1）", "同日 VIX 除以 VXV（VIX3M）。大于 1 表示近端隐含波动率更高。"),
        ("VIX9D/VIX（R1）", "同日 VIX9D 除以 VIX，比较约 9 天和 30 天的隐含波动率。"),
        ("SPX P/C 63D MA（R6）", "SPX 与 SPXW 每日看跌/看涨成交量比的63个有效交易日简单均值，包含周度期权；满63个日值后显示。"),
        ("SKEW 5D MA（R2）", "图中为最近5个有效交易日的简单均值，满5个日值后显示。Cboe 根据标普 500 指数期权价格衡量未来约 30 天的尾部风险定价，单位为指数点。读数越高，下行尾部风险定价越突出。"),
        ("VVIX（R3）", "VIX 自身的隐含波动率指数，单位为指数点。"),
        ("VVIX/VIX（R4）", "同日 VVIX 除以 VIX，单位为倍。"),
        ("GEX 做市商伽马（R5）", "SqueezeMetrics发布的SPX美元伽马敞口÷10亿，单位为十亿美元；采用其每1点SPX变动口径。基于期权未平仓量与持仓方向假设估计，非实际成交资金。正值对应对冲抑制波动、负值对应对冲放大波动的模型机制，不代表涨跌预测。"),
    ),
    "option_sentiment": (
        ("SPX / Index / Equity / ETP / Total P/C", "Cboe每日认沽成交量除以认购成交量；SPX仅含SPX+SPXW，其余按Cboe分类，非美国所有交易所总量。可选日值或5/20/63交易日简单均值。"),
        ("SPX、Index、ETP / Equity P/C（R1）", "同日、同周期的分类P/C除以个股P/C；分母为零或任一缺失则不计算。指数与个股成交结构的背离，不是机构与散户净仓位比。"),
        ("P/C Z-score Spread（R2）", "Index与Equity日P/C各按此前252个有效日标准化后相减。0为相对中性参考；差值自身并非标准正态变量。"),
        ("VVIX（R3）", "VIX自身隐含波动率指数，110为观察参考。"),
        ("VIX9D/VIX（R4）", "同日9天隐含波动率除以30天隐含波动率，1为期限结构参考。"),
    ),
    "us_index_cot": (
        ("ES 杠杆基金空仓", "标普500 E-mini 期货的杠杆基金空头合约张数。"),
        ("NQ 杠杆基金空仓", "纳斯达克100 E-mini 期货的杠杆基金空头合约张数。"),
        ("周度观测日", "日期为 CFTC 持仓统计日。空仓减少表示两期之间净减空，无法定位到单个交易日。"),
    ),
    "us_equity_drawdown": (
        ("等权回撤−加权回撤", "用同日RSP回撤的绝对值减SPX回撤的绝对值，例如0.30%−2.55%=−2.25个百分点。两者各用当日此前最高收盘作为基准，仅在两条回撤均有真实同日观测时计算。正值表示RSP回撤更深。缩放只改变可见范围，不改写历史回撤，与价格共用时间轴。"),
        ("SPX / RSP", "标普 500 市值加权指数（左轴，点）和标普 500 等权 ETF（右轴，美元）的日收盘。RSP 收盘价按拆股调整。"),
        ("区间高点 / 最新收盘", "点线标记所选区间的最高收盘价，虚线标记最新收盘价。"),
        ("回撤比例", "逐日按（当日收盘 ÷ 截至当日的历史最高收盘 − 1）× 100% 计算，覆盖已有历史内每次下跌与修复；新高为0%，下跌为负值。基准只使用图表已有历史，不使用未来高点，缩放不改变历史值。"),
    ),
    "cross_asset_vol": (
        ("OVX / MOVE", "OVX 为原油期权 30 天隐含波动率，MOVE 为美国国债期权隐含波动率指数。"),
        ("EUR/USD / USD/JPY 1M", "Saxo 一个月平值外汇期权隐含波动率，以年化百分比显示。"),
        ("USD/JPY 1M 历史参考", "虚线为 MINKABU PRESS 发布的 1 个月期权隐含波动率参考值。早期约每周取一笔已发布报价，近期按日收录。报价时点和口径由各来源决定。"),
        ("20D 实现波动率", "美债使用 DGS10 收益率的每日基点变化，原油使用 Brent 与 WTI 现货价格的日对数收益率。取 20 个有效交易日变化的样本标准差，再乘以 √252 年化。"),
    ),
    "nvidia_cds": (
        ("英伟达 1Y CDS", "美元优先无担保信用违约掉期的一年期平价利差，使用已导入的实际报价，左轴以 bp 显示。"),
        ("公司 5Y CDS", "四家公司 4.4–5.6 年剩余期限组的日度成交利差中位数，左轴以 bp 显示。100 bp 等于 1 个百分点。谷歌使用母公司 Alphabet 的 CDS。"),
        ("实际观测与覆盖率", "圆点表示可计价观测，缺数日期留空。覆盖率按有效观测日数除以源日历天数计算。"),
        ("HY OAS（R1）", "ICE BofA 美国高收益债指数相对美国国债即期曲线的期权调整利差，采用日收盘观测，右轴以百分比显示。"),
        ("IG OAS（R2）", "ICE BofA 美国投资级公司债指数期权调整利差（FRED BAMLC0A0CM），使用独立R2百分比坐标轴，HY OAS使用R1；两轴各自缩放；1%等于100 bp。两条序列保留各自真实观测日，不插值或跨日填充；IG OAS不是CDX IG的CDS利差。"),
        ("CDX HY / IG 5Y 参考", "点线按实际观测日显示，并分别使用 R1 和 R2。CDX IG 是成交利差中位数，CDX HY 是源站根据成交价格换算的等效利差。ICE OAS 和 CDX 各自显示日期。"),
    ),
    "infrastructure_cds": (
        ("甲骨文 / 博通", "4.4–5.6 年剩余期限组的日度成交利差中位数，以 bp 显示。"),
        ("CoreWeave", "来源按固定违约强度和 40% 回收率将预付款换算为利差，图中以虚线显示。"),
        ("SpaceX", "DTCC SEC 报告的美元优先级单名 CDS 直接成交利差，按 UTC 成交日取 4.4–5.6 年合约的中位数。只有预付款的观测日留空。"),
    ),
    "sp500_nikkei_ratio": (
        ("标普 500 / 日经 225", "分别使用两地的指数日收盘点位，标普用 R1，日经用 R2。"),
        ("相对强弱比值", "只在两地同一日期都有有效收盘时计算标普点位 ÷ 日经点位。比值按原始点位计算，未换汇。"),
    ),
    "japan_corridor": (
        ("补充存款利率 / 基本贷款利率", "分别作为下沿与央行担保融资上沿参考，属于央行政策设定，按实际生效日阶梯变化；不构成所有交易的绝对边界。"),
        ("TONA", "日本无担保隔夜拆借成交量加权平均利率，BOJ日度公布；速報在确报公布后替换，不跨日填充。"),
        ("Tokyo Repo 隔夜 T+0", "JSDA参考机构报价剔除两端后的均值，不是成交量加权均值；采用当天起息隔夜档。"),
        ("历史口径与CLF", "统一下沿仅从2024年3月21日起显示；CLF新增贷款执行额历史口径未核实，暂不把资金净变化或缺值标为用量。"),
    ),
    "japan_rates": (
        ("Japan 2Y / 10Y / 30Y", "日本 2 年、10 年及 30 年期国债收益率，单位为年化%。"),
        ("10Y−2Y / 30Y−10Y（R1）", "同日长端收益率减短端收益率，单位为百分点。"),
        ("Nikkei 225（R2）", "日经 225 指数日收盘，单位为指数点。"),
        ("USD/JPY（R3）", "1 美元兑换的日元数。数值上升表示日元相对美元走弱。"),
    ),
    "yen_carry": (
        ("JPY 3M / JPY 10Y", "日本3个月国库短期证券平均拍卖收益率（通常周度）和10年期国债日度收益率，单位为年化%。"),
        ("JPY 10Y - JPY 3M", "拍卖日同日日本10年期收益率减3个月平均拍卖收益率，单位为百分点（pp）；缺少任一项则留空，不跨日填充。"),
        ("美日 10Y 利差", "同日美国 10 年期国债收益率减日本 10 年期国债收益率，单位为百分点。"),
        ("USD/JPY（R1 阳轴）", "1 美元兑换的日元数，使用日线收盘。刻度向上增大，曲线上升表示日元兑美元走弱。"),
        ("CFTC 日元投机净仓位（R2）", "日元期货非商业多头减非商业空头，采用 Legacy Futures Only 周度数据，单位为万张。"),
        ("TOPIX（R3）", "日本东证指数日收盘，单位为指数点。"),
        ("美元指数 DXY（R4）", "ICE 美元指数日收盘，单位为指数点。指数上升表示美元相对一篮子货币走强。"),
        ("USD/JPY 1M 隐含波动率（R5）", "与图 5 共用 Saxo 1M ATM 报价和 MINKABU PRESS 参考历史。虚线为参考历史，早期约每周一笔，近期按日收录。"),
        ("USD/JPY 3M ATM 隐含波动率（R5）", "Saxo银行公开的美元兑日元3个月平值期权隐含波动率，单位为年化%。保留源报价日期，非彭博原序列；历史从采集日起累计，不用实际波动率补齐。"),
        ("USD/JPY 市场隐含波动率历史（R5）", "QCAM免费月报中的3个月市场隐含波动率，单位为年化%；月度原始报价，日期采用表格as of日期，不插值成日频。原报告未明确ATM口径，故不标作ATM；与Saxo系列分开绘制。"),
        ("1M 25Δ Risk Reversal（R6）", "美元兑日元1个月25Delta美元看涨期权隐含波动率减美元看跌期权隐含波动率。负值表示日元看涨/美元看跌保护更贵；正值表示美元看涨更贵。R6以%显示，实际单位为波动率百分点。保留Saxo原始有符号报价，历史从采集起累计。"),
        ("BOJ 政策利率（右轴）", "BIS 日本日度政策利率，按新利率生效日跳变。政策目标区间用中点显示。"),
    ),
    "japan_holdings": (
        ("机构持仓与对冲率", "GPIF美债及寿险多币种外债为万亿日元；寿险与邮政保险对冲率为百分比。仅按实际披露日显示，不混同样本范围。"),
        ("日本美债 TIC", "短期持仓为总持仓减长期持仓；长期净买入和估值变动分别显示。持仓变动还可包含其他变动。"),
    ),
    "china_rates": (
        ("China 2Y / 10Y", "中国 2 年及 10 年期名义国债收益率，单位为年化%。"),
        ("US 5Y Real · TIPS", "美国 5 年期通胀保值国债实际收益率，单位为年化%。"),
        ("China 10Y−2Y（R1）", "同日中国 10 年期国债收益率减 2 年期国债收益率，单位为百分点。"),
        ("沪深300（R2）", "沪深300价格指数日收盘，单位为指数点（pts），使用独立右轴R2；沿用中证指数历史数据及自动更新，不含分红再投资。"),
    ),
    "china_equity_drawdown": (
        ("中证2000回撤−沪深300回撤", "用同日中证2000回撤的绝对值减沪深300回撤的绝对值。差值为百分点，例如8%−3%=+5个百分点，表示中证2000回撤更深。仅在两者均有真实同日观测时计算，缺数留空。"),
        ("沪深 300 / 中证 1000 / 中证 2000", "三只 A 股宽基价格指数的日收盘，单位为指数点。"),
        ("区间高点 / 最新收盘", "点线标记所选区间的最高收盘价，虚线标记最新收盘价。"),
        ("回撤比例", "各指数逐日按（当日收盘 ÷ 截至当日的历史最高收盘 − 1）× 100% 计算，覆盖已有历史内每次下跌与修复；新高为0%，下跌为负值。基准只使用图表已有历史，不使用未来高点，缩放不改变历史值。"),
    ),
    "hk_5_range": (
        ("M2 YoY / M2 MoM", "港元广义货币 M2 相比上年同月和上月的增速，单位为%。"),
        ("Monetary Base YoY", "香港货币基础相比上年同月的增速，单位为%。"),
        ("腾讯 / 港交所（R1）", "两家公司的日收盘股价，单位为港元。"),
        ("恒生科技 / 恒生指数（R2）", "两只指数的日收盘，单位为指数点。"),
    ),
    "hk_6_range": (
        ("Closing Aggregate Balance", "银行在金管局结算账户的收市总结余，单位为十亿港元。"),
        ("Outstanding EFBN（R1）", "未偿还外汇基金票据及债券的存量，单位为十亿港元。"),
        ("EFBN Held by Licensed Banks（R1）", "持牌银行持有的外汇基金票据及债券，单位为十亿港元。"),
    ),
    "hk_7_range": (
        ("1M HIBOR / 3M HIBOR", "港元1个月及3个月银行同业拆息，单位为年化%。历史序列以可用的官方月末观测补充。"),
        ("HKMA Base Rate", "香港金管局贴现窗基本利率，单位为年化%。"),
        ("1M−3M Spread（R1）", "同日1个月 HIBOR 减3个月 HIBOR，单位为百分点，图中以%显示。"),
        ("农业银行 / 工商银行 / 建设银行 AH溢价率（R2）", "公式：(A股人民币收盘价÷(H股港元收盘价×每港元兑人民币汇率)−1)×100%。正值表示A股比H股贵；20%表示A股贵20%。使用未复权收盘价，仅保留三项都有报价的共同日期，不填充休市日。汇率为当日日线收盘参考，和两地股票收市时刻并不完全同步。"),
    ),
    "hk_8_range": (
        ("USD/HKD", "1 美元兑换的港元数。左轴反向，曲线向上表示港元走强。"),
        ("7.75 / 7.80 / 7.85", "分别为强方兑换保证、区间中点和弱方兑换保证。"),
        ("腾讯 / 港交所（R1）", "两家公司的日收盘股价，单位为港元。"),
        ("恒生科技 / 恒生指数（R2）", "两只指数的日收盘，单位为指数点。"),
    ),
    "precious_metals": (
        ("Gold / Silver（R1）", "COMEX 黄金与白银连续期货的日收盘，单位为美元/金衡盎司。黄金用左轴，白银用 R1。"),
        ("Gold/Silver Ratio（R2）", "同日黄金期货价格除以白银期货价格，表示一盎司黄金相当于多少盎司白银。"),
        ("GVZ（R3）", "GLD 期权反映的未来约 30 天年化隐含波动率。"),
    ),
    "copper_flow": (
        ("COMEX / LME 库存", "各自交割仓库体系报告的铜库存，单位为千公吨。"),
        ("LME 3M / COMEX HG（R1）", "LME 三个月期铜价及 COMEX 铜期货价，统一以美元/公吨显示。"),
        ("COMEX−LME 3M（R2）", "同日 COMEX 换算铜价减 LME 三个月期铜价，单位为美元/公吨。"),
        ("WTI（R3）", "WTI 近月期货日收盘，单位为美元/桶。"),
        ("铜油比（R4）", "同日 COMEX 铜价（美元/公吨）除以 WTI（美元/桶），单位为桶/公吨。"),
    ),
    "copper_tcrc": (
        ("新加坡汽油裂解价差（R3）", "同日新加坡 92 RON 汽油离岸价减去 Dated Brent 现货价，单位为美元/桶。与柴油裂解价差共用右轴，两者原油基准不同。"),
        ("TC 粗炼费", "进口干净铜精矿现货周度粗炼费，单位为美元/干吨。"),
        ("RC 精炼费（R1）", "按发布方方法取 TC 数值 ÷ 10，单位为美分/磅。"),
    ),
    "crypto_market": (
        ("BTC / ETH（R1）", "比特币和以太币的美元日线价格。BTC 用左轴，ETH 用 R1。"),
        ("ETH/BTC（R2）", "同日以太币价格除以比特币价格。上升表示 ETH 相对走强。"),
        ("BTC 30D 实际波动率（R3）", "用过去 30 天的日收益率标准差估算，至少需要 20 个有效样本，按 365 天年化并以百分比显示。"),
    ),
}
