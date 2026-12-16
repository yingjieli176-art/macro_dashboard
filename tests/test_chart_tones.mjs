import fs from 'node:fs/promises';
import assert from 'node:assert/strict';
const source = await fs.readFile(new URL('../macro_platform/frontend/linked_charts.js', import.meta.url), 'utf8');
const {styleDataLines} = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
const parse = s => [...s.slice(1).match(/../g).map(x => parseInt(x, 16)), 1];
const chart = {series: [
  {type:'line', lineStyle:{width:2.4, type:'dashed', color:'#dc2626'}},
  {type:'line', lineStyle:{width:0, color:'#112233'}},
  {type:'bar', itemStyle:{color:'#15803d'}}
]};
styleDataLines(chart, parse);
const [line, hidden, bar] = chart.series;
assert.equal(line.lineStyle.width, 2.9);
assert.equal(line.lineStyle.type, 'dashed');
assert.equal(line.lineStyle.color, '#b35b54');
assert.equal(line.itemStyle.color, line.lineStyle.color);
assert.equal(hidden.lineStyle.width, 0);
assert.equal(bar.itemStyle.color, '#15803d');
