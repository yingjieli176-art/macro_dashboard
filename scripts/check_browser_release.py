"""Execute native charts in Chromium; this is CI evidence, not Cloud acceptance."""
import argparse
from datetime import datetime, timezone
import json
import re
from pathlib import Path
import time
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from macro_platform.dashboard_layout import MACRO_DISPLAY_NUMBER

from playwright.sync_api import sync_playwright, expect, Error as PlaywrightError


def observation_date(value):
    """Compare chart dates whether ECharts returns ISO text or epoch milliseconds."""
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).date().isoformat()
    return str(value)[:10]


# CI-only bridge for the pinned native Streamlit component. The production
# bundle has no global ECharts registry. Find its existing instance in React's
# hook chain, then inspect ECharts' actual processed data and scale extents.
# A framework change must fail this probe, never silently skip it. This does
# not replace, patch, or create any chart or observations.
INSTANCE_JS = """element => {
    if (element.__macroChart && !element.__macroChart.isDisposed()) return element.__macroChart;
    const key = Object.keys(element).find(key => key.startsWith('__reactFiber$'));
    let fiber = element[key];
    for (let level=0; fiber && level<30; level++, fiber=fiber.return) {
        for (const candidate of [fiber, fiber.alternate]) {
            let hook = candidate && candidate.memoizedState;
            for (let step=0; hook && step<80; step++, hook=hook.next) {
                const value = hook.memoizedState;
                if (value && typeof value.getModel === 'function' &&
                    typeof value.getDom === 'function' && value.getDom() === element &&
                    !value.isDisposed()) return value;
            }
        }
    }
    throw new Error('Pinned Streamlit ECharts instance probe failed');
}"""


def chart_state(chart):
    return chart.evaluate("""element => {
        const instance = (""" + INSTANCE_JS + """)(element);
        const model = instance.getModel();
        const axes = [];
        model.eachComponent('yAxis', axis => {
            const values = [], references = [];
            let bars = false;
            model.eachSeries(series => {
                if ((series.get('yAxisIndex') || 0) !== axis.componentIndex) return;
                bars ||= series.subType === 'bar';
                for (const line of series.get('markLine')?.data || []) {
                    if (/ · (最高收盘|最新收盘)$/.test(line.name || '') && Number.isFinite(line.yAxis)) references.push(line.yAxis);
                }
                const data = series.getData();
                const dimension = data.mapDimension('y');
                for (let index=0; index<data.count(); index++) {
                    const value = data.get(dimension, index);
                    if (Number.isFinite(value)) values.push(value);
                }
            });
            axes.push({extent: axis.axis.scale.getExtent(),
                       observed: values.length ? [Math.min(...values), Math.max(...values)] : null,
                       samples: values.length, references, bars, scale: axis.get('scale')});
        });
        const grid = model.getComponent('grid').coordinateSystem.getRect();
        const slider = instance.getViewOfComponentModel(model.getComponent('dataZoom', 1));
        const handles = slider._displayables.handles.map(handle => {
            const rect = handle.getBoundingRect().clone();
            rect.applyTransform(handle.getComputedTransform());
            return {x:rect.x+rect.width/2, y:rect.y+rect.height/2};
        });
        return {zoom: model.getComponent('dataZoom').getPercentRange(), axes,
                handles, toolbox: !!model.getComponent('toolbox'),
                grid: {x:grid.x, y:grid.y, width:grid.width, height:grid.height},
                width:instance.getWidth(), height:instance.getHeight()};
    }""")


def assert_visible_axes(state, minimum_axes=2):
    populated = 0
    for axis in state["axes"]:
        assert axis["scale"] == (not axis["bars"]), axis
        if axis["observed"] is None:
            continue
        populated += 1
        low, high = axis["observed"]
        if axis["bars"]:
            low, high = min(low, 0), max(high, 0)
        references = axis.get("references", [])
        if references:
            low, high = min(low, *references), max(high, *references)
        minimum, maximum = sorted(axis["extent"])
        tolerance = max(abs(low), abs(high), 1)*1e-8
        assert minimum <= low+tolerance and maximum >= high-tolerance, axis
        # ECharts expands a constant/single observation before rounding ticks.
        # Keep the tighter bound for varying series, which catches full-history
        # or shared-axis scaling after zoom. Flat data may use up to 20%.
        flat_padding = .20 if high == low else .05
        assert maximum-minimum <= max((high-low)*2, max(abs(low), abs(high), 1)*flat_padding), axis
    assert populated >= minimum_axes, state


def assert_bar_baseline(chart, name):
    state = chart.evaluate("""(element,name) => {
        const chart=element.__macroChart, model=chart.getModel();
        const series=model.getSeries().find(series=>series.name===name);
        const axis=model.getComponent('yAxis',series.get('yAxisIndex')||0);
        const zero=chart.convertToPixel({yAxisIndex:axis.componentIndex},0), data=series.getData();
        const bars=[];
        for(let index=0;index<data.count();index++) {
            const value=data.get(data.mapDimension('y'),index), rect=data.getItemLayout(index);
            if(Number.isFinite(value)&&rect&&Number.isFinite(rect.y)&&Number.isFinite(rect.height))
                bars.push({zeroError:Math.min(Math.abs(rect.y-zero),Math.abs(rect.y+rect.height-zero)),width:rect.width});
        }
        return {type:series.subType,scale:axis.get('scale'),extent:axis.axis.scale.getExtent(),bars};
    }""", name)
    assert state['type'] == 'bar' and state['scale'] is False, state
    assert state['extent'][0] <= 0 <= state['extent'][1], state
    assert state['bars'] and all(bar['zeroError'] < 1 and 0 < bar['width'] <= 17 for bar in state['bars']), state
    return {'zero_baseline':True,'visible_bars':len(state['bars'])}


def exercise_client_zoom(page, chart, minimum_axes=2):
    chart.scroll_into_view_if_needed()
    before = chart_state(chart)
    assert before['toolbox'] is False, 'Removed zoom/back/reset toolbar is still present'
    tools = chart.locator('xpath=..').locator('.macro-chart-tools button')
    expect(tools).to_have_count(4)
    expect(tools.nth(0)).to_have_attribute('aria-label', '锁定最新日期')
    expect(tools.nth(1)).to_have_attribute('aria-label', 'Download as PNG')
    expect(tools.nth(2)).to_have_attribute('aria-label', 'Fullscreen')
    expect(tools.nth(3)).to_have_class('macro-chart-series-toggle')
    box = chart.bounding_box()
    grid = before["grid"]
    start, end = before["zoom"]
    handle = before['handles'][0]
    target = handle['x']+grid["width"]*(end-start)/100*.35
    y = handle['y']
    page.mouse.move(box["x"]+handle['x'], box["y"]+y)
    page.mouse.down()
    page.mouse.move(box["x"]+target, box["y"]+y, steps=12)
    page.mouse.up()
    page.wait_for_timeout(200)
    slider = chart_state(chart)
    assert slider["zoom"][0] > start+.1, (before, slider)
    assert abs(slider['zoom'][1]-100) < 1e-6, slider['zoom']
    assert_visible_axes(slider, minimum_axes=minimum_axes)
    return {"before": before, "slider": slider, "download_and_fullscreen_only": True}


def assert_price_guides_follow_viewport(chart):
    values = chart.evaluate("""element => {
        const instance = (""" + INSTANCE_JS + """)(element), values = [];
        const option = instance.getOption();
        const graphics = (option.graphic || []).flatMap(group => group.elements || [group]);
        function expectedRunningPath(raw) {
            let high = 0;
            return raw.map(([day,value]) => {
                if (!Number.isFinite(value) || value <= 0) return [day,null,value];
                high = Math.max(high,value);
                return [day,(value/high-1)*100,value];
            });
        }
        instance.getModel().eachSeries(series => {
            if (series.id.startsWith('macro-peak-drawdown-')) return;
            const data = series.getData(), y = data.mapDimension('y');
            const raw = instance.getOption().series.find(item => item.name === series.name).data;
            let best = null;
            for (let index=0; index<data.count(); index++) {
                const value = data.get(y, index);
                if (Number.isFinite(value) && (!best || value > best.value)) {
                    best = {value, date:new Date(raw[data.getRawIndex(index)][0]).toISOString().slice(0,10)};
                }
            }
            const guides = series.get('markLine').data;
            const high = guides.find(line => / · 最高收盘$/.test(line.name));
            const current = guides.find(line => / · 最新收盘$/.test(line.name));
            const index = option.series.findIndex(item => item.name === series.name);
            const footer = graphics.find(item => item.id === `macro-price-ratio-${index}`);
            values.push({name:series.name, expected:best, high:high.yAxis,
                label:high.label.formatter, current:current.yAxis,
                ratio_text:footer?.style?.text, footer_bottom:footer?.bottom,
                slider_bottom:option.dataZoom.find(zoom=>zoom.type==='slider').bottom,
                path:option.series.find(item => item.id === `macro-peak-drawdown-${index}`)?.data,
                expected_path:expectedRunningPath(raw),
                grids:option.grid.length, x_axes:option.xAxis.length,
                overlay:option.series.find(item => item.id === `macro-peak-drawdown-${index}`),
                percent_axis:option.yAxis.at(-1),
                zoom_axes:option.dataZoom.map(zoom=>zoom.xAxisIndex),
                latest_time:new Date(raw.filter(point=>Number.isFinite(point[1])).at(-1)[0]).getTime(),
                latest:raw.filter(point=>Number.isFinite(point[1])).at(-1)[1]});
        });
        const difference = option.series.find(s=>s.id==='macro-peak-drawdown-difference');
        if (difference && values.length) {
            const leftIndex = values.some(v=>v.name==='中证2000') ? 2 : 1;
            const equal = new Map(option.series.find(s=>s.id===`macro-peak-drawdown-${leftIndex}`).data);
            const weighted = new Map(option.series.find(s=>s.id==='macro-peak-drawdown-0').data);
            values[0].difference = {
                valid:difference.data.filter(p=>Number.isFinite(p[1])).length,
                correct:difference.data.every(([day,value])=>Number.isFinite(equal.get(day)) && Number.isFinite(weighted.get(day))
                    ? Math.abs(value-(Math.abs(equal.get(day))-Math.abs(weighted.get(day))))<1e-8 : value===null)};
        }
        return values;
    }""")
    assert values
    if 'difference' in values[0]:
        assert values[0]['difference']['valid'] > 0 and values[0]['difference']['correct'], values[0]['difference']
    assert all(value['zoom_axes'] == [[0], [0]] for value in values), values
    assert all(value['grids'] == 1 and value['x_axes'] == 1 for value in values), values
    for value in values:
        assert value['expected'] is not None, value
        assert value['overlay']['xAxisIndex'] == 0, value
        assert value['overlay']['lineStyle']['type'] == 'dashed', value
        assert value['overlay']['name'].endswith(' 回撤比例'), value
        assert value['overlay']['name'] != value['name'], value
        assert value['percent_axis']['position'] == 'right', value
        assert abs(value['high'] - value['expected']['value']) < .00001, value
        assert value['expected']['date'] in value['label'], value
        assert abs(value['current'] - value['latest']) < .00001, value
        percent = -value['expected_path'][-1][1]
        label = '距此前最高收盘回撤'
        assert f'{label} {abs(percent):.2f}%' in (value['ratio_text'] or ''), value
        assert value['footer_bottom'] < value['slider_bottom'], value
        assert value['path'] == value['expected_path'], value
        assert value['path'][0][1] == 0, value
        assert len(value['path']) == len(value['expected_path']), value
        assert abs(value['path'][-1][1] + percent) < .00001, value
        assert value['path'][-1][2] == value['latest'], value
    return values


