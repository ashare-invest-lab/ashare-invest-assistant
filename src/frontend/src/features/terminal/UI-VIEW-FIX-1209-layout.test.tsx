import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { render } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { expect, it, vi } from 'vitest';
import type { TerminalRow } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { ChartPanel } from './ChartPanel';
import { DEFAULT_V } from './layout';

vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: () => <div>日 K 图</div> }));
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: () => <div>分时图</div> }));

const css = readFileSync(resolve(__dirname, '../../styles.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
const klineSelector = '.center-body .chart-wrap.kline';
const intradaySelector = '.center-body .chart-wrap.intraday';

function rule(selector: string) {
  const block = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].find(([, name]) => name.trim() === selector);
  expect(block, selector).toBeDefined();
  return block![2];
}

function declaration(block: string, property: string) {
  return block.match(new RegExp(`(?:^|;)\\s*${property}\\s*:\\s*([^;]+)`))?.[1].trim() ?? '';
}

function pixels(value: string, label: string) {
  expect(value, label).toMatch(/^\d+(?:\.\d+)?px$/);
  return Number.parseFloat(value);
}

function rulePx(selector: string, property: string) {
  return pixels(declaration(rule(selector), property), `${selector} ${property}`);
}

// 会让它失败的错误实现：改回 flex: 0 1 170px、把高度降到 150px，或删掉 .center-body 前缀。
it('终端中栏分时固定为 170px 且不可收缩', () => {
  const block = rule(intradaySelector);
  expect(declaration(block, 'height')).toBe('170px');
  expect(declaration(block, 'flex')).toMatch(/^(none|0\s+0\s+170px)$/);
});

// 会让它失败的错误实现：把日K最低高度恢复到 240px 或加到 300px。
it('终端日K占用剩余空间，最低高度至少 100px 且低于旧值 240px', () => {
  const height = rulePx(klineSelector, 'min-height');
  expect(height).toBeGreaterThanOrEqual(100);
  expect(height).toBeLessThan(240);
  expect(declaration(rule(klineSelector), 'flex')).toMatch(/^1\s+1\s+0(?:px|%)?$/);
});

// 会让它失败的错误实现：删掉中栏 overflow-y 或将其改为 hidden。
it('终端中栏垂直空间不足时可滚动', () => {
  expect(['auto', 'scroll']).toContain(declaration(rule('.terminal .panel.center-body'), 'overflow-y'));
});

// 会让它失败的错误实现：日K最低高度设为 300px，导致 720px 视口下分时无法完整可见。
it('1280×720 视口的默认中栏可容纳固定分时和日K最低高度', () => {
  const padding = declaration(rule('.terminal'), 'padding').split(/\s+/);
  const bottomPadding = pixels(padding[2] ?? padding[0], '.terminal padding-bottom');
  const fixedHeights = ['.viewport-hint', '.topbar', '.risk-footer', '.term-toolbar', '.rz-sep.v'];
  const contentHeight = 720 - bottomPadding - fixedHeights.reduce((sum, selector) => sum + rulePx(selector, 'height'), 0);
  const centerHeight = contentHeight * DEFAULT_V.main / 100;
  // 估算，未验证：行情头 33px、两个标题各 22px、间隔 6px、边框 4px。
  const chartChrome = 33 + 22 * 2 + 6 + 4;
  const klineBudget = centerHeight - chartChrome - rulePx(intradaySelector, 'height');
  expect(klineBudget).toBeGreaterThanOrEqual(rulePx(klineSelector, 'min-height'));
});

// 会让它失败的错误实现：改了任一图表容器的类名，CSS 选择器没有跟上。
it('ChartPanel 渲染与 CSS 对应的日K和分时容器类名', () => {
  const row: TerminalRow = {
    security_code: '600000.SH', name: '示例银行', security_type: 'stock', in_watchlist: true, focus: false,
    quote: null, holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
    data_status: 'unavailable', data_as_of: null,
  };
  const { container } = render(<AppProviders client={makeQueryClient(true)}>
    <MemoryRouter><ChartPanel row={row} suggestion={undefined} /></MemoryRouter>
  </AppProviders>);
  expect(container.querySelector('.chart-wrap.kline')).toBeInTheDocument();
  expect(container.querySelector('.chart-wrap.intraday')).toBeInTheDocument();
});
