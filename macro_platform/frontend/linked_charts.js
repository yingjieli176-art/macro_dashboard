// App-owned component. Never reach into Streamlit's React internals.
const copy = value => JSON.parse(JSON.stringify(value));

const guideFile = 'static/chart_guides.json';
const guideApi = 'https://api.github.com/repos/yingjieli176-art/macro_dashboard/contents/' + guideFile;

async function readGuideFile() {
  const response = await fetch(guideApi + '?ref=main', {
    cache:'no-store', signal:AbortSignal.timeout(15000)
  });
  if (!response.ok) throw new Error('GitHub 读取失败 (' + response.status + ')，请检查授权或稍后重试');
  const file = await response.json();
  const bytes = Uint8Array.from(atob(file.content), char => char.charCodeAt(0));
  return {sha:file.sha, charts:JSON.parse(new TextDecoder().decode(bytes))};
}

async function sharedGuides() {
  if (!window.__macroGuideLoad) {
    window.__macroGuideLoad = readGuideFile().then(file => file.charts).catch(async () => {
      const response = await fetch('app/' + guideFile, {cache:'no-store'});
      if (!response.ok) throw new Error('共享参考线加载失败，请刷新重试');
      return response.json();
    });
  }
  return window.__macroGuideLoad;
}

// Resuming a tab must not wait for a previously suspended animation frame.
export function observePageResume(resume, doc = document, win = window) {
  const visible = () => { if (!doc.hidden) resume(); };
  doc.addEventListener('visibilitychange', visible);
  win.addEventListener('pageshow', visible);
  return () => {
    doc.removeEventListener('visibilitychange', visible);
    win.removeEventListener('pageshow', visible);
  };
}
// Observations are immutable; layout changes need copies of styles, not every
// historical point. ECharts receives the same complete source arrays.
export function copyPresentation(option) {
  const {series = [], ...layout} = option;
  return {...copy(layout), series:series.map(({data, ...style}) => ({...copy(style), data}))};
}

export function dateLabel(value) {
  const time = asTime(value);
  if (!Number.isFinite(time)) return '';
  const day = new Date(time).toISOString().slice(0,10);
  return `${day.slice(2,4)}/${day.slice(5,7)}-${day.slice(8,10)}`;
}

export function evenDateTicks(lower, upper, width) {
  if (!(Number.isFinite(lower) && Number.isFinite(upper) && upper >= lower)) return [];
  if (lower === upper) return [{time:upper, fraction:1, label:dateLabel(upper)}];
  const days = Math.max(1, Math.floor((upper-lower)/86400000));
  const intervals = Math.max(1, Math.min(10, days, Math.floor(width/86)));
  return Array.from({length:intervals+1}, (_,index) => {
    const time = lower+(upper-lower)*index/intervals;
    return {time, fraction:index/intervals, label:dateLabel(time)};
  });
}
export function presetStart(end, period) {
  const months = {'5Y':60,'1Y':12,'6M':6,'3M':3,'1M':1}[period] || 12;
  const value = new Date(end), day = value.getUTCDate();
  value.setUTCDate(1); value.setUTCMonth(value.getUTCMonth()-months);
  const lastDay = new Date(Date.UTC(value.getUTCFullYear(),value.getUTCMonth()+1,0)).getUTCDate();
  value.setUTCDate(Math.min(day,lastDay));
  return value.getTime();
}
export function resolvePeriods(periodOptions, remembered, requested) {
  const all = ['5Y','1Y','6M','3M','1M'];
  const allowed = Array.isArray(periodOptions) ? all.filter(period => periodOptions.includes(period)) : all;
  const available = allowed.length ? allowed : all;
  const preferred = remembered || requested || '1Y';
  const active = available.includes(preferred) ? preferred :
    (available.includes(requested) ? requested : available.at(-1));
  return {available, active};
}
export function latestObservation(option) {
  let last = -Infinity;
  for (const series of option.series || []) for (const point of series.data || []) {
    if (Array.isArray(point) && Number.isFinite(point[1]) && Number.isFinite(asTime(point[0]))) last = Math.max(last, asTime(point[0]));
  }
  return Number.isFinite(last) ? new Date(last).toISOString().slice(0,10) : '暂无有效观测';
}

export function latestAnchoredRange(start, end) {
  const span = Math.max(0, Math.min(100, end-start));
  return [100-span, 100];
}

// These are observation calendar dates, not the viewer's local midnight.
// Explicit UTC keeps axis labels, tooltips and peaks on the same source day.
export const asTime = value => typeof value === 'number' ? value : Date.parse(
  typeof value === 'string' && /^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?$/.test(value)
    ? value.slice(0,10) + 'T00:00:00Z' : value);

// Weekly/monthly columns need widths based on their own observation cadence,
// even when daily price lines share the time axis. Never add calendar samples.
export function barPixelWidth(points, lower, upper, plotWidth) {
  const times = points.filter(point => Number.isFinite(point[1])).map(point => asTime(point[0]))
    .filter(Number.isFinite).sort((a,b) => a-b);
  const gaps = times.slice(1).map((time,index) => time-times[index]).filter(gap => gap > 0).sort((a,b) => a-b);
  if (!gaps.length || !(upper > lower)) return 8;
  return Math.max(1, Math.min(16, plotWidth*gaps[Math.floor(gaps.length/2)]/(upper-lower)*0.65));
}

// Price guides use the selected window; drawdowns use only highs already
// observed on each date across the supplied history, independently of zoom.
export function peakDrawdown(points, lower, upper) {
  let peak = null, latest = -Infinity;
  for (const [day, value] of points) {
    const time = asTime(day);
    if (Number.isFinite(time) && Number.isFinite(value) && value > 0) latest = Math.max(latest, time);
    if (Number.isFinite(time) && Number.isFinite(value) && value > 0 &&
        time >= lower && time <= upper && (!peak || value > peak.value)) {
      peak = {day, time, value};
    }
  }
  let runningHigh = 0;
  const data = [...points].filter(point => Number.isFinite(asTime(point[0])) && asTime(point[0]) <= latest)
    .sort((a,b) => asTime(a[0])-asTime(b[0])).map(([day,value]) => {
      const valid = Number.isFinite(value) && value > 0;
      if (valid) runningHigh = Math.max(runningHigh, value);
      return [day, valid ? (value/runningHigh-1)*100 : null, value];
    });
  return {peak, data};
}

export function drawdownComparison(names) {
  if (names.includes('RSP') && names.includes('SPX')) return {
    left:names.indexOf('RSP'), right:names.indexOf('SPX'), name:'等权−加权 回撤比例',
    label:'等权回撤−加权回撤（RSP−SPX）'};
  if (names.includes('中证2000') && names.includes('沪深300')) return {
    left:names.indexOf('中证2000'), right:names.indexOf('沪深300'), name:'中证2000−沪深300 回撤比例',
    label:'中证2000回撤−沪深300回撤'};
  return null;
}

export function drawdownDifference(equal, weighted) {
  const left = new Map(equal.map(p => [asTime(p[0]), p[1]]));
  const right = new Map(weighted.map(p => [asTime(p[0]), p[1]]));
  return [...new Set([...left.keys(), ...right.keys()])].sort((a,b)=>a-b)
    .map(day => [day, Number.isFinite(left.get(day)) && Number.isFinite(right.get(day))
      ? Math.abs(left.get(day))-Math.abs(right.get(day)) : null]);
}