def exercise_price_historical_window(page, chart):
    """Verify both free historical zoom and the explicit latest-date lock."""
    def drag_right_edge(state):
        box = chart.bounding_box()
        handle = state['handles'][1]
        distance = state['grid']['width'] * (state['zoom'][1]-state['zoom'][0])/100 * .55
        page.mouse.move(box['x']+handle['x'], box['y']+handle['y'])
        page.mouse.down()
        page.mouse.move(box['x']+handle['x']-distance, box['y']+handle['y'], steps=12)
        page.mouse.up()
        return chart_state(chart)

    lock = chart.locator('xpath=..').get_by_role('button', name='锁定最新日期')
    expect(lock).to_have_attribute('aria-pressed', 'false')
    before = chart_state(chart)
    historical = drag_right_edge(before)
    assert historical['zoom'][1] < before['zoom'][1]-.1, (before, historical)
    assert abs(historical['zoom'][0]-before['zoom'][0]) < .1, (before, historical)
    assert_visible_axes(historical, minimum_axes=1)

    lock.click()
    expect(lock).to_have_attribute('aria-pressed', 'true')
    anchored = chart_state(chart)
    assert abs(anchored['zoom'][1]-100) < 1e-6, anchored
    after = drag_right_edge(anchored)
    assert abs(after['zoom'][1]-100) < 1e-6, (anchored, after)
    assert after['zoom'][0] > anchored['zoom'][0]+.1, (anchored, after)
    assert_visible_axes(after, minimum_axes=1)
    guides = assert_price_guides_follow_viewport(chart)
    lock.click()
    expect(lock).to_have_attribute('aria-pressed', 'false')
    return {'unlocked_zoom': historical['zoom'], 'zoom': after['zoom'], 'guides': guides}


def exercise_price_path_legend(page, chart):
    """Daily drawdown is an independent named parameter in the same plot."""
    before = chart_state(chart)['zoom']
    names = chart.evaluate("element => element.__macroChart.getOption().legend[0].data.map(item=>typeof item==='string'?item:item.name).filter(name=>name!=='\\n')")
    for name in names + names:
        point = chart.evaluate("""(element,name) => {
            const chart=element.__macroChart, legend=chart.getModel().getComponent('legend');
            const index=legend.getData().findIndex(item=>item.get('name')===name);
            const view=chart.getViewOfComponentModel(legend);
            const item=view._contentGroup.children().find(item=>item.__legendDataIndex===index);
            const rect=item.getBoundingRect().clone(); rect.applyTransform(item.getComputedTransform());
            return {x:rect.x+rect.width/2,y:rect.y+rect.height/2};
        }""", name)
        chart.scroll_into_view_if_needed()
        box=chart.bounding_box()
        page.mouse.click(box['x']+point['x'],box['y']+point['y'])
        page.wait_for_timeout(100)
        state=chart.evaluate("""element => {
            const chart=element.__macroChart, option=chart.getOption(), visible=[];
            chart.getModel().eachSeries(series=>visible.push({name:series.name,kind:series.id.startsWith('macro-peak-drawdown-')?'drawdown':'price'}));
            const legend=option.legend[0];
            const muted=Object.fromEntries(legend.data.filter(item=>typeof item === 'object')
                .map(item=>[item.name,[item.itemStyle.opacity,item.lineStyle.opacity]]));
            const weights=Object.fromEntries(legend.data.filter(item=>typeof item === 'object')
                .map(item=>[item.name,item.textStyle.fontWeight]));
            return {selected:legend.selected, visible, muted, weights,
                same_label_color:legend.inactiveColor === legend.textStyle.color,
                label_weight:legend.textStyle.fontWeight,
                panel_show:option.yAxis.at(-1).show};
        }""")
        assert state['same_label_color'] and state['label_weight'] == 600, state
        for asset in names:
            assert state['weights'].get(asset, state['label_weight']) == (
                400 if state['selected'].get(asset) is False else 600), state
            assert state['muted'].get(asset) == (
                [0.45, 0.45] if state['selected'].get(asset) is False else None), state
            assert [s['kind'] for s in state['visible'] if s['name']==asset] == (
                [] if state['selected'].get(asset) is False else ['drawdown' if asset.endswith(' 回撤比例') else 'price']), state
        assert state['panel_show'] == any(s['kind']=='drawdown' for s in state['visible']), state
        assert chart_state(chart)['zoom'] == before
    assert_price_guides_follow_viewport(chart)
    tooltip = chart.evaluate("""element => {
        const chart=element.__macroChart, option=chart.getOption();
        const series=option.series.find(s=>s.id.startsWith('macro-peak-drawdown-') && s.data.length>1);
        const point=series.data[1];
        return {text:option.tooltip[0].formatter([{seriesId:series.id,value:point}]),
            expected:point[1].toFixed(2)+'%',date:new Date(point[0]).toISOString().slice(0,10)};
    }""")
    assert '回撤比例' in tooltip['text'] and tooltip['expected'] in tooltip['text'], tooltip
    assert tooltip['date'] in tooltip['text'], tooltip
    return {'independent_daily_drawdown_parameters':True,'all_off_and_restore':True}


def exercise_equity_drawdown(page):
    page.get_by_text(f'{MACRO_DISPLAY_NUMBER["us_drawdown"]}. SPX / RSP · 价格走势与区间高点', exact=True).wait_for(timeout=30000)
    assert page.get_by_text('9B.', exact=False).count() == 0
    baseline = None
    ranges = []
    for period in ("5Y", "1Y", "6M", "3M", "1M", "1Y"):
        page.wait_for_function("document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'", timeout=30000)
        page.locator('[data-testid=macroPeriodControls], [data-testid=stButtonGroup]:visible').nth(MACRO_DISPLAY_NUMBER["us_drawdown"]-1).get_by_text(period, exact=True).click()
        chart = page.locator(f'[class*=st-key-us_equity_drawdown_echarts_schema_]').get_by_test_id(
            re.compile(r"^(macro|st)EChartsChart$"))
        chart.wait_for(timeout=30000)
        page.wait_for_function("selector => document.querySelector(selector)?.getAttribute('aria-busy') === 'false'",
                               arg=f'[class*=st-key-us_equity_drawdown_echarts_schema_] [data-testid$="EChartsChart"]',
                               timeout=30000)
        if baseline is None:
            chart.evaluate("""element => {
                const chart = element.__macroChart;
                for (const series of chart.getOption().series.slice(0, 2)) {
                    if (chart.getOption().legend[0].selected[series.name] !== false)
                        throw new Error('SPX/RSP prices must start hidden');
                    chart.dispatchAction({type:'legendSelect', name:series.name});
                }
            }""")
        points = chart.evaluate("""element => {
            const chart = (""" + INSTANCE_JS + """)(element);
            return chart.getOption().series.filter(series => !series.id.startsWith('macro-peak-drawdown-')).map(series => ({name: series.name,
                latest: series.data.filter(point => Number.isFinite(point[1])).at(-1),
                guides: series.markLine?.data.map(line => ({name:line.name,value:line.yAxis,label:line.label.formatter}))}));
        }""")
        assert len(points) == 2 and all(p['latest'][1] > 0 for p in points), points
        assert all(len(p['guides']) == 2 for p in points), points
        assert_price_guides_follow_viewport(chart)
        if baseline is None:
            baseline = [point['latest'] for point in points]
        assert [point['latest'] for point in points] == baseline, 'Changing the viewport changed the current price'
        ranges.append(period)
    assert page.get_by_text('SPX 最新收盘：', exact=False).count() == 1
    assert page.get_by_text('RSP 最新收盘：', exact=False).count() == 1
    chart = page.locator('[class*=st-key-us_equity_drawdown_echarts_schema_]').get_by_test_id(
        re.compile(r"^(macro|st)EChartsChart$"))
    assert len(chart_state(chart)['axes']) == 3
    zoom = exercise_client_zoom(page, chart, minimum_axes=2)
    assert_price_guides_follow_viewport(chart)
    historical = exercise_price_historical_window(page, chart)
    legend = exercise_price_path_legend(page, chart)
    chart.screenshot(path='browser_equity_drawdown.png')
    return {'range_controls': ranges, 'latest_prices_and_guides': baseline,
            'visible_window_highs_verified': True, 'slider': zoom, 'historical_window':historical, 'path_legend':legend}


def exercise_china_drawdown(page):
    page.get_by_text(f'{MACRO_DISPLAY_NUMBER["cn_drawdown"]}. A股宽基 · 沪深300 / 中证1000 / 中证2000 价格走势', exact=True).wait_for(timeout=30000)
    baseline = None
    for period in ('5Y', '1Y', '6M', '3M', '1M', '1Y'):
        page.wait_for_function("document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'", timeout=30000)
        page.locator('[data-testid=macroPeriodControls], [data-testid=stButtonGroup]:visible').nth(MACRO_DISPLAY_NUMBER["cn_drawdown"]-1).get_by_text(period, exact=True).click()
        selector = f'[class*=st-key-china_equity_drawdown_echarts_schema_]'
        chart = page.locator(selector).get_by_test_id(re.compile(r'^(macro|st)EChartsChart$'))
        chart.wait_for(timeout=30000)
        page.wait_for_function("selector => document.querySelector(selector)?.getAttribute('aria-busy') === 'false'",
                               arg=selector+' [data-testid$="EChartsChart"]', timeout=30000)
        points = chart.evaluate("""element => {
            const instance = (""" + INSTANCE_JS + """)(element);
            return instance.getOption().series.filter(s => !s.id.startsWith('macro-peak-drawdown-')).map(s => ({name:s.name,
                latest:s.data.filter(p=>Number.isFinite(p[1])).at(-1),
                guides:s.markLine?.data.map(line=>({name:line.name,value:line.yAxis,label:line.label.formatter}))}));
        }""")
        assert [p['name'] for p in points] == ['沪深300', '中证1000', '中证2000'], points
        assert all(p['latest'][1] > 0 for p in points), points
        assert all(len(p['guides']) == 2 for p in points), points
        assert_price_guides_follow_viewport(chart)
        if baseline is None: baseline = [point['latest'] for point in points]
        assert [point['latest'] for point in points] == baseline, 'Changing the viewport changed China current prices'
    zoom = exercise_client_zoom(page, chart, minimum_axes=1)
    assert_price_guides_follow_viewport(chart)
    historical = exercise_price_historical_window(page, chart)
    legend = exercise_price_path_legend(page, chart)
    chart.screenshot(path='browser_china_drawdown.png')
    return {'latest_prices_and_guides':baseline, 'visible_window_highs_verified':True, 'slider':zoom, 'historical_window':historical, 'path_legend':legend}


def wait_for_page(page, url):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_function("document.querySelectorAll('[data-testid=macroPeriodControls]').length >= 8", timeout=60000)
    page.wait_for_function("document.querySelectorAll('[data-testid=macroEChartsChart][aria-busy=false], [data-testid=stEChartsChart][aria-busy=false]').length >= 8 || document.querySelector('[data-testid=macroEChartsChartError]')", timeout=60000)
    failures = page.locator('.macro-chart-error:not([hidden])').all_text_contents()
    assert not failures, failures


def check_mobile_layout(page):
    """Rotate the actual painted charts; no alternate renderer or test data."""
    probe = """element => {
        const chart = (""" + INSTANCE_JS + """)(element), model = chart.getModel();
        const grid = model.getComponent('grid').coordinateSystem.getRect();
        const legend = model.getComponent('legend');
        const view = chart.getViewOfComponentModel(legend);
        const rect = view.group.getBoundingRect().clone();
        rect.applyTransform(view.group.getComputedTransform());
        const axes = [];
        model.eachComponent('yAxis', axis => axes.push({
            show: axis.get('show'), name: axis.get('name'),
            scale: axis.get('scale'), offset: axis.get('offset')}));
        return {width:chart.getWidth(), grid:{x:grid.x,y:grid.y,width:grid.width,height:grid.height},
            legend_type:legend.get('type'), legend_data:legend.get('data').map(item => typeof item === 'string' ? item : item.name).filter(x => x !== '\\n'),
            legend_bounds:{x:rect.x,y:rect.y,width:rect.width,height:rect.height}, axes,
            series:chart.getOption().series.map(s => ({name:s.name,axis:s.yAxisIndex,type:s.type,data:s.data})),
            zoom:model.getComponent('dataZoom').getPercentRange()};
    }"""
    charts = page.get_by_test_id(re.compile(r"^(macro|st)EChartsChart$"))
    before = charts.evaluate_all("elements => elements.map(element => (" + probe + ")(element))")
    report = []
    for width, height in ((390, 844), (844, 390), (360, 800), (1440, 1000)):
        page.set_viewport_size({"width": width, "height": height})
        page.wait_for_timeout(600)
        states = charts.evaluate_all("elements => elements.map(element => (" + probe + ")(element))")
        for index in range(charts.count()):
            check_even_date_axis(charts.nth(index))
        for original, state in zip(before, states):
            assert state['series'] == original['series'], (
                width, 'observations changed',
                [(s['name'], s['axis'], len(s['data']), s['data'][:1]) for s in original['series']],
                [(s['name'], s['axis'], len(s['data']), s['data'][:1]) for s in state['series']])
            assert state['zoom'] == original['zoom'], (width, 'zoom changed')
            assert len(state['axes']) == len(original['axes'])
            for index, axis in enumerate(state['axes']):
                if not any(s['axis'] == index for s in state['series']):
                    # Reserved R slots retain identity during a source outage;
                    # the client hides their empty scale on every viewport.
                    assert not axis['show'] and not axis['name'], (width, index, axis)
                    continue
                bars = any(s['type'] == 'bar' and s['axis'] == index for s in state['series'])
                assert axis['show'] and axis['name'] and axis['scale'] == (not bars), state
            assert state['grid']['width'] > 80, (width, state)
            assert state['grid']['height'] >= 120, (width, 'wrapped legend squeezed plot', state['grid'])
            if state['width'] <= 700:
                assert state['legend_type'] == 'plain', state
                assert state['legend_data'] == list(dict.fromkeys(series['name'] for series in state['series'])), state
                bounds = state['legend_bounds']
                assert bounds['x'] >= -1 and bounds['x']+bounds['width'] <= state['width']+1, state
                assert bounds['y']+bounds['height'] <= state['grid']['y']-24, state
                assert state['width']-state['grid']['width'] < original['width']-original['grid']['width'], state
            else:
                assert state['legend_type'] == original['legend_type'], state
                # ECharts containLabel can reserve different tick-label widths
                # at different canvas sizes. Check exact restoration only when
                # returning to the original width, and containment everywhere.
                assert state['grid']['x'] >= 0 and state['grid']['x'] + state['grid']['width'] <= state['width'] + 1, state
                if abs(state['width'] - original['width']) < 1:
                    assert abs(state['grid']['x'] - original['grid']['x']) < 1, state
                assert [axis['offset'] for axis in state['axes']] == [axis['offset'] for axis in original['axes']], state
        report.append({'viewport': [width, height], 'charts': len(states),
                       'min_plot_width': min(state['grid']['width'] for state in states)})
        if width == 390:
            charts.nth(3).scroll_into_view_if_needed()
            page.screenshot(path='browser_mobile.png')
    assert page.get_by_test_id(re.compile(r"^(macro|st)EChartsChartError$")).count() == 0
    return report