export function dailyPriceTooltip(params, labels) {
  const rows = (Array.isArray(params) ? params : [params]).filter(row => Array.isArray(row.value));
  if (!rows.length) return '';
  const rawDay = rows[0].value[0];
  const day = typeof rawDay === 'string' ? rawDay.slice(0,10) : new Date(rawDay).toISOString().slice(0,10);
  return [day, ...rows.map(row => {
    if (row.seriesId === 'macro-peak-drawdown-difference') {
      const value = row.value[1];
      return `${drawdownComparison(labels)?.label || '回撤差值'}：${Number.isFinite(value) ? value.toFixed(2)+'%' : '暂无同日观测'}`;
    }
    const ratio = row.seriesId.startsWith('macro-peak-drawdown-');
    const index = Number(row.seriesId.split('-').at(-1));
    const value = row.value[1];
    const text = Number.isFinite(value) ? (ratio ? value.toFixed(2) + '%' :
      value.toLocaleString('en-US', {minimumFractionDigits:2, maximumFractionDigits:2})) : '暂无观测';
    return `${labels[index]} ${ratio ? '回撤比例' : '收盘'}：${text}`;
  })].join('\n');
}
// Default series palette of the ECharts 6 engine bundled with the dashboard.
const defaultLinePalette = ['#5070dd','#b6d634','#505372','#ff994d','#0ca8df','#ffd10a','#fb628b','#785db0','#3fbe95'];

// Keep hue associations across plots and avoid neon colors on white.
const chartTones = {
  '#5070dd':'#5876a3', '#b6d634':'#86944d', '#505372':'#595f75',
  '#ff994d':'#b97d50', '#0ca8df':'#418ba4', '#ffd10a':'#ae8a40',
  '#fb628b':'#b7677c', '#785db0':'#80699a', '#3fbe95':'#4a927c',
  '#15803d':'#487e5e', '#1d4ed8':'#4a6ea4', '#dc2626':'#b35b54',
  '#7c3aed':'#7868a6', '#334155':'#515e6e', '#0f766e':'#387877',
  '#c2410c':'#ac6b3f', '#a21caf':'#9a5983', '#9333ea':'#8c5a9a',
  '#db2777':'#ae597a', '#0891b2':'#3e8498', '#b91c1c':'#9b4a48'
};

export function styleDataLines(option, parseColor) {
  const palette = option.color?.length ? option.color : defaultLinePalette;
  option.series.forEach((series, index) => {
    if (series.type !== 'line') return;
    const width = series.lineStyle?.width ?? 2;
    if (width > 0) series.lineStyle = {...series.lineStyle, width:Number(width) + 0.5};
    const original = series.lineStyle?.color ?? series.itemStyle?.color ?? palette[index % palette.length];
    if (typeof original !== 'string') return;
    const rgba = parseColor(original);
    if (!rgba) return;
    const hex = value => Math.round(value).toString(16).padStart(2, '0');
    const rgb = rgba.slice(0, 3);
    const key = '#' + rgb.map(hex).join('');
    const gray = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
    const tone = chartTones[key] ?? '#' + rgb.map(channel =>
      hex((channel * 0.88 + gray * 0.12) * 0.68 + 38)).join('');
    // Keep the option sentiment ratio visually distinct from its two inputs.
    const sentimentTones = {'SPX P/C':'#326b54', 'Equity P/C':'#a64f49',
      'SPX/Equity P/C (R1)':'#355b9a'};
    const color = (sentimentTones[series.name] ?? tone) +
      (rgba[3] < 1 ? hex(rgba[3] * 255) : '');
    series.lineStyle = {...series.lineStyle, color};
    series.itemStyle = {...series.itemStyle, color};
  });
  return option;
}

export function compactLegend(option, labels, width, selected = option.legend?.selected || {}) {
  const names = [...new Set(option.series.map(series => series.name))];
  const prior = option.legend || {};
  const labelColor = prior.textStyle?.color || '#475569';
  const fontSize = prior.textStyle?.fontSize || 12;
  const lineHeight = Math.max(prior.textStyle?.lineHeight || 0, fontSize + 4);
  const itemWidth = prior.itemWidth || 25, itemGap = 10;
  const usable = Math.max(width - 24, 80);
  const textWidth = text => [...text].reduce((n, char) =>
    n + (/[^\x00-\x7f]/.test(char) ? fontSize : fontSize * 0.65), 0);
  const displays = {};
  const packed = [];
  let used = 0, rowHeight = lineHeight, height = 0;
  for (const name of names) {
    // Wrap a long individual label too, so a narrow screen never clips it.
    const lines = [''], limit = Math.max(usable - itemWidth - 8, 32);
    for (const char of labels[name] || name) {
      if (lines.at(-1) && textWidth(lines.at(-1) + char) > limit) lines.push('');
      lines[lines.length - 1] += char;
    }
    displays[name] = lines.join('\n');
    const size = itemWidth + 8 + Math.max(...lines.map(textWidth));
    if (used && used + itemGap + size > usable) {
      packed.push('\n'); height += rowHeight + itemGap;
      used = 0; rowHeight = lineHeight;
    }
    packed.push(selected[name] === false
      ? {name, textStyle:{fontWeight:400}, itemStyle:{opacity:0.45}, lineStyle:{opacity:0.45}}
      : name);
    used += (used ? itemGap : 0) + size;
    rowHeight = Math.max(rowHeight, lines.length * lineHeight);
  }
  height += rowHeight;
  option.legend = {...prior, type:'plain', orient:'horizontal', top:26,
    left:8, right:8, padding:0, itemWidth, itemGap, data:packed, selected,
    formatter:name => displays[name] || labels[name] || name,
    // ECharts uses inactiveColor for both the label and marker fill.
    // Only the marker and its line get reduced opacity.
    inactiveColor:labelColor, inactiveBorderColor:labelColor,
    lineStyle:{...prior.lineStyle, inactiveColor:labelColor},
    textStyle:{...prior.textStyle, color:labelColor, fontSize, lineHeight, fontWeight:600}};
  option.grid.top = Math.max(Number(option.grid.top) || 0, 26 + height + 36);
  return option;
}

export function compactTooltip(params, labels, observationNotes = {}) {
  const rows = (Array.isArray(params) ? params : [params]).filter(Boolean);
  if (!rows.length) return '';
  const first = rows[0], day = Array.isArray(first.value) ? first.value[0] : first.axisValue;
  const when = typeof day === 'number' ? new Date(day).toISOString().slice(0,10) : String(day || first.axisValueLabel || '').slice(0,10);
  return [when, ...rows.map(row => {
    const value = Array.isArray(row.value) ? row.value[1] : row.value;
    const note = observationNotes[row.seriesName]?.[when];
    return `${labels[row.seriesName] || row.seriesName}：${Number.isFinite(value) ? value.toLocaleString('en-US', {maximumFractionDigits:4}) : '暂无观测'}${note ? ' · ' + note : ''}`;
  })].join('\n');
}

function merge(target, source) {
  for (const [key, value] of Object.entries(source)) {
    if (value && typeof value === "object" && !Array.isArray(value)) {
      target[key] = merge(target[key] && typeof target[key] === "object" ? target[key] : {}, value);
    } else target[key] = copy(value);
  }
  return target;
}