def exercise_legend_axes(page, chart):
    """Click real legend hit targets, including shared and re-packed axes."""
    chart.scroll_into_view_if_needed()
    state_js = """element => {
        const chart = (""" + INSTANCE_JS + """)(element), option = chart.getOption();
        const model = chart.getModel();
        const rect = model.getComponent('grid').coordinateSystem.getRect();
        return {axes:option.yAxis.map(a=>({show:a.show,offset:a.offset,inverse:a.inverse})),
            selected:option.legend[0].selected, width:rect.width,
            series:option.series.map(s=>({name:s.name,axis:s.yAxisIndex,data:s.data})),
            zoom:model.getComponent('dataZoom').getPercentRange()};
    }"""
    def snapshot():
        return chart.evaluate(state_js)

    def click(name):
        # A background source completion can remount the chart between lookup
        # and scrolling. Retry only this pre-click action, never a toggle.
        for attempt in range(3):
            try:
                chart.scroll_into_view_if_needed()
                break
            except PlaywrightError as error:
                if 'not attached to the DOM' not in str(error) or attempt == 2:
                    raise
                page.wait_for_function("document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'", timeout=30000)
                chart.wait_for(state='visible', timeout=30000)
        point = chart.evaluate("""(element,name) => {
            const chart = (""" + INSTANCE_JS + """)(element);
            const model = chart.getModel().getComponent('legend');
            const index = model.getData().findIndex(item=>item.get('name')===name);
            const view = chart.getViewOfComponentModel(model);
            const item = view._contentGroup.children().find(item=>item.__legendDataIndex===index);
            if(!item) throw new Error('Missing legend target: '+name);
            const rect = item.getBoundingRect().clone();
            rect.applyTransform(item.getComputedTransform());
            return {x:rect.x+rect.width/2,y:rect.y+rect.height/2};
        }""", name)
        box = chart.bounding_box()
        page.mouse.click(box['x']+point['x'], box['y']+point['y'])
        page.wait_for_timeout(100)
        state = snapshot()
        assert state['series'] == original['series'], 'Legend changed raw observations or axis mapping'
        assert state['zoom'] == original['zoom'], ('Legend reset zoom', name, original['zoom'], state['zoom'])
        assert [a['inverse'] for a in state['axes']] == [a['inverse'] for a in original['axes']]
        return state

    original = snapshot()
    names = [s['name'] for s in original['series']]
    axis_ids = [s['axis'] for s in original['series']]
    if len(original['axes']) == len(original['series']) == len(set(axis_ids)):
        # Chart 4 uses three independent Y axes: toggling one legend item must
        # hide only that index's own axis, not a shared axis.
        for series in original['series']:
            state = click(series['name'])
            hidden_axis = series['axis']
            assert state['axes'][hidden_axis]['show'] is False
            assert all(axis['show'] is True for index, axis in enumerate(state['axes'])
                       if index != hidden_axis)
            state = click(series['name'])
            assert state['axes'] == original['axes']
        state = click(names[-1])
        viewport = page.viewport_size
        page.set_viewport_size({'width':844 if viewport['width'] < 700 else 390, 'height':844})
        page.wait_for_timeout(300)
        rotated = snapshot()
        assert rotated['axes'][axis_ids[-1]]['show'] is False
        assert rotated['selected'] == state['selected']
        assert rotated['series'] == original['series'] and rotated['zoom'] == original['zoom']
        page.set_viewport_size(viewport)
        page.wait_for_timeout(300)
        state = click(names[-1])
        assert state['axes'] == original['axes']
        for name in names:
            state = click(name)
        assert all(axis['show'] is False for axis in state['axes'])
        for name in names:
            state = click(name)
        assert state['axes'] == original['axes']
        return {'independent_axes':True, 'per_series_axis_toggle':True,
                'rotation_preserved':True, 'all_off_and_restore':True,
                'data_and_zoom_preserved':True}
    shared = [s['name'] for s in original['series'] if s['axis']==1]
    last = next(s['name'] for s in original['series'] if s['axis']==2)
    state = click(last)
    assert state['axes'][2]['show'] is False and state['width'] > original['width']
    state = click(shared[0])
    assert state['axes'][1]['show'] is True, 'Shared axis disappeared with another series visible'
    viewport = page.viewport_size
    page.set_viewport_size({'width':844 if viewport['width'] < 700 else 390, 'height':844})
    page.wait_for_timeout(300)
    rotated = snapshot()
    assert rotated['axes'][2]['show'] is False
    assert rotated['selected'] == state['selected']
    assert rotated['series'] == original['series'] and rotated['zoom'] == original['zoom']
    page.set_viewport_size(viewport)
    page.wait_for_timeout(300)
    state = click(shared[1])
    assert state['axes'][1]['show'] is False
    state = click(last)
    assert state['axes'][2]['show'] is True and state['axes'][2]['offset'] == 0
    state = click(names[0])
    assert state['axes'][0]['show'] is False
    state = click(last)
    assert all(a['show'] is False for a in state['axes'])
    for name in names:
        state = click(name)
    assert state['axes'] == original['axes'], 'Restored axes changed identity or offsets'
    assert abs(state['width']-original['width']) < 1
    return {'shared_axis':True, 'empty_axis_hidden':True, 'spacing_reclaimed':True, 'rotation_preserved':True,
            'all_off_and_restore':True, 'data_and_zoom_preserved':True}


def exercise_yen_legend(page):
    chart = page.locator('[class*=st-key-japan_rates_adaptive_default_schema_]').get_by_test_id(
        re.compile(r"^(macro|st)EChartsChart$"))
    chart.scroll_into_view_if_needed()
    inspect = """element => {
        const chart=element.__macroChart, option=chart.getOption();
        const yen=option.series.find(s=>s.name==='USD/JPY (R3)');
        const model=chart.getModel().getComponent('legend'), view=chart.getViewOfComponentModel(model);
        const index=model.getData().findIndex(item=>item.get('name')===yen.name);
        const item=view._contentGroup.children().find(item=>item.__legendDataIndex===index);
        const rect=item.getBoundingRect().clone(); rect.applyTransform(item.getComputedTransform());
        return {show:option.yAxis[yen.yAxisIndex].show!==false,data:yen.data,
            point:{x:rect.x+rect.width/2,y:rect.y+rect.height/2},
            zoom:chart.getModel().getComponent('dataZoom').getPercentRange()};
    }"""
    original = chart.evaluate(inspect)
    assert original['show'] and len(original['data']) > 200
    for expected in (False, True):
        box = chart.bounding_box()
        point = chart.evaluate(inspect)['point']
        page.mouse.click(box['x']+point['x'], box['y']+point['y'])
        page.wait_for_timeout(100)
        state = chart.evaluate(inspect)
        assert state['show'] is expected, state
        assert state['data'] == original['data'] and state['zoom'] == original['zoom']
    return {'completed_fx_observations':True, 'axis_hides_and_restores':True, 'data_and_zoom_preserved':True}


def exercise_range_legend_persistence(page, prefix, group_index):
    """Real legend clicks survive remounts while each requested period changes X."""
    inspect = """element => {
        const chart=element.__macroChart, option=chart.getOption();
        return {selected:option.legend[0].selected,
            axes:option.yAxis.map(a=>({show:a.show,offset:a.offset,scale:a.scale})),
            series:option.series.map(s=>({name:s.name,axis:s.yAxisIndex||0,type:s.type,data:s.data})),
            zoom:chart.getModel().getComponent('dataZoom').getPercentRange()};
    }"""
    def chart_for(period):
        chart=page.locator(f'[class*=st-key-{prefix}_schema_] [data-testid=macroEChartsChart][aria-busy=false]')
        chart.wait_for(timeout=30000)
        page.wait_for_function("args => document.querySelector(args[0])?.dataset.period === args[1]", arg=[f"[class*=st-key-{prefix}_schema_] [data-testid=macroEChartsChart]",period])
        return chart

    def toggle(chart, name):
        chart.scroll_into_view_if_needed()
        point=chart.evaluate("""(element,name) => {
            const chart=element.__macroChart, model=chart.getModel().getComponent('legend');
            const index=model.getData().findIndex(item=>item.get('name')===name);
            const item=chart.getViewOfComponentModel(model)._contentGroup.children()
                .find(item=>item.__legendDataIndex===index);
            if(!item) throw new Error('Missing legend target: '+name);
            const rect=item.getBoundingRect().clone();rect.applyTransform(item.getComputedTransform());
            return {x:rect.x+rect.width/2,y:rect.y+rect.height/2};
        }""", name)
        box=chart.bounding_box()
        page.mouse.click(box['x']+point['x'],box['y']+point['y'])
        page.wait_for_timeout(100)

    chart=chart_for('1Y')
    original=chart.evaluate(inspect)
    last_axis=max(s['axis'] for s in original['series'])
    hidden=[s['name'] for s in original['series'] if s['axis']==last_axis]
    # A shared line/bar axis should regain a tight line scale when its bar
    # series is hidden, then restore zero when that bar is selected again.
    shared_bars=[s['name'] for s in original['series'] if s['type']=='bar' and s['axis']==0]
    hidden.extend(shared_bars)
    shared=[s['name'] for s in original['series'] if s['axis']==1]
    if last_axis != 1 and len(shared)>1:
        hidden.append(shared[0])
    for name in hidden:toggle(chart,name)
    expected=chart.evaluate(inspect)
    assert expected['axes'][last_axis]['show'] is False
    assert all(expected['selected'][name] is False for name in hidden)
    if shared_bars:
        assert original['axes'][0]['scale'] is False and expected['axes'][0]['scale'] is True
    if len(shared)>1:assert expected['axes'][1]['show'] is True
    windows={}
    for period in ('1M','6M','1Y'):
        page.locator('[data-testid=macroPeriodControls], [data-testid=stButtonGroup]:visible').nth(group_index).get_by_text(period,exact=True).click()
        chart=chart_for(period)
        state=chart.evaluate(inspect)
        assert all(state['selected'].get(name) is False for name in hidden), (prefix,period,state['selected'])
        assert state['axes']==expected['axes'], (prefix,period,state['axes'],expected['axes'])
        assert state['series']==original['series'], 'Range switch changed raw observations'
        windows[period]=state['zoom'][1]-state['zoom'][0]
    assert windows['1M'] < windows['6M'] < windows['1Y'], windows
    # A later re-selection is also carried into a different month.
    for name in hidden:toggle(chart,name)
    page.locator('[data-testid=macroPeriodControls], [data-testid=stButtonGroup]:visible').nth(group_index).get_by_text('3M',exact=True).click()
    state=chart_for('3M').evaluate(inspect)
    assert all(state['selected'].get(name,True) for name in hidden)
    assert all(axis['show'] for axis in state['axes'])
    page.locator('[data-testid=macroPeriodControls], [data-testid=stButtonGroup]:visible').nth(group_index).get_by_text('1Y',exact=True).click()
    assert all(axis['show'] for axis in chart_for('1Y').evaluate(inspect)['axes'])
    return {'hidden_choices_preserved':True,'axis_visibility_preserved':True,
            'reselected_choices_preserved':True,'period_windows':windows,'observations_unchanged':True}