function loadEngine() {
  // Share one module between charts. A failed load may be retried on a rerun.
  if (!window.__macroEChartsModule) {
    const asset = new URL("app/static/macro-echarts-6.0.0.js.txt", window.location.href);
    window.__macroEChartsModule = fetch(asset).then(response => {
      if (!response.ok) throw new Error(`图表组件加载失败 (${response.status})`);
      return response.text();
    }).then(async source => {
      if (!source.startsWith("\n/*")) throw new Error("图表组件资源格式错误");
      const url = URL.createObjectURL(new Blob([source], {type: "text/javascript"}));
      try { return await import(url); } finally { URL.revokeObjectURL(url); }
    }).catch(error => { delete window.__macroEChartsModule; throw error; });
  }
  return window.__macroEChartsModule;
}

export function visiblePercentile(points, lower, upper, percent) {
  const values = points.filter(([time, value]) =>
    time >= lower && time <= upper && Number.isFinite(value))
    .map(point => point[1]).sort((a, b) => a - b);
  if (!values.length) return null;
  const position = (values.length - 1) * percent / 100;
  const index = Math.floor(position);
  return values[index] + (values[Math.ceil(position)] - values[index]) * (position - index);
}

export default function({data, parentElement, setTriggerValue}) {
  const element = parentElement.querySelector('[data-testid="macroEChartsChart"]');
  const shell = parentElement.querySelector('.macro-chart-shell');
  // Streamlit can render again on the same element before invoking the previous cleanup.
  element.__macroCleanup?.();
  shell.querySelectorAll('.macro-guide-edit, .macro-guide-panel').forEach(node => node.remove());
  const error = parentElement.querySelector('.macro-chart-error');
  // A Cloud update can load this script against the previous component HTML.
  const tools = shell.querySelector('.macro-chart-tools');
  let seriesToggle = parentElement.querySelector('.macro-chart-series-toggle');
  if (!seriesToggle && tools) {
    seriesToggle = document.createElement('button');
    seriesToggle.type = 'button';
    seriesToggle.className = 'macro-chart-series-toggle';
    tools.append(seriesToggle);
  }
  const buttons = parentElement.querySelectorAll('.macro-chart-tools button');
  const lockButton = parentElement.querySelector('.macro-chart-lock');
  const periodButtons = parentElement.querySelectorAll('.macro-chart-periods button');
  clearTimeout(element.__macroDisposeTimer);
  const reusedChart = element.__macroChart;
  if (reusedChart && !reusedChart.isDisposed()) {
    for (const event of ['legendselectchanged','legendselected','legendunselected',
      'legendselectall','legendinverseselect','restore','datazoom']) reusedChart.off(event);
  }
  element.dataset.period = data.period || '';
  element.dataset.renderVersion = '4';
  element.setAttribute('aria-busy', 'true');
  let clockLine = shell.querySelector('.macro-chart-time');
  if (!clockLine) {
    clockLine = document.createElement('p'); clockLine.className = 'macro-chart-time';
    clockLine.dataset.testid = 'macroChartTime'; shell.append(clockLine);
  }
  clockLine.textContent = `最新数据：${latestObservation(data.option)}`;
  const labels = data.parameter_labels || {};
  const source = copy(data.option);
  source.useUTC = true;
  for (const series of source.series) series.data = series.data.map(point =>
    Array.isArray(point) ? [asTime(point[0]), ...point.slice(1)] : point);
  for (const zoom of source.dataZoom || []) {
    for (const key of ['startValue', 'endValue']) if (zoom[key] != null) zoom[key] = asTime(zoom[key]);
  }
  const base = copy(source);
  // Policy boundaries follow the observed facility rates on the left axis.
  const policyLabels = {
    SRF: 'SRF（常备回购利率 · 理论上限）〔左轴 · %〕',
    'ON RRP': 'ON RRP（隔夜逆回购利率 · 理论下限）〔左轴 · %〕',
  };
  for (const series of base.series) {
    if (!Object.hasOwn(policyLabels, series.name)) continue;
    labels[series.name] = policyLabels[series.name];
    series.step = 'end';
    series.lineStyle = {...series.lineStyle, type:'dashed', width:1.2};
    if (base.legend?.selected) base.legend.selected[series.name] = true;
  }
  const isGamma = series => /^GEX\b/i.test(series.name);
  // Drop automatic Y=0 annotations from a stale backend payload, including
  // the former GEX and bar baselines. User-created guides are drawn separately.
  for (const series of base.series) {
    if (!series.markLine?.data) continue;
    series.markLine.data = series.markLine.data.filter(line => line.yAxis !== 0);
    if (!series.markLine.data.length) delete series.markLine;
  }
  const observationNotes = Object.fromEntries(base.series.filter(series => series.observationNotes)
    .map(series => [series.name, series.observationNotes]));
  delete base.media;
  // Legend filtering must not change the time domain, especially when every
  // series is hidden. Bounds come only from existing observation dates.
  let first = Infinity, last = -Infinity;
  for (const series of base.series) for (const point of series.data) {
    const time = asTime(point[0]);
    if (Number.isFinite(time) && Number.isFinite(point[1])) { first = Math.min(first, time); last = Math.max(last, time); }
  }
  if (first < last) base.xAxis = {...base.xAxis, min:first, max:last};
  let parseColor, chart, observer, disposed = false, frame = 0;
  const stopResume = observePageResume(() => {
    if (disposed || !chart) return;
    cancelAnimationFrame(frame); frame = 0;
    chart.resize(); updateLayout();
    chart.getZr().flush();
  });
  const saved = parentElement.__macroChartState;
  // Keep legend choices across data updates and actual remounts, isolated
  // by logical chart and schema.
  // Zoom remains local: a new period must use its newly requested X window.
  const legendStates = window.__macroLegendStates ||= new Map();
  const legendKey = data.legend_state_key;
  const periodStates = window.__macroPeriodStates ||= new Map();
  const periods = resolvePeriods(data.period_options, periodStates.get(legendKey), data.period);
  const availablePeriods = periods.available;
  let activePeriod = periods.active;
  for (const button of periodButtons) button.hidden = !availablePeriods.includes(button.dataset.period);
  let manualZoom = saved?.manualZoom === true, applyingPreset = false;
  // Start unlocked. Retain the toggle only while this chart stays mounted.
  let lockLatest = saved?.lockLatest === true;
  function showLock() {
    lockButton.setAttribute('aria-pressed', String(lockLatest));
    lockButton.title = lockLatest ? '已锁定最新日期（点击解除）' : '锁定最新日期（当前可自由拖动）';
  }
  showLock();
  function showPeriod() {
    element.dataset.period = activePeriod;
    periodButtons.forEach(button => button.setAttribute('aria-pressed',String(button.dataset.period === activePeriod)));
  }
  showPeriod();
  let selected = copy((legendKey && legendStates.get(legendKey)) ||
    saved?.selected || base.legend?.selected || {});
  function rememberSelection() {
    if (legendKey) legendStates.set(legendKey, copy(selected));
  }
  element.style.height = `${data.height || 465}px`;

  const isPriceGuide = line => / · (最高收盘|最新收盘)$/.test(line.name || '');
  const hasPriceGuides = base.series.some(series => (series.markLine?.data || []).some(isPriceGuide));
  const hasBars = base.series.some(series => series.type === 'bar');
  if (hasPriceGuides) base.series.forEach((series, index) => { series.id = `macro-price-${index}`; });
  const shortNames = hasPriceGuides ? base.series.map(series => series.markLine.data.find(line =>
    / · 最高收盘$/.test(line.name)).label.formatter.split(' 高 ')[0]) : [];
  const ratioNames = shortNames.map(name => `${name} 回撤比例`);
  const comparison = drawdownComparison(shortNames);
  const hasDifference = !!comparison;
  const differenceName = comparison?.name;
  const seriesNames = [...new Set([
    ...base.series.map(series => series.name), ...ratioNames,
    ...(hasDifference ? [differenceName] : []),
  ])];
  function updateSeriesToggle() {
    if (!seriesToggle) return;
    const anyVisible = seriesNames.some(name => selected[name] !== false);
    seriesToggle.textContent = anyVisible ? '隐藏全部参数' : '显示全部参数';
  }
  if (seriesToggle) seriesToggle.disabled = true;
  updateSeriesToggle();
  const ratioColors = ['#9333ea', '#db2777', '#0891b2'];
  const footerSpace = hasPriceGuides ? data.price_footer_height || 0 : 0;
  let drawdowns = [];
  const priceNumber = value => value.toLocaleString('en-US', {minimumFractionDigits:2, maximumFractionDigits:2});
  function refreshPriceGuides(zooms) {
    if (!hasPriceGuides) return;
    const zoom = (zooms || [])[0] || {};
    const start = asTime(zoom.startValue), end = asTime(zoom.endValue);
    const lower = Number.isFinite(start) ? start : first + (last-first)*(zoom.start ?? 0)/100;
    const upper = Number.isFinite(end) ? end : first + (last-first)*(zoom.end ?? 100)/100;
    drawdowns = base.series.map(series => peakDrawdown(series.data, lower, upper));
    for (const [index, series] of base.series.entries()) {
      const high = (series.markLine?.data || []).find(line => / · 最高收盘$/.test(line.name || ''));
      if (!high) continue;
      const best = drawdowns[index].peak;
      high.label.show = !!best;
      high.lineStyle.opacity = best ? 1 : 0;
      if (best) {
        const short = high.label.formatter.split(' 高 ')[0];
        const date = typeof best.day === 'string' ? best.day.slice(0,10) : new Date(best.time).toISOString().slice(0,10);
        high.yAxis = best.value;
        high.label.formatter = `${short} 高 ${priceNumber(best.value)}\n${date}`;
      }
    }
  }

  function presentation() {
    const width = element.clientWidth;
    const result = copyPresentation(base);
    const matching = (source.media || []).filter(item => item.query && width <= item.query.maxWidth);
    if (matching.length) matching.forEach(item => merge(result, item.option));
    else {
      const fallback = (source.media || []).find(item => !item.query);
      if (fallback) merge(result, fallback.option);
    }
    if (footerSpace) {
      // Keep the original price plot height; the extra canvas space holds
      // exportable ratios below the date slider, including on phones.
      result.grid.bottom = (Number(result.grid.bottom) || 75) + footerSpace;
      result.dataZoom = result.dataZoom.map(zoom => zoom.type === 'slider' ?
        {...zoom, bottom:(Number(zoom.bottom) || 16) + footerSpace} : zoom);
    }
    return result;
  }

  function withDrawdownOverlay(option) {
    if (!hasPriceGuides) return option;
    const axisIndex = option.yAxis.length;
    const difference = hasDifference ? drawdownDifference(drawdowns[comparison.left].data, drawdowns[comparison.right].data) : [];
    const active = drawdowns.some((path, index) => selected[ratioNames[index]] !== false && path.data.some(p=>Number.isFinite(p[1]))) ||
      (hasDifference && selected[differenceName] !== false && difference.some(p=>Number.isFinite(p[1])));
    const mobile = element.clientWidth <= 700;
    const spacing = mobile ? (element.clientWidth <= 360 ? 40 : element.clientWidth <= 480 ? 44 : 48) : 58;
    const rightAxes = option.yAxis.filter(axis => axis.position === 'right' && axis.show !== false).length;
    if (active) option.grid.right += mobile ? spacing : 70;
    option.yAxis.push({id:'macro-peak-drawdown-axis', type:'value', gridIndex:0,
      position:'right', offset:rightAxes * spacing, name:active ? '回撤比例 (%)' : '',
      nameLocation:'end', nameGap:12, nameTextStyle:{fontSize:11, align:'right', color:'#425366', fontWeight:600},
      scale:true, show:active,
      axisTick:{show:active,length:8,lineStyle:{color:'#738394',width:2}},
      axisLabel:{formatter:value => `${Number(value.toFixed(2))}%`, margin:11,fontSize:11, color:'#39495a', fontWeight:700,
        showMinLabel:false, showMaxLabel:false}, splitLine:{show:false},
      min:extent => Math.min(extent.min, 0)-Math.max((extent.max-extent.min)*.05,.05),
      max:extent => Math.max(extent.max, 0)+Math.max((extent.max-extent.min)*.05,.05)});
    option.series = [...copyPresentation(base).series, ...drawdowns.map((path, index) => ({
      id:`macro-peak-drawdown-${index}`, name:ratioNames[index], type:'line',
      xAxisIndex:0, yAxisIndex:axisIndex, data:path.data, encode:{x:0, y:1, tooltip:[1]},
      showSymbol:true, symbol:'circle', symbolSize:3, connectNulls:false, animation:false, z:4,
      lineStyle:{color:ratioColors[index % ratioColors.length], width:3, type:'dashed', opacity:1},
      itemStyle:{color:ratioColors[index % ratioColors.length]},
      tooltip:{valueFormatter:value => `${Number(value).toFixed(2)}%`},
      markPoint:{symbol:'circle', symbolSize:6, label:{show:false},
        data:path.data.length ? [{coord:path.data[0].slice(0,2)}] : []}
    }))];
    const names = [...base.series.map(series => series.name), ...ratioNames];
    for (const name of ratioNames) labels[name] = `${name}（相对当时此前最高收盘）〔回撤轴 · %〕`;
    if (hasDifference) {
      option.series.push({id:'macro-peak-drawdown-difference', name:differenceName, type:'line',
        xAxisIndex:0, yAxisIndex:axisIndex, data:difference, connectNulls:false,
        showSymbol:false, animation:false, z:5,
        lineStyle:{color:'#0f766e',width:2.6,type:'solid'}, itemStyle:{color:'#0f766e'}});
      names.push(differenceName);
      labels[differenceName] = `${comparison.label}（%）〔回撤轴 · %〕`;
    }
    option.legend.data = names;
    option.tooltip = {...option.tooltip, trigger:'axis', formatter:params => dailyPriceTooltip(params, shortNames)};
    // Price and percentage paths share one grid and one calendar axis.
    // Both slider handles clip both kinds of series to the same dates.
    option.dataZoom = option.dataZoom.map(zoom => ({...zoom, xAxisIndex:[0]}));
    return option;
  }

  function priceRatioFooter() {
    const assets = base.series.filter(series => (series.markLine?.data || []).some(isPriceGuide));
    const lines = assets.map((series, index) => {
      const high = series.markLine.data.find(line => / · 最高收盘$/.test(line.name));
      const current = series.markLine.data.find(line => / · 最新收盘$/.test(line.name));
      const short = high.label.formatter.split(' 高 ')[0];
      let text = '';
      if (selected[series.name] !== false || selected[ratioNames[index]] !== false) {
        const latest = drawdowns[index]?.data.filter(p=>Number.isFinite(p[1])).at(-1);
        if (!latest) text = `${short} · 暂无有效观测`;
        else {
          text = `${short} · 距此前最高收盘回撤 ${Math.abs(latest[1]).toFixed(2)}%`;
        }
      }
      return {id:`macro-price-ratio-${index}`, type:'text', left:12,
        bottom:8+(assets.length-index-1)*20, silent:true,
        style:{text, fill:chartTones[ratioColors[index % ratioColors.length]], fontSize:12, lineHeight:20}};
    });
    element.setAttribute('aria-description', lines.map(line=>line.style.text).filter(Boolean).join('；'));
    return lines;
  }

  function axisLayout(option) {
    const axes = option.yAxis;
    const used = new Set(base.series.filter(series => selected[series.name] !== false)
      .map(series => series.yAxisIndex || 0));
    const right = axes.filter(axis => axis.position === 'right');
    const mobile = element.clientWidth <= 700;
    const compactAxes = mobile && axes.length > 5 && element.clientWidth <= 480;
    const spacing = compactAxes ? (axes.length >= 8 ? 28 : 30) : mobile ? (element.clientWidth <= 360 ? 40 : element.clientWidth <= 480 ? 44 : 48) : 58;
    const lane = mobile ? spacing : 70;
    let visibleRight = 0, visibleLeft = 0;
    axes.forEach((axis, index) => {
      const show = used.has(index);
      axis.scale = !base.series.some(series => (series.type === 'bar' || isGamma(series)) &&
        (series.yAxisIndex || 0) === index && selected[series.name] !== false);
      // Price guides are annotations, not observations. Include visible
      // assets' high/latest levels in the viewport's native dynamic extent.
      const guides = base.series.filter(series => (series.yAxisIndex || 0) === index &&
        selected[series.name] !== false).flatMap(series =>
          (series.markLine?.data || []).filter(line =>
            isPriceGuide(line) && line.label?.show !== false).map(line => line.yAxis))
        .filter(Number.isFinite);
      if (guides.length) {
        const limits = extent => {
          const values = [extent.min, extent.max, ...guides].filter(Number.isFinite);
          const low = Math.min(...values), high = Math.max(...values);
          const padding = Math.max((high-low)*.07, Math.abs(high)*.002, .01);
          return [low-padding, high+padding];
        };
        axis.min = extent => limits(extent)[0];
        axis.max = extent => limits(extent)[1];
      }
      axis.id = `macro-axis-${index}`;
      axis.show = show;
      axis.axisTick = {...axis.axisTick, show, length:8, lineStyle:{...axis.axisTick?.lineStyle,color:'#738394',width:2,opacity:1}};
      axis.axisLabel = {...axis.axisLabel, show, margin:11, color:'#39495a', fontWeight:700,fontSize:Math.max(11,Number(axis.axisLabel?.fontSize)||0)};
      axis.nameTextStyle = {...axis.nameTextStyle, color:'#425366', fontWeight:600};
      if (!axis.axisLabel.formatter) axis.axisLabel.formatter = value =>
        Number.isFinite(value) ? value.toLocaleString('en-US',{maximumFractionDigits:4}) : '';
      if (!show) axis.name = '';
      if (axis.position === 'right') axis.offset = show ? visibleRight++ * spacing : 0;
      else if (show) visibleLeft++;
    });
    option.xAxis.axisLabel = {...option.xAxis.axisLabel, color:'#425366', fontWeight:600};
    option.xAxis.nameTextStyle = {...option.xAxis.nameTextStyle, color:'#425366', fontWeight:600};
    option.grid.left = visibleLeft ? option.grid.left : 12;
    option.grid.right = visibleRight ? option.grid.right - (right.length - visibleRight) * lane : 12;
    return option;
  }

  function sizeBars(option, zooms) {
    if (!hasBars) return option;
    const zoom = (zooms || [])[0] || {};
    const start = asTime(zoom.startValue), end = asTime(zoom.endValue);
    const lower = Number.isFinite(start) ? start : first+(last-first)*(zoom.start ?? 0)/100;
    const upper = Number.isFinite(end) ? end : first+(last-first)*(zoom.end ?? 100)/100;
    const width = Math.max(80, element.clientWidth-option.grid.left-option.grid.right);
    for (const series of option.series) if (series.type === 'bar') {
      series.barWidth = barPixelWidth(series.data, lower, upper, width);
    }
    return option;
  }

  function fitChartHeight(option) {
    // Wrapped Chinese explanations must not consume the price plot. Let the
    // component grow naturally instead of introducing an inner scrollbar.
    const height = document.fullscreenElement === shell ? innerHeight : Math.max(
      data.height || 465, (Number(option.grid.top) || 0) + (Number(option.grid.bottom) || 0) + 220);
    element.style.height = `${height}px`;
    if (chart && chart.getHeight() !== height) chart.resize({height});
  }

  const guideKey = (legendKey || '').split('_schema_')[0];
  const drafts = window.__macroGuideDrafts ||= new Map();
  let rows = [];
  let syncControls = () => {};
  let previousCount = 0;
  function installGuides(option) {
    if (!tools || !guideKey) return;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'macro-chart-series-toggle macro-guide-edit';
    button.textContent = '修改参考线';
    button.setAttribute('aria-expanded', 'false');
    tools.append(button);
    const panel = document.createElement('div');
    panel.className = 'macro-guide-panel';
    panel.hidden = true;
    panel.style.cssText = 'padding:10px 12px;background:#f5f8fa;color:#334155;font-size:13px;border-radius:6px';
    panel.innerHTML = `
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <select aria-label="指标与 Y 轴" style="max-width:100%"></select>
        <select aria-label="参考线类型"><option value="fixed">固定值</option><option value="percent">分位数 (%)</option></select>
        <input type="number" step="any" required aria-label="参考线数值" placeholder="输入数值" style="width:110px">
        <button type="button" disabled>增加</button>
        <button type="button" disabled>保存到 GitHub</button>
      </div>
      <div hidden style="margin-top:8px">
        <a href="https://github.com/login/device" target="_blank" rel="noopener noreferrer">打开 GitHub 授权</a>
        <strong></strong>
      </div>
      <div role="status" style="margin-top:6px">正在加载共享参考线…</div>
      <div></div>`;
    element.before(panel);
    const [form, auth, status, list] = panel.children;
    const [source, mode, input, add, save] = form.children;
    const codeLabel = auth.querySelector('strong');
    const entry = drafts.get(guideKey) || {open:false, busy:false};
    drafts.set(guideKey, entry);
    function toggle(open) {
      entry.open = open;
      panel.hidden = !open;
      button.setAttribute('aria-expanded', String(open));
      button.textContent = open ? '完成' : '修改参考线';

    }
    toggle(entry.open);
    button.onclick = () => toggle(panel.hidden);
    const choices = new Map();
    for (const series of option.series) {
      const index = series.yAxisIndex || 0;
      const name = option.yAxis[index].name || base.yAxis[index]?.name || 'Y' + (index + 1);
      const choice = new Option(name + ' · ' + series.name, series.name);
      source.add(choice);
      choices.set(series.name, {series, index, choice});
    }
    const dirty = () => JSON.stringify(entry.draft) !== JSON.stringify(entry.original);
    syncControls = () => {
      for (const [name, {choice}] of choices) {
        choice.hidden = choice.disabled = selected[name] === false;
      }
      if (!source.value || selected[source.value] === false) {
        source.value = [...choices.keys()].find(name => selected[name] !== false) || '';
      }
      add.disabled = !entry.draft || entry.busy || !source.value;
      save.disabled = entry.busy || !dirty();
    };
    function render() {
      if (disposed) return;
      list.replaceChildren();
      rows = [];
      entry.draft.forEach((line, position) => {
        const match = choices.get(line.name);
        const row = document.createElement('div');
        row.style.cssText = 'display:flex;align-items:center;gap:10px;flex-wrap:wrap;border-top:1px solid #dce3ea;padding:6px 0';
        const output = document.createElement('span');
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.textContent = '删除';
        remove.disabled = entry.busy;
        remove.style.marginLeft = 'auto';
        remove.onclick = () => {
          entry.draft.splice(position, 1);
          entry.message = '';
          render();
        };
        const label = line.mode === 'fixed' ? '固定值 ' + line.value : 'P' + line.value;
        row.append(line.name + ' · ' + label, output, remove);
        list.append(row);
        if (!match) { output.textContent = '当前无此指标'; return; }
        rows.push({index:match.index, item:match.series, output, line});
      });
      status.textContent = entry.message || (dirty() ? '更改尚未保存' : '已保存 ' + entry.draft.length + ' 条');
      syncControls();
      updateLayout();
    }
    mode.onchange = () => {
      const percent = mode.value === 'percent';
      input.min = percent ? '0' : '';
      input.max = percent ? '100' : '';
      input.value = percent ? '50' : '';
    };
    add.onclick = () => {
      if (!input.reportValidity() || !source.value || !Number.isFinite(input.valueAsNumber)) return;
      const line = {name:source.value, mode:mode.value, value:input.valueAsNumber};
      if (entry.draft.some(item => item.name === line.name && item.mode === line.mode && item.value === line.value)) {
        status.textContent = '该参考线已存在';
        return;
      }
      entry.draft.push(line);
      entry.message = '';
      input.value = '';
      render();
      input.focus();
    };
    input.onkeydown = event => {
      if (event.key === 'Enter') { event.preventDefault(); add.click(); }
    };
    const result = data.guide_result;
    if (entry.busy && result?.id === entry.requestId) {
      entry.busy = false;
      entry.code = result.code;
      entry.message = result.message;
      if (result.saved) {
        entry.original = copy(entry.draft);
        entry.message = '已同步到 GitHub · ' + entry.draft.length + ' 条';
        sharedGuides().then(charts => { charts[guideKey] = copy(entry.original); });
      }
    }
    if (entry.code) {
      auth.hidden = false;
      codeLabel.textContent = ' 授权码 ' + entry.code;
      save.textContent = '确认并保存';
    }
    save.onclick = () => {
      if (entry.busy || !dirty()) return;
      if (!data.guide_sync) {
        status.textContent = '保存服务尚未就绪，请稍后刷新';
        return;
      }
      entry.busy = true;
      entry.requestId = crypto.randomUUID();
      entry.message = '正在连接 GitHub…';
      render();
      setTriggerValue('save_guides', {id:entry.requestId, draft:entry.draft, original:entry.original});
    };
    entry.render = render;
    if (entry.draft) render();
    else sharedGuides().then(charts => {
      if (disposed || entry.draft) return;
      entry.original = charts[guideKey] || [];
      entry.draft = copy(entry.original);
      render();
    }).catch(() => {
      window.__macroGuideLoad = null;
      status.textContent = '共享参考线读取失败，请刷新重试';
    });
  }

  function guideGraphics(rect, lower, upper) {
    const graphics = [];
    for (const [slot, {index, item, line, output}] of rows.entries()) {
      const id = 'macro-percentile-' + slot;
      const active = selected[item.name] !== false;
      const fixed = line.mode === 'fixed';
      const value = !active ? null : fixed ? line.value :
        visiblePercentile(item.data, lower, upper, line.value);
      const y = value === null ? null : chart.convertToPixel({yAxisIndex:index}, value);
      const ignore = !Number.isFinite(y);
      const color = item.lineStyle?.color || item.itemStyle?.color || '#506780';
      const formatted = fixed ? String(value) : value?.toLocaleString('en-US', {maximumSignificantDigits:6});
      output.textContent = !active ? '图例已隐藏' :
        ignore ? '区间内无数据' : '= ' + formatted;
      graphics.push({id, type:'line', $action:'replace', silent:true, ignore, z:7,
        shape:{x1:rect.x, x2:rect.x + rect.width, y1:y ?? 0, y2:y ?? 0},
        style:{stroke:color, lineWidth:1.5}});
      const right = chart.getModel().getComponent('yAxis', index).option.position === 'right';
      graphics.push({id:id + '-label', type:'text', $action:'replace', silent:true, ignore, z:8,
        x:right ? rect.x + rect.width - 3 : rect.x + 3, y:y ?? 0,
        style:{text:ignore ? '' : item.name + (fixed ? ' 固定值' : ' P' + line.value) + ' · ' + formatted,
          fontSize:11, fill:color, padding:[2,3],
          width:Math.max(20, rect.width - 14), overflow:'truncate',
          align:right ? 'right' : 'left', verticalAlign:y < rect.y + 22 ? 'top' : 'bottom'}});
    }
    for (let slot = rows.length; slot < previousCount; slot++) {
      const id = 'macro-percentile-' + slot;
      graphics.push({id, $action:'remove'}, {id:id + '-label', $action:'remove'});
    }
    previousCount = rows.length;
    return graphics;
  }

  function endpointDate() {
    const model = chart.getModel();
    const rect = model.getComponent('grid').coordinateSystem.getRect();
    const [lower, upper] = model.getComponent('xAxis').axis.scale.getExtent();
    const left = rect.x, width = rect.width, baseline = rect.y + rect.height;
    const y = baseline + 12;
    const ticks = evenDateTicks(lower, upper, width);
    // Fixed, independent IDs avoid graphic-group child reuse dropping labels
    // after resize. Unused slots are hidden when a narrow view needs fewer.
    const labels = Array.from({length:11}, (_,index) => {
      const tick = ticks[index];
      return {id:`macro-date-tick-${index}`,type:'text',$action:'replace',silent:true,
        ignore:!tick,z:20,x:tick ? left+width*tick.fraction : left,y,
        style:{text:tick?.label || '',fill:'#39495a',fontWeight:700,fontSize:width < 110 ? 10 : 12,
          align:index === 0 ? 'left' : index === ticks.length-1 ? 'right' : 'center',
          verticalAlign:'top'}};
    });
    const marks = Array.from({length:11}, (_,index) => {
      const tick = ticks[index];
      const x = tick ? left+width*tick.fraction : left;
      return {id:`macro-date-mark-${index}`,type:'line',$action:'replace',silent:true,
        ignore:!tick,z:20,shape:{x1:x,y1:baseline,x2:x,y2:baseline+9},
        style:{stroke:'#738394',lineWidth:2.5}};
    });
    return [{id:'macro-time-baseline', type:'line', silent:true, z:10,
      shape:{x1:left,y1:baseline,x2:left+width,y2:baseline},
      style:{stroke:'#8594a3',lineWidth:1.5}}, ...labels, ...marks, ...guideGraphics(rect, lower, upper)];
  }

  function observationsAtPointer(params) {
    const rows = (Array.isArray(params) ? params : [params]).filter(row => Array.isArray(row?.value));
    return rows.filter(row => row.axisDim === 'x' && asTime(row.value[0]) === asTime(row.axisValue));
  }

  function styleTooltip(option) {
    const columns = element.clientWidth >= 850 ? 3 : element.clientWidth >= 520 ? 2 : 1;
    const visible = option.series.filter(series => selected[series.name] !== false).length;
    option.grid.top += 24 + 19 * Math.ceil(visible / columns);
    // endpointDate draws the time-axis baseline at the bottom of the grid.
    option.xAxis.position = "bottom";
    option.xAxis.axisLine = {...option.xAxis.axisLine, show:false, onZero:false,
      lineStyle:{...option.xAxis.axisLine?.lineStyle, opacity:0, color:"transparent", width:0}};
    option.xAxis.axisPointer = {...option.xAxis.axisPointer, show:true, snap:true, triggerTooltip:true,
      label:{...option.xAxis.axisPointer?.label, show:true,
        formatter:params => new Date(params.value).toISOString().slice(0,10)}};
    // Draw one horizontal guide at the cursor height. Only the date axis supplies tooltip data.
    const guideAxis = option.yAxis.find(axis => axis.show !== false);
    for (const axis of option.yAxis) {
      axis.axisLine = {...axis.axisLine, show:axis.show !== false, onZero:false,
        lineStyle:{...axis.axisLine?.lineStyle, color:"#8594a3", width:1.5, type:"solid", opacity:1}};
      axis.splitLine = {show:false};
      axis.minorSplitLine = {show:false};
    }
    for (const axis of option.yAxis) axis.axisPointer = {...axis.axisPointer,
      show:axis.show !== false, type:'line', snap:false, triggerTooltip:false, triggerEmphasis:false,
      lineStyle:{color:axis === guideAxis ? '#64748b' : 'transparent',width:1,type:'dashed'}, label:{show:axis.show !== false,
        precision: 'auto', formatter: params => Number(params.value).toLocaleString('en-US',{maximumFractionDigits:4})}};
    const escape = value => value.replace(/[&<>"]/g, ch => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;"}[ch]));
    option.tooltip = {...option.tooltip, trigger:'axis', renderMode:'html', confine:true,
      transitionDuration:0, padding:[3, 7], backgroundColor:'rgba(255,255,255,.72)',
      borderWidth:1, borderColor:'#94a3b8', shadowBlur:0,
      textStyle:{color:'#172033',fontSize:12},
      axisPointer:{...option.tooltip?.axisPointer,type:'line',axis:'x',lineStyle:{color:'#64748b',width:1,type:'dashed'}},
      extraCssText:'pointer-events:none;white-space:normal;overflow:visible;border-radius:3px;',
      formatter:params => {
        const rows = observationsAtPointer(params);
        if (!rows.length) return '';
        const day = new Date(asTime(rows[0].value[0])).toISOString().slice(0,10);
        const items = rows.map(row => {
          const line = (hasPriceGuides ? dailyPriceTooltip([row], shortNames) :
            compactTooltip([row], {}, observationNotes)).split('\n').slice(1).join(' ');
          const split = line.lastIndexOf('：');
          const name = split < 0 ? row.seriesName : line.slice(0, split);
          const value = split < 0 ? line : line.slice(split + 1);
          const axis = option.yAxis[option.series[row.seriesIndex]?.yAxisIndex || 0];
          const unit = (labels[row.seriesName] || '').match(/〔[^〕]*? · ([^〕]+)〕$/)?.[1]
            || (axis?.name?.includes('%') ? '%' : '');
          const suffix = unit && !value.includes(unit) ? (unit === '%' ? '%' : ' '+unit) : '';
          const color = /^#[\da-f]{3,8}$/i.test(row.color) ? row.color : '#64748b';
          return '<span style="overflow-wrap:anywhere"><span style="color:'+color+'">●</span> '+
            escape(name)+' <b>'+escape(value+suffix)+'</b></span>';
        });
        const arrow = 'position:absolute;left:var(--tip-x,50%);bottom:-5px;width:8px;height:8px;transform:translateX(-50%) rotate(45deg);background:rgba(255,255,255,.80);border:solid #94a3b8;border-width:0 1px 1px 0';
        return '<div style="width:max-content;max-width:'+Math.max(80,element.clientWidth-32)+'px;line-height:18px;font-variant-numeric:tabular-nums">'+
          '<b>'+day+'</b><div style="display:grid;grid-template-columns:repeat('+Math.min(columns, items.length)+
          ',minmax(0,auto));gap:1px 14px">'+items.join('')+'</div></div><i aria-hidden="true" style="'+arrow+'"></i>';

      },
      position:(point, params, dom, _rect, size) => {
        const row = observationsAtPointer(params)[0];
        const px = Array.isArray(row?.value) ? chart.convertToPixel({xAxisIndex:0},row.value[0]) : point[0];
        const x = Number.isFinite(px) ? px : point[0];
        const left = Math.max(1,Math.min(x-size.contentSize[0]/2,size.viewSize[0]-size.contentSize[0]-1));
        dom.style.setProperty('--tip-x', (x-left)+'px');
        const top = chart.getModel().getComponent('grid').coordinateSystem.getRect().y;
        return [left,Math.max(0,top-size.contentSize[1]-5)];
      }};
  }

  function updateLayout() {
    if (!chart || disposed) return;
    updateSeriesToggle();
    syncControls();
    refreshPriceGuides(chart.getOption().dataZoom);
    const zooms = chart.getOption().dataZoom;
    const option = sizeBars(compactLegend(styleDataLines(withDrawdownOverlay(axisLayout(presentation())), parseColor), labels, element.clientWidth, selected), zooms);
    styleTooltip(option);
    fitChartHeight(option);
    // ECharts merges matching axis IDs. Clear previous fixed bounds when switching modes.
    for (const axis of option.yAxis) {
      axis.min ??= null;
      axis.max ??= null;
    }
    // Keep an out-of-range level visible, respecting existing price and drawdown bounds.
    for (const {index, item, line} of rows) {
      if (line.mode !== 'fixed' || selected[item.name] === false) continue;
      const axis = option.yAxis[index];
      const level = line.value;
      for (const side of ['min', 'max']) {
        const original = axis[side];
        axis[side] = extent => {
          const bound = typeof original === 'function' ? original(extent) : original;
          const edge = Number.isFinite(bound) ? bound : extent[side];
          if (!Number.isFinite(edge)) return bound;
          const padding = Math.max(Math.abs(level - edge) * .03, Math.abs(level) * .001, 1e-8);
          if (side === 'min' && level <= edge) return level - padding;
          if (side === 'max' && level >= edge) return level + padding;
          return bound;
        };
      }
    }
    if (option.toolbox) option.toolbox.right = 54;
    // Price observations stay intact. Only derived paths and annotations
    // change with the selection; the live dataZoom bounds are preserved.
    const patch = {legend: option.legend, grid: option.grid,
      yAxis: option.yAxis, xAxis: option.xAxis, toolbox: option.toolbox, tooltip:option.tooltip};
    if (hasPriceGuides) {
      patch.series = option.series.map((series, index) => index < base.series.length ?
        {id:series.id, name:series.name, clip:true, markLine:copy(series.markLine)} : {...series,clip:true});
      patch.graphic = priceRatioFooter();
    } else if (hasBars) {
      patch.series = option.series.map(series => ({name:series.name,
        ...(series.type === 'bar' ? {barWidth:series.barWidth} : {})}));
    }
    patch.xAxis = {...patch.xAxis,axisLabel:{...patch.xAxis.axisLabel,show:false},axisTick:{show:false}};
    chart.setOption(patch, {silent:true, replaceMerge:['yAxis']});
    chart.setOption({graphic:endpointDate()}, {silent:true});
    parentElement.__macroChartState = {selected:copy(selected), zoom:chart.getOption().dataZoom,
      period:activePeriod, manualZoom, lockLatest};
  }

  loadEngine().then(echarts => {
    if (disposed) return;
    parseColor = echarts.color.parse;
    const initialZoom = manualZoom && saved?.period === activePeriod && Array.isArray(saved?.zoom)
      ? saved.zoom.map(zoom => {
          // Reapply both boundaries. Do not silently jump back to the latest date.
          const {startValue,endValue,...rest} = zoom;
          const start = Number(zoom.start), end = Number(zoom.end);
          if (!(Number.isFinite(start) && Number.isFinite(end))) {
            return {...rest, startValue, endValue};
          }
          const [lower,upper] = lockLatest ? latestAnchoredRange(start,end) : [start,end];
          return {...rest,start:lower,end:upper};
        })
      : base.dataZoom.map(zoom=>({...zoom,startValue:presetStart(last,activePeriod),endValue:last}));
    if (hasPriceGuides) refreshPriceGuides(initialZoom);
    const option = compactLegend(styleDataLines(withDrawdownOverlay(axisLayout(presentation())), parseColor), labels, element.clientWidth, selected);
    option.series.forEach(series => {series.clip = true;});
    option.aria = {enabled:true};
    styleTooltip(option);
    // A new preset always applies its supplied window; manual zoom only
    // survives updates within that same preset.
    // Keep the presentation's reserved footer space when applying a time window.
    // Raw base/saved zoom options contain the unadjusted slider position.
    option.dataZoom = initialZoom.map((zoom, index) => ({...zoom,
      ...(zoom.type === 'slider' ? {bottom:option.dataZoom[index].bottom} : {})}));
    sizeBars(option, option.dataZoom);
    // Keep toolbox clear of the download/fullscreen buttons.
    if (option.toolbox) option.toolbox.right = 54;
    fitChartHeight(option);
    chart = reusedChart && !reusedChart.isDisposed() ? reusedChart : echarts.init(element, null, {renderer:'canvas'});
    element.__macroChart = chart;
    // Replace the whole option when Streamlit reuses a mounted chart element.
    option.xAxis.axisLabel = {...option.xAxis.axisLabel,show:false};
    option.xAxis.axisTick = {show:false};
    chart.setOption(option, {notMerge:true});
    installGuides(option);
    if (hasPriceGuides || rows.length) updateLayout();
    else chart.setOption({graphic:endpointDate()}, {silent:true});
    chart.getZr().flush();
    element.setAttribute('aria-busy', 'false');
    if (seriesToggle) {
      seriesToggle.disabled = false;
      seriesToggle.onclick = () => {
        const showAll = seriesNames.every(name => selected[name] === false);
        selected = Object.fromEntries(seriesNames.map(name => [name, showAll]));
        rememberSelection();
        updateLayout();
      };
    }
    for (const button of periodButtons) {
      button.disabled = !availablePeriods.includes(button.dataset.period);
      button.onclick = button.disabled ? null : () => {
        activePeriod = button.dataset.period;
        periodStates.set(legendKey,activePeriod); showPeriod();
        manualZoom = false; applyingPreset = true;
        chart.dispatchAction({type:'dataZoom',startValue:presetStart(last,activePeriod),endValue:last});
        applyingPreset = false;
        updateLayout();
        parentElement.__macroChartState = {selected:copy(selected),zoom:chart.getOption().dataZoom,period:activePeriod,manualZoom,lockLatest};
      };
    }
    for (const event of ['legendselectchanged','legendselected','legendunselected',
                         'legendselectall','legendinverseselect']) {
      chart.on(event, params => {
        selected = {...selected, ...copy(params.selected || {})};
        rememberSelection(); updateLayout();
      });
    }
    chart.on('restore', () => {
      selected = Object.fromEntries(base.series.map(series =>
        [series.name, base.legend?.selected?.[series.name] !== false]));
      for (const name of ratioNames) selected[name] = true;
      if (hasDifference) selected[differenceName] = true;
      rememberSelection(); updateLayout();
    });
    chart.on('datazoom', () => {
      if (applyingPreset) return;
      manualZoom = true;
      const [start,end] = chart.getModel().getComponent('dataZoom').getPercentRange();
      if (lockLatest && Math.abs(end-100) > .000001) {
        const [anchoredStart,anchoredEnd] = latestAnchoredRange(start,end);
        applyingPreset = true;
        chart.dispatchAction({type:'dataZoom',start:anchoredStart,end:anchoredEnd});
        applyingPreset = false;
      }
      updateLayout();
      parentElement.__macroChartState = {selected:copy(selected),zoom:chart.getOption().dataZoom,period:activePeriod,manualZoom,lockLatest};
    });
    observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        if (disposed) return;
        chart.resize(); updateLayout();
      });
    });
    observer.observe(shell);
    buttons[0].onclick = () => {
      lockLatest = !lockLatest;
      showLock();
      if (lockLatest) {
        const [start,end] = chart.getModel().getComponent('dataZoom').getPercentRange();
        const [lower,upper] = latestAnchoredRange(start,end);
        applyingPreset = true;
        chart.dispatchAction({type:'dataZoom',start:lower,end:upper});
        applyingPreset = false;
      }
      updateLayout();
      parentElement.__macroChartState = {selected:copy(selected),zoom:chart.getOption().dataZoom,
        period:activePeriod,manualZoom,lockLatest};
    };
    buttons[1].onclick = () => {
      const link = document.createElement('a');
      link.download = 'macro-chart.png';
      link.href = chart.getDataURL({pixelRatio:2, backgroundColor:'#fff'});
      link.click();
    };
    buttons[2].onclick = () => {
      const result = document.fullscreenElement ? document.exitFullscreen() : shell.requestFullscreen?.();
      result?.catch(() => {});
    };
  }).catch(problem => {
    if (disposed) return;
    element.setAttribute('data-testid','macroEChartsChartError');
    element.setAttribute('aria-busy','false');
    error.hidden = false;
    error.textContent = problem.message || '图表加载失败，请刷新页面';
  });

  element.__macroCleanup = () => {
    if (disposed) return;
    delete element.__macroCleanup;
    const entry = drafts.get(guideKey);
    if (entry) delete entry.render;
    shell.querySelector('.macro-guide-edit')?.remove();
    shell.querySelector('.macro-guide-panel')?.remove();
    disposed = true; stopResume(); cancelAnimationFrame(frame); observer?.disconnect();
    if (chart) {
      parentElement.__macroChartState = {selected:copy(selected), zoom:chart.getOption().dataZoom,
        period:activePeriod,manualZoom,lockLatest};
      element.__macroDisposeTimer = setTimeout(() => {
        chart.dispose(); delete element.__macroChart;
      }, 50);
    }
    buttons.forEach(button => { button.onclick = null; });
    periodButtons.forEach(button => { button.onclick = null; });
  };
  return element.__macroCleanup;
}