def check_even_date_axis(chart):
    state = chart.evaluate("""element => {
        const chart=element.__macroChart, option=chart.getOption();
        const ticks=(option.graphic || []).flatMap(item=>item.elements || [])
            .filter(item=>item.id?.startsWith('macro-date-tick-') && !item.ignore && item.style?.text)
            .map(item=>({text:item.style.text,x:item.x,y:item.y,size:item.style.fontSize}));
        const dates=option.series.flatMap(s=>s.data.filter(p=>Number.isFinite(p[1])).map(p=>Number(p[0])));
        const first=Math.min(...dates), last=Math.max(...dates), zoom=option.dataZoom[0];
        const end=Math.min(last,Number.isFinite(zoom.endValue) ? zoom.endValue : first+(last-first)*(zoom.end??100)/100);
        const day=new Date(end).toISOString().slice(0,10);
        return {ticks,end:`${day.slice(2,4)}/${day.slice(5,7)}-${day.slice(8,10)}`,
            nativeLabels:option.xAxis[0].axisLabel.show};
    }""")
    ticks = state['ticks']
    assert len(ticks) >= 2 and state['nativeLabels'] is False, state
    assert ticks[-1]['text'] == state['end'], state
    for tick in ticks:
        assert re.fullmatch(r'\d{2}/\d{2}-\d{2}', tick['text']), state
        assert 8 <= tick['size'] <= 9 and abs(tick['y']-ticks[0]['y']) < .1, state
    gaps = [right['x']-left['x'] for left,right in zip(ticks,ticks[1:])]
    assert min(gaps) > 0 and max(gaps)-min(gaps) < .1, state
    return state


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8501")
    parser.add_argument("--output", default="browser_acceptance.json")
    args = parser.parse_args()
    report = {"environment": "CI offline repository snapshots", "url": args.url,
              "cloud_verified": False, "checks": [], "status": "failed"}
    started = time.perf_counter()
    errors = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda error: errors.append({"message": str(error), "stack": error.stack}))
            wait_for_page(page, args.url)
            groups = page.locator('[data-testid=macroPeriodControls], [data-testid=stButtonGroup]:visible')
            page.wait_for_function("document.querySelectorAll('[data-testid=macroPeriodControls]').length >= 8", timeout=60000)
            page.get_by_text(f"{MACRO_DISPLAY_NUMBER[15]}. Japan Government Yields & Nikkei 225", exact=False).wait_for(timeout=60000)
            charts = page.get_by_test_id(re.compile(r"^(macro|st)EChartsChart$"))
            page.wait_for_function("document.querySelectorAll('[data-testid=macroEChartsChart][aria-busy=false], [data-testid=stEChartsChart][aria-busy=false]').length >= 8", timeout=60000)
            # Exercise the actual drawn chart 3, not merely the backend options.
            curve_scope = page.locator('[class*=st-key-normal_treasury_range_echarts_schema_]')
            curve = curve_scope.get_by_test_id('macroEChartsChart')
            expect(curve).to_have_attribute('data-render-version', '4', timeout=30000)
            expect(curve).to_have_attribute('aria-busy', 'false', timeout=30000)
            old_period = curve.get_attribute('data-period')
            curve_scope.get_by_role('button', name='5Y', exact=True).click()
            expect(curve).to_have_attribute('data-period', '5Y')
            curve.evaluate("""element => {
                element.__macroChart.dispatchAction({type:'legendSelect', name:'10Y−2Y (R1)'});
                element.__macroChart.getZr().flush();
            }""")
            page.mouse.move(0, 0)
            evidence = curve.evaluate("""element => {
                const chart = element.__macroChart, model = chart.getModel();
                const grid = model.getComponent('grid').coordinateSystem.getRect();
                const axis = model.getComponent('yAxis', 1);
                const extent = axis.axis.scale.getExtent();
                const zero = chart.convertToPixel({yAxisIndex:1}, 0);
                const lines = [];
                for (const item of chart.getZr().storage.getDisplayList(true)) {
                    if (item.ignore || item.invisible || !item.getBoundingRect) continue;
                    if (item.style?.opacity === 0 || item.style?.stroke === 'transparent') continue;
                    const bounds = item.getBoundingRect().clone();
                    const transform = item.getComputedTransform();
                    if (transform) bounds.applyTransform(transform);
                    if (bounds.width >= grid.width * .9 && bounds.height < 4 &&
                        Math.abs(bounds.y + bounds.height / 2 - zero) < 3) {
                        lines.push({type:item.type, stroke:item.style?.stroke, bounds:[bounds.x,bounds.y,bounds.width,bounds.height]});
                    }
                }
                const x = chart.getOption().xAxis[0];
                return {extent, zero, top:grid.y, bottom:grid.y+grid.height,
                        xLine:x.axisLine, lines};
            }""")
            assert evidence['extent'][0] < 0 < evidence['extent'][1], evidence
            assert evidence['top'] < evidence['zero'] < evidence['bottom'], evidence
            assert evidence['xLine']['show'] is False and evidence['xLine']['onZero'] is False, evidence
            assert not evidence['lines'], evidence
            report['chart3_no_zero_reference_line'] = evidence
            print('PASS chart 3 actual render has no automatic zero line', flush=True)
            if old_period and old_period != '5Y':
                curve_scope.get_by_role('button', name=old_period, exact=True).click()
                expect(curve).to_have_attribute('data-period', old_period)
            treasury_scope = page.locator('[class*=st-key-normal_yield10_range_echarts_schema_]').filter(
                has=page.locator('.macro-chart-series-toggle'))
            treasury_chart = treasury_scope.get_by_test_id('macroEChartsChart')
            toggle = treasury_scope.locator('.macro-chart-series-toggle:not(.macro-guide-edit)')
            expect(toggle).to_be_enabled(timeout=30000)
            get_selection = """element => {
                const option = (""" + INSTANCE_JS + """)(element).getOption();
                return {names:option.series.map(s=>s.name),
                    selected:option.legend[0].selected,
                    zoom:option.dataZoom[0]};
            }"""
            original = treasury_chart.evaluate(get_selection)
            toggle.click()
            expect(toggle).to_have_text('显示全部参数')
            hidden = treasury_chart.evaluate(get_selection)
            assert all(hidden['selected'][name] is False for name in original['names']), hidden
            assert hidden['zoom'] == original['zoom'], hidden
            toggle.click()
            expect(toggle).to_have_text('隐藏全部参数')
            restored = treasury_chart.evaluate(get_selection)
            assert all(restored['selected'][name] is True for name in original['names']), restored
            report['treasury_series_toggle'] = 'hide and restore all with the same zoom'
            print('PASS chart series toggle in Chromium', flush=True)
            page.get_by_text(f"{MACRO_DISPLAY_NUMBER[10]}. VIX & VIX3M Term Structure", exact=True).wait_for(timeout=30000)
            page.get_by_text(f"{MACRO_DISPLAY_NUMBER[11]}. Precious Metals", exact=True).wait_for(timeout=30000)
            # Chart fragments can add controls and canvases after initial paint.
            chart_positions = len(MACRO_DISPLAY_NUMBER)
            expect(groups).to_have_count(chart_positions, timeout=60000)
            page.wait_for_function("""() => {
                const app = document.querySelector('[data-testid=stApp]');
                const charts = [...document.querySelectorAll('[data-testid=macroEChartsChart], [data-testid=stEChartsChart]')];
                return app?.getAttribute('data-test-script-state') === 'notRunning' &&
                    charts.every(chart => chart.__macroChart && chart.getAttribute('aria-busy') === 'false');
            }""", timeout=60000)
            assert charts.count() >= 8
            assert page.get_by_test_id("stException").count() == 0
            assert page.get_by_test_id(re.compile(r"^(macro|st)EChartsChartError$")).count() == 0
            # Confirm actual canvas paint, not just a server-emitted option.
            paints = charts.evaluate_all("""elements => elements.map(element => {
                const canvases = [...element.querySelectorAll('canvas')];
                return canvases.some(canvas => {
                    if (!canvas.width || !canvas.height) return false;
                    const data = canvas.getContext('2d').getImageData(0,0,canvas.width,canvas.height).data;
                    for (let i=3; i<data.length; i+=4) if(data[i]>0) return true;
                    return false;
                });
            })""")
            assert all(paints), paints
            # Freeze/resume the actual test page like a discarded background
            # tab, then verify immediate recovery preserves every observation
            # and saved legend/period choice. No production dashboard is opened.
            before_resume = charts.evaluate_all("elements => elements.map(e => {const o=e.__macroChart.getOption(); return [o.series.map(s=>s.data.length),o.legend[0].selected,e.dataset.period];})")
            lifecycle = page.context.new_cdp_session(page)
            lifecycle.send('Page.setWebLifecycleState', {'state':'frozen'})
            page.wait_for_timeout(1200)
            lifecycle.send('Page.setWebLifecycleState', {'state':'active'})
            page.evaluate("window.dispatchEvent(new Event('pageshow')); document.dispatchEvent(new Event('visibilitychange'))")
            after_resume = charts.evaluate_all("elements => elements.map(e => {const o=e.__macroChart.getOption(); return [o.series.map(s=>s.data.length),o.legend[0].selected,e.dataset.period];})")
            assert after_resume == before_resume, {'before':before_resume,'after':after_resume}
            assert charts.evaluate_all("elements => elements.every(e => e.getAttribute('aria-busy') === 'false')")
            report['background_resume'] = {'frozen_page_resumed':True,'observations_and_choices_preserved':True}
            lifecycle.detach()
            missing_positions = page.get_by_text("该图表目前没有可验证的有效观测数据", exact=False).count()
            assert len(paints) + missing_positions == chart_positions, (len(paints), missing_positions, chart_positions)
            report["checks"].append({"chart_positions": chart_positions, "painted_native_charts": len(paints),
                                      "missing_positions_are_explicit": True})
            bank_chart = page.locator('[class*=st-key-hk_7_range_adaptive_default_schema_]').get_by_test_id(
                re.compile(r"^(macro|st)EChartsChart$"))
            bank_chart.wait_for(timeout=30000)
            bank_state = bank_chart.evaluate("""element => {
                const option = element.__macroChart.getOption();
                return {axes: option.yAxis.length,
                    series: option.series.map(s => ({name:s.name, axis:s.yAxisIndex, points:s.data.length}))};
            }""")
            assert bank_state['axes'] == 3, bank_state
            assert len(bank_state['series']) == 7, bank_state
            assert '1M HIBOR' in bank_state['series'][0]['name'], bank_state
            assert all(s['axis'] == 2 and s['points'] >= 1000 for s in bank_state['series'][-3:]), bank_state
            report['bank_ah_premiums'] = bank_state
            policy = page.locator('[class*=st-key-normal_corridor_range_echarts_schema_]').get_by_test_id(
                re.compile(r"^(macro|st)EChartsChart$"))
            policy.wait_for(timeout=30000)
            policy_state = policy.evaluate("""element => {
                const option = (""" + INSTANCE_JS + """)(element).getOption();
                return {axes:option.yAxis.map(a=>({name:a.name,scale:a.scale})),
                    series:option.series.map(s=>({name:s.name,type:s.type,axis:s.yAxisIndex,
                        first:s.data[0],last:s.data[s.data.length-1],samples:s.data.length}))};
            }""")
            usage = next(s for s in policy_state['series'] if s['name'] == 'SRF 实际用量 (R1)')
            assert usage['type'] == 'bar' and usage['axis'] == 1 and usage['samples'] > 1200, policy_state
            assert '十亿美元' in policy_state['axes'][1]['name'], policy_state
            assert policy_state['axes'][1]['scale'] is False, policy_state
            policy.scroll_into_view_if_needed()
            page.screenshot(path='browser_srf_usage.png')
            report['srf_usage'] = policy_state
            yield_chart = page.locator('[class*=st-key-normal_yield10_range_echarts_schema_]').get_by_test_id(
                re.compile(r"^(macro|st)EChartsChart$"))
            yield_chart.wait_for(timeout=30000)
            yield_names = yield_chart.evaluate("""element => (""" + INSTANCE_JS + """)(element)
                .getOption().series.map(s=>s.name)""")
            assert yield_names == ['10年期名义收益率（DGS10）','10年期实际收益率（TIPS · DFII10，右轴）','10年期盈亏平衡通胀率（BEI · T10YIE，右轴）'], yield_names
            page.get_by_text('2. US Treasury Yield Structure · 10Y', exact=True).scroll_into_view_if_needed()
            page.screenshot(path='browser_ten_year_tips.png')
            report['ten_year_tips'] = yield_names
            copper_tcrc = page.locator('[class*=st-key-copper_tcrc_adaptive_default_schema_]').get_by_test_id(
                re.compile(r"^(macro|st)EChartsChart$"))
            copper_tcrc.wait_for(timeout=30000)
            tcrc_state = copper_tcrc.evaluate("""element => {
                const chart = (""" + INSTANCE_JS + """)(element);
                const option = chart.getOption();
                return {axes:option.yAxis.map(a=>a.name),
                    gasoline:option.series.find(s=>s.name.startsWith("新加坡汽油裂解价差"))?.yAxisIndex,
                    series:option.series
                    .filter(s=>/^(TC[（ ]|RC[（ ])/.test(s.name))
                    .map(s=>({name:s.name, axis:s.yAxisIndex, data:s.data,
                              markers:s.showSymbol, cadence:s.observation_cadence}))};
            }""")
            assert len(tcrc_state['axes']) == 4 and tcrc_state['gasoline'] == 3, tcrc_state
            assert len(tcrc_state['series']) == 2, tcrc_state
            from macro_platform.copper_tcrc import load_tcrc_snapshot
            history = load_tcrc_snapshot()
            for series in tcrc_state['series']:
                assert series['axis'] in (0, 1) and series['markers'], series
                assert len(series['data']) == len(history), series
                assert [observation_date(point[0]) for point in series['data']] == history.observation_date.dt.strftime('%Y-%m-%d').tolist(), series
            assert page.get_by_text(re.compile(r'^动态Y轴：|^数据观测日：|^实际观测日：')).count() == 0
            assert page.get_by_text('TC / RC（近半年已核实报价）', exact=True).count() == 0
            copper_names = page.locator('[class*=st-key-copper_flow_adaptive_default_schema_]').get_by_test_id(
                re.compile(r"^(macro|st)EChartsChart$")).evaluate("""element => (""" + INSTANCE_JS + """)(element)
                    .getOption().series.map(s=>s.name)""")
            assert len(copper_names) == 7 and not any(name.startswith(('TC（', 'RC（')) for name in copper_names), copper_names
            titles = page.locator('.section-title').all_text_contents()
            copper_index = titles.index(f'{MACRO_DISPLAY_NUMBER[13]}. Copper Flow & WTI')
            tcrc_title = f'{MACRO_DISPLAY_NUMBER["copper_tcrc"]}. Copper TC/RC · 铜精矿加工费'
            assert titles[copper_index + 1] == tcrc_title, titles
            page.get_by_text(tcrc_title, exact=True).scroll_into_view_if_needed()
            page.screenshot(path='browser_copper_tcrc.png')
            report['copper_tcrc'] = tcrc_state
            report["equity_drawdown"] = exercise_equity_drawdown(page)
            report["china_drawdown"] = exercise_china_drawdown(page)
            # All five controls exist for every position, including unavailable charts.
            report["controls"] = groups.all_text_contents()
            for index in range(chart_positions):
                for label in ("5Y", "1Y", "6M", "3M", "1M"):
                    # React Aria's selected toggle changes its accessible
                    # name; the visible range label stays stable.
                    assert groups.nth(index).get_by_text(label, exact=True).count() == 1, (index, label, report["controls"][index])
            # Verify the actual frontend formatter, not merely backend names.
            legend_labels = page.get_by_test_id(re.compile(r"^(macro|st)EChartsChart$")).evaluate_all("""elements => elements.map(element => {
                const option = element.__macroChart.getOption();
                return option.series.filter(s => !s.id?.startsWith('macro-peak-drawdown-')).map(s => {
                    const formatter = option.legend[0].formatter;
                    return {name:s.name, label:formatter(s.name).replaceAll('\\n','')};
                });
            })""")
            for chart_labels in legend_labels:
                for label in chart_labels:
                    assert '〔' in label['label'] and '〕' in label['label'], label
            report['readable_axis_legends'] = legend_labels
            cds_title = f'{MACRO_DISPLAY_NUMBER["nvidia_cds"]}. AI Credit · 公司CDS信用风险'
            page.get_by_text(cds_title, exact=True).wait_for()
            cds_chart = page.locator('[class*=st-key-nvidia_cds_adaptive_default_schema_]').get_by_test_id(
                re.compile(r"^(macro|st)EChartsChart$"))
            cds_chart.wait_for(timeout=30000)
            cds_state = cds_chart.evaluate("""element => {
                const chart = (""" + INSTANCE_JS + """)(element);
                return chart.getOption().series.map(s => ({name:s.name, axis:s.yAxisIndex,
                    markers:s.showSymbol, connect:s.connectNulls,
                    valid:s.data.filter(p=>Number.isFinite(p[1])).length,
                    last:s.data.at(-1),
                    gaps:s.data.filter(p=>p[1]===null).length}));
            }""")
            primary = {'NVIDIA 5Y', 'AMD 5Y', 'Alphabet 5Y（谷歌）', 'Microsoft 5Y（微软）', 'Amazon 5Y（亚马逊）'}
            assert primary <= {series['name'] for series in cds_state}, cds_state
            assert [series['name'] for series in cds_state if series['name'].startswith('NVIDIA 5Y')] == ['NVIDIA 5Y'], cds_state
            nvidia = cds_chart.evaluate("""element => {
                const option = element.__macroChart.getOption();
                const series = option.series.find(s => s.name === 'NVIDIA 5Y');
                const date = '2026-11-12';
                const point = series.data.find(p => new Date(p[0]).toISOString().slice(0,10) === date);
                return {note: series.observationNotes?.[date], tooltip: option.tooltip[0].formatter(
                    [{seriesName: series.name, value: point}])};
            }""")
            assert '盘中参考' in nvidia['note'] and '盘中参考' in nvidia['tooltip'], nvidia
            for name, axis in (('CDX HY 5Y（参考）', 1), ('CDX IG 5Y（参考）', 2)):
                found = next(s for s in cds_state if s['name'] == name)
                assert found['axis'] == axis and found['valid'] > 0, found
            for name in sorted(primary):
                found = next(s for s in cds_state if s['name'] == name)
                assert found['valid'] > 10 and found['markers'] and not found['connect'], found
                assert found['axis'] == 0, found
            # Offline acceptance has no verified HY OAS repository snapshot.
            # Missing data must be disclosed rather than synthesized.
            assert page.get_by_text('HY OAS（R1）暂未取得 FRED 观测，稍后自动重试。', exact=True).count() == 1
            assert page.get_by_text('IG OAS（R2）暂未取得 FRED 观测，稍后自动重试。', exact=True).count() == 1
            report['ai_cds'] = cds_state
            report['ai_cds_zoom'] = exercise_client_zoom(page, cds_chart, minimum_axes=1)
            risk_chart = page.locator('[class*=st-key-us_equity_risk_adaptive_default_schema_]').get_by_test_id(
                re.compile(r"^(macro|st)EChartsChart$"))
            risk_chart.wait_for(timeout=30000)
            risk_ratio = risk_chart.evaluate("""element => {
                const option = element.__macroChart.getOption();
                const curves = Object.fromEntries(option.series.map(s => [s.name, s]));
                const vix = new Map(curves['VIX'].data);
                const move = new Map(curves['MOVE 债市波动率（R4）'].data);
                const ratio = curves['MOVE/VIX (R5)'];
                const valid = ratio.data.filter(p => Number.isFinite(p[1]));
                return {axes:option.yAxis.length, axis:ratio.yAxisIndex,
                    axis_names:option.yAxis.map(a=>a.name),
                    ratio_label:option.legend[0].formatter(ratio.name).replace(/\\s/g,''),
                    vix_label:option.legend[0].formatter('VIX').replace(/\\s/g,''),
                    connect:ratio.connectNulls, count:valid.length,
                    matched:valid.every(([day,value]) => vix.get(day)>0 && move.get(day)>0 &&
                        // Chart adapters serialize each value to 8 decimals.
                        Math.abs(value-move.get(day)/vix.get(day))<1e-8)};
            }""")
            assert risk_ratio['axes'] == 8 and risk_ratio['axis'] == 5, risk_ratio
            assert risk_chart.evaluate("""e => {
                const axes = new Map(e.__macroChart.getOption().series.map(s => [s.name, s.yAxisIndex]));
                return axes.get('VIX') === 0 && axes.get('VIXEQ') === 7 && axes.get('VIXEQ/VIX (R2)') === 2;
            }""")
            assert risk_ratio['count'] > 100 and risk_ratio['matched'] and not risk_ratio['connect'], risk_ratio
            assert '年化波动率（%）' in risk_ratio['vix_label'], risk_ratio
            assert 'R5·×' in risk_ratio['ratio_label'], risk_ratio
            assert 'R1' in risk_ratio['axis_names'][1] and 'pts' in risk_ratio['axis_names'][1], risk_ratio
            assert all('%' in risk_ratio['axis_names'][i] for i in (6, 7)), risk_ratio
            report['move_vix'] = risk_ratio
            report['move_vix_zoom'] = exercise_client_zoom(page, risk_chart, minimum_axes=6)
            risk_chart.scroll_into_view_if_needed()
            before = risk_chart.evaluate("""e => {
                e.__macroChart.__reuseEvidence = 'period-test';
                return e.__macroChart.getModel().getComponent('dataZoom').getPercentRange()[0];
            }""")
            box = risk_chart.bounding_box()
            page.mouse.move(box['x']+box['width']*.4, box['y']+box['height']*.6)
            page.mouse.wheel(0,-250)
            page.wait_for_timeout(300)
            state = chart_state(risk_chart)
            assert state['zoom'][0] > before, state['zoom']
            assert_visible_axes(state, minimum_axes=8)
            assert risk_chart.evaluate("e => e.__macroChart.getOption().yAxis.every(a => typeof a.min !== 'number' && typeof a.max !== 'number')")
            lock = risk_chart.locator('xpath=..').get_by_role('button', name='锁定最新日期')
            expect(lock).to_have_attribute('aria-pressed', 'false')
            lock.click()
            expect(lock).to_have_attribute('aria-pressed', 'true')
            risk_chart.scroll_into_view_if_needed()
            box = risk_chart.bounding_box()
            for position, delta in ((.15,-250),(.8,350),(.5,-180)):
                page.mouse.move(box['x']+box['width']*position,box['y']+box['height']*.6)
                page.mouse.wheel(0,delta)
                page.wait_for_timeout(250)
                state = chart_state(risk_chart)
                assert abs(state['zoom'][1]-100) < 1e-6, state['zoom']
                assert_visible_axes(state, minimum_axes=8)
                check_even_date_axis(risk_chart)
            lock.click()
            expect(lock).to_have_attribute('aria-pressed', 'false')
            time_label = page.locator('[class*=st-key-us_equity_risk_adaptive_default_schema_] [data-testid=macroChartTime]')
            observation_label = time_label.inner_text()
            assert re.fullmatch(r'最新数据：(?:\d{4}-\d{2}-\d{2}|暂无有效观测)', observation_label), observation_label
            period_started = time.perf_counter()
            groups.nth(MACRO_DISPLAY_NUMBER[9]-1).get_by_text('1M',exact=True).click()
            page.wait_for_function("document.querySelector('[class*=st-key-us_equity_risk_adaptive_default_schema_] [data-testid=macroEChartsChart]')?.dataset.period === '1M'")
            assert risk_chart.evaluate("e => e.__macroChart.__reuseEvidence") == 'period-test'
            report['native_period_latency_ms'] = round((time.perf_counter()-period_started)*1000,2)
            groups.nth(MACRO_DISPLAY_NUMBER[9]-1).get_by_text('1Y',exact=True).click()
            page.wait_for_function("document.querySelector('[class*=st-key-us_equity_risk_adaptive_default_schema_] [data-testid=macroEChartsChart]')?.dataset.period === '1Y'")
            report['wheel_and_period'] = {'left_and_right_axes_rescaled':True,'instance_reused':True,'observation_date_only':True}
            page.screenshot(path='browser_ai_cds.png')
            # Use a real HK chart to exercise every server range with raw prices.
            for label in ("5Y", "1Y", "6M", "3M", "1M", "1Y"):
                groups.nth(MACRO_DISPLAY_NUMBER[5]-1).get_by_text(label, exact=True).click()
                page.locator(f"[class*=st-key-hk_5_range_adaptive_default_schema_]").get_by_test_id(re.compile(r"^(macro|st)EChartsChart$")).wait_for(timeout=30000)
                page.wait_for_function("document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'",
                                       timeout=30000)
                assert page.get_by_test_id(re.compile(r"^(macro|st)EChartsChartError$")).count() == 0
            assert page.get_by_test_id("stRadio").count() == 0
            assert page.get_by_text("Rebased 100", exact=True).count() == 0
            page.get_by_text(f"{MACRO_DISPLAY_NUMBER[14]}. China Government Yields & US 5Y Real Yield", exact=False).wait_for()
            assert page.get_by_text("China & Japan Government Yield Curves", exact=False).count() == 0
            groups.nth(MACRO_DISPLAY_NUMBER[14]-1).get_by_text("3M", exact=True).click()
            china_selected = page.locator("[class*=st-key-china_rates_adaptive_default_schema_]").get_by_test_id(re.compile(r"^(macro|st)EChartsChart$"))
            china_selected.wait_for(timeout=30000)
            page.wait_for_function("""() => {
                const element = document.querySelector('[class*=st-key-china_rates_adaptive_default_schema_] [aria-busy=false]');
                if (!element) return false;
                try { return Boolean((""" + INSTANCE_JS + """)(element).getModel()); }
                catch (_) { return false; }
            }""", timeout=30000)
            china_index = china_selected.evaluate("""element => {
                const option = (""" + INSTANCE_JS + """)(element).getOption();
                const series = option.series.find(s => s.name === '沪深300 (R2)');
                return {axis:series.yAxisIndex, points:series.data.filter(p=>Number.isFinite(p[1])).length,
                        unit:option.yAxis[series.yAxisIndex].name, axes:option.yAxis.length};
            }""")
            assert china_index['axis'] == 2 and china_index['axes'] == 3, china_index
            assert china_index['points'] > 30 and 'pts' in china_index['unit'], china_index
            report['china_rates_csi300'] = china_index
            groups.nth(MACRO_DISPLAY_NUMBER[15]-1).get_by_text("1M", exact=True).click()
            china_selected.wait_for(timeout=30000)
            groups.nth(MACRO_DISPLAY_NUMBER[14]-1).get_by_text("1Y", exact=True).click()
            groups.nth(MACRO_DISPLAY_NUMBER[15]-1).get_by_text("1Y", exact=True).click()
            report["checks"].append({"china_japan_separate": True, "country_ranges_independent": True})
            page.get_by_text(f"{MACRO_DISPLAY_NUMBER[16]}. 日元套息分析", exact=False).wait_for()
            carry = page.locator('[class*=st-key-yen_carry_adaptive_default_schema_]').get_by_test_id(
                re.compile(r"^(macro|st)EChartsChart$"))
            japan_chart = page.locator('[class*=st-key-japan_rates_adaptive_default_schema_]').get_by_test_id(
                re.compile(r"^(macro|st)EChartsChart$"))
            # A range rerun mounts the component before its ECharts instance.
            # Wait for actual readiness; a persistent failure still times out.
            page.wait_for_function("""() => {
                const element = document.querySelector('[class*=st-key-japan_rates_adaptive_default_schema_] [aria-busy=false]');
                if (!element) return false;
                try { return Boolean((""" + INSTANCE_JS + """)(element).getModel()); }
                catch (_) { return false; }
            }""", timeout=30000)
            japan_series = japan_chart.evaluate("""element => {
                const chart = (""" + INSTANCE_JS + """)(element);
                return chart.getOption().series.map(s => ({name:s.name, axis:s.yAxisIndex,
                    valid:s.data.filter(p=>Number.isFinite(p[1])).length}));
            }""")
            assert len(japan_series) == 7, japan_series
            for name, axis in (("Japan 30Y",0), ("Japan 30Y−10Y (R1)",1)):
                found = next(s for s in japan_series if s["name"] == name)
                assert found["axis"] == axis and found["valid"] > 200, found
            report["japan_thirty_year"] = japan_series
            holdings_chart = page.locator('[class*=st-key-japan_holdings_adaptive_default_schema_]').get_by_test_id(
                re.compile(r"^(macro|st)EChartsChart$"))
            holdings_chart.wait_for(timeout=30000)
            report["japan_holdings_zoom"] = exercise_client_zoom(page, holdings_chart, minimum_axes=4)
            report["japan_holdings_ranges"] = exercise_range_legend_persistence(
                page, 'japan_holdings_adaptive_default', MACRO_DISPLAY_NUMBER["japan_holdings"]-1)
            report["yen_carry_zoom"] = exercise_client_zoom(page, carry, minimum_axes=4)
            carry_axes = carry.evaluate("element => element.__macroChart.getOption().yAxis.map(axis => axis.name)")
            assert len(carry_axes) == 7, carry_axes
            option_series = carry.evaluate("e=>e.__macroChart.getOption().series.map(s=>({name:s.name,axis:s.yAxisIndex,data:s.data}))")
            iv_history = next(s for s in option_series if 'QCAM月度' in s['name'])
            assert iv_history['axis'] == 5 and len(iv_history['data']) >= 36, iv_history['name']
            rr = next(s for s in option_series if 'Risk Reversal' in s['name'])
            assert rr['axis'] == 6 and rr['data'][-1][1] < 0, rr['name']
            report['yen_options'] = {'monthly_history_points':len(iv_history['data']),
                                     'risk_reversal_points':len(rr['data']), 'independent_rr_axis':True}
            assert not any('TIC' in name or '机构外债' in name for name in carry_axes), carry_axes
            report["cftc_columns"] = assert_bar_baseline(carry, 'CFTC JPY speculative net (R2)')
            report["yen_carry_ranges"] = exercise_range_legend_persistence(
                page, 'yen_carry_adaptive_default', MACRO_DISPLAY_NUMBER[16]-1)
            chart = page.locator('[class*=st-key-hk_5_range_adaptive_default_schema_]').get_by_test_id(re.compile(r"^(macro|st)EChartsChart$"))
            report["client_zoom"] = exercise_client_zoom(page, chart)
            report["monthly_growth_columns"] = assert_bar_baseline(chart, 'M2 MoM')
            copper = page.locator('[class*=st-key-copper_flow_adaptive_default_schema_]').get_by_test_id(
                re.compile(r"^(macro|st)EChartsChart$"))
            report["copper_context_zoom"] = exercise_client_zoom(page, copper, minimum_axes=5)
            copper_names = copper.evaluate("element => element.__macroChart.getOption().series.map(s => s.name)")
            assert not any("VVIX" in name for name in copper_names), copper_names
            assert any("WTI" in name for name in copper_names), copper_names
            report["copper_without_vvix"] = copper_names
            tail = page.locator('[class*=st-key-vix_term_structure_adaptive_default_schema_]').get_by_test_id(
                re.compile(r"^(macro|st)EChartsChart$"))
            report["tail_risk_zoom"] = exercise_client_zoom(page, tail, minimum_axes=5)
            sentiment = tail.evaluate("element => element.__macroChart.getOption().series.map(s => ({name:s.name,axis:s.yAxisIndex,valid:s.data.filter(p=>Number.isFinite(p[1])).length}))")
            for name, axis in (("VIX/VIX3M (R1)", 1), ("VVIX/VIX (R4)", 4),
                               ("9D/30D (R1)", 1), ("SPX P/C 63D MA (R6)", 6)):
                series = next(s for s in sentiment if s['name'] == name)
                assert series['axis'] == axis and series['valid'] > 150, series
            assert any('VVIX' in s['name'] for s in sentiment), sentiment
            assert not any('VIX3M−VIX' in s['name'] for s in sentiment), sentiment
            report['spx_sentiment'] = sentiment
            report["mobile_layout"] = check_mobile_layout(page)
            report['even_date_axis'] = [check_even_date_axis(charts.nth(index))
                                       for index in range(charts.count())]
            # The mobile-layout sweep resizes every chart and can trigger a
            # Streamlit fragment rerun. Wait for the app to settle, then resolve
            # the replacement DOM node rather than scrolling a detached chart.
            page.wait_for_function(
                "document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'",
                timeout=30000,
            )
            liquidity = page.locator('[class*=st-key-sp500_nikkei_ratio_adaptive_default_schema_]').get_by_test_id(
                re.compile(r"^(macro|st)EChartsChart$"))
            liquidity.wait_for(state="visible", timeout=30000)
            report['legend_axes_desktop'] = exercise_legend_axes(page, liquidity)
            page.set_viewport_size({'width':390, 'height':844})
            page.wait_for_timeout(300)
            report['legend_axes_mobile'] = exercise_legend_axes(page, liquidity)
            report['yen_legend_mobile'] = exercise_yen_legend(page)
            page.set_viewport_size({'width':1440, 'height':1000})
            report['yen_legend_desktop'] = exercise_yen_legend(page)
            report['range_legend_desktop'] = {
                'relative_strength':exercise_range_legend_persistence(page,'sp500_nikkei_ratio_adaptive_default',MACRO_DISPLAY_NUMBER[4]-1),
                'hong_kong':exercise_range_legend_persistence(page,'hk_5_range_adaptive_default',MACRO_DISPLAY_NUMBER[5]-1),
                'volatility':exercise_range_legend_persistence(page,'vix_term_structure_adaptive_default',MACRO_DISPLAY_NUMBER[10]-1),
            }
            page.set_viewport_size({'width':390,'height':844})
            page.wait_for_timeout(300)
            report['range_legend_mobile'] = {
                'relative_strength':exercise_range_legend_persistence(page,'sp500_nikkei_ratio_adaptive_default',MACRO_DISPLAY_NUMBER[4]-1),
                'hong_kong':exercise_range_legend_persistence(page,'hk_5_range_adaptive_default',MACRO_DISPLAY_NUMBER[5]-1),
                'volatility':exercise_range_legend_persistence(page,'vix_term_structure_adaptive_default',MACRO_DISPLAY_NUMBER[10]-1),
            }
            page.set_viewport_size({'width':1440,'height':1000})
            freshness = page.get_by_text(re.compile(rf'^数据最新时间 · {chart_positions} 张图'))
            freshness.click()
            page.get_by_test_id('stDataFrame').first.wait_for()
            assert page.get_by_test_id('stDataFrame').count() >= 2
            assert page.get_by_text('独立数据源核对', exact=True).count() == 0
            page.screenshot(path='browser_freshness.png')
            freshness.click()
            report['all_source_freshness_overview'] = {'chart_positions':chart_positions,'observation_dates_visible':True}
            report["checks"].append({"slider": True, "download_and_fullscreen_only": True,
                                      "processed_observations_fit_independent_axes": True})
            # Two separate browser contexts produce independent Streamlit
            # sessions. Session B must not overwrite session A's range.
            # Fix A's choice before opening B. B's cold start can complete a
            # shared background fetch and cause a full rerun in A; clicking
            # A's old fragment during that rerun tests a stale event race,
            # rather than whether B preserves A's already selected period.
            groups.nth(MACRO_DISPLAY_NUMBER[5]-1).get_by_text('1M', exact=True).click()
            expected_a = page.locator('[class*="st-key-hk_5_range_adaptive_default"]').get_by_test_id(re.compile(r"^(macro|st)EChartsChart$"))
            expected_a.wait_for(timeout=30000)
            context_b = browser.new_context(viewport={"width": 1440, "height": 1000})
            page_b = context_b.new_page()
            page_b.on('pageerror', lambda error: errors.append({"message": str(error), "stack": error.stack}))
            try:
                wait_for_page(page_b, args.url)
            except Exception:
                page_b.screenshot(path='browser_session_b.png', full_page=True)
                report['session_b_failure'] = {
                    'charts': page_b.get_by_test_id(re.compile(r"^(macro|st)EChartsChart$")).count(),
                    'exceptions': page_b.get_by_test_id('stException').all_text_contents(),
                    'renderer_errors': page_b.get_by_test_id(re.compile(r"^(macro|st)EChartsChartError$")).all_text_contents(),
                    'explicit_missing': page_b.get_by_text('该图表目前没有可验证的有效观测数据', exact=False).count(),
                }
                raise
            page_b.wait_for_function("document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'", timeout=30000)
            expected_a.wait_for(timeout=30000)
            page_b.locator('[data-testid=macroPeriodControls], [data-testid=stButtonGroup]:visible').nth(MACRO_DISPLAY_NUMBER[5]-1).get_by_text('3M', exact=True).click()
            expected_b = page_b.locator('[class*=st-key-hk_5_range_adaptive_default_schema_]').get_by_test_id(re.compile(r"^(macro|st)EChartsChart$"))
            expected_b.wait_for(timeout=30000)
            assert expected_a.count() == 1 and expected_b.count() == 1
            assert expected_a.get_attribute('data-period') == '1M'
            assert expected_b.get_attribute('data-period') == '3M'
            for current, expected in ((page, expected_a), (page_b, expected_b)):
                current.locator('.st-key-refresh_market_overview').get_by_role('button').click()
                assert current.locator('.st-key-refresh_watchlist_quotes').count() == 0
                assert current.get_by_text('自选观察', exact=True).count() == 0
                expected.wait_for(timeout=30000)
                assert current.get_by_test_id('stException').count() == 0
                assert current.get_by_test_id(re.compile(r"^(macro|st)EChartsChartError$")).count() == 0
            assert expected_a.count() == 1 and expected_b.count() == 1
            assert expected_a.get_attribute('data-period') == '1M'
            assert expected_b.get_attribute('data-period') == '3M'
            report['checks'].append({'isolated_browser_sessions': 2,
                                     'manual_market_refresh': True, 'watchlist_removed': True,
                                     'range_preserved': True})
            context_b.close()
            assert not errors, errors
            page.screenshot(path="browser_acceptance.png", full_page=True)
            report["checks"].append({"hk_ranges": 5, "raw_prices_only": True})
            report["status"] = "passed"
            browser.close()
    except Exception as error:
        report["failure"] = str(error)
        raise
    finally:
        report["page_errors"] = errors
        report["seconds"] = round(time.perf_counter()-started, 3)
        Path(args.output).write_text(json.dumps(report, indent=2)+"\n")


if __name__ == "__main__":
    main()
