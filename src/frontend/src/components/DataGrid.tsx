/**
 * 表格封装（plan §2.10）：业务代码只用这里的列定义，不直接依赖 AG Grid。
 * 仅使用 AG Grid Community（MIT）—— 禁止引入 ag-grid-enterprise 或任何企业功能（eslint no-restricted-imports 兜底）。
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { AgGridReact } from 'ag-grid-react';
import {
  AllCommunityModule, ModuleRegistry, colorSchemeDark, themeBalham,
  type ColDef, type GetRowIdParams, type GridApi, type ICellRendererParams, type RowClassParams,
} from 'ag-grid-community';

import { ASYNC_TX_WAIT_MS, ROW_BUFFER, planRowUpdate } from './gridBatch';

ModuleRegistry.registerModules([AllCommunityModule]);

const gridTheme = themeBalham.withPart(colorSchemeDark).withParams({
  backgroundColor: '#0f141c',
  foregroundColor: '#d7dee8',
  headerBackgroundColor: '#121925',
  headerTextColor: '#9aa4b0',
  borderColor: '#1f2835',
  rowHoverColor: '#16202e',
  selectedRowBackgroundColor: '#15233a',
  accentColor: '#3b82f6',
  fontSize: 12,
  headerFontSize: 11,
  rowHeight: 28,
  headerHeight: 26,
  spacing: 4,
  fontFamily: '-apple-system, "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", "Segoe UI", sans-serif',
  wrapperBorderRadius: 0,
});

const LOCALE_ZH = {
  noRowsToShow: '暂无数据', loadingOoo: '加载中…', page: '页', of: '/', to: '至', next: '下一页', previous: '上一页',
  sortAscending: '升序', sortDescending: '降序', sortUnSort: '取消排序', columnMenu: '列菜单',
};

export interface DataColumn<T> {
  key: string;
  header: string;
  width?: number;
  flex?: number;
  align?: 'left' | 'right' | 'center';
  numeric?: boolean;
  sortable?: boolean;
  pinned?: 'left' | 'right';
  /** 排序/默认展示用的原始值 */
  value?: (row: T) => string | number | null;
  /** 渲染依赖原始值以外的数据时，异步更新提交后强制刷新该列的已更新单元格 */
  refreshOnRowUpdate?: boolean;
  render?: (row: T) => ReactNode;
  tooltip?: (row: T) => string | undefined;
}

export interface DataGridProps<T> {
  rows: T[];
  columns: DataColumn<T>[];
  getRowId: (row: T) => string;
  selectedId?: string | null;
  onRowClick?: (row: T) => void;
  onRowDoubleClick?: (row: T) => void;
  rowClass?: (row: T) => string | undefined;
  loading?: boolean;
  emptyText?: string;
  testId?: string;
  rowHeight?: number;
  /** T-F21：行情类高频刷新的表格打开，按行增量批量更新（见 planRowUpdate） */
  batchUpdates?: boolean;
}

export function DataGrid<T>({ rows, columns, getRowId, selectedId, onRowClick, onRowDoubleClick, rowClass, loading, emptyText, testId, rowHeight, batchUpdates }: DataGridProps<T>) {
  const colDefs = useMemo<ColDef<T>[]>(
    () =>
      columns.map((c) => ({
        colId: c.key,
        headerName: c.header,
        width: c.width,
        flex: c.flex,
        pinned: c.pinned,
        sortable: c.sortable ?? !!c.value,
        resizable: true,
        suppressMovable: true,
        cellClass: [c.numeric ? 'num-cell' : '', c.align === 'right' || c.numeric ? 'ag-right-aligned-cell' : ''].filter(Boolean),
        headerClass: c.align === 'right' || c.numeric ? 'ag-right-aligned-header' : undefined,
        valueGetter: c.value ? (p) => (p.data ? c.value!(p.data) : null) : undefined,
        cellRenderer: c.render ? (p: ICellRendererParams<T>) => (p.data ? c.render!(p.data) : null) : undefined,
        tooltipValueGetter: c.tooltip ? (p) => (p.data ? c.tooltip!(p.data) : undefined) : undefined,
      })),
    [columns],
  );
  const apiRef = useRef<GridApi<T> | null>(null);
  // 批量模式：rowData 只在创建时给一次，之后由事务驱动
  const [initialRows] = useState(rows);
  const shownRef = useRef<readonly T[]>(rows);
  const latestRef = useRef<readonly T[]>(rows);
  const idRef = useRef(getRowId);
  useEffect(() => {
    latestRef.current = rows;
    idRef.current = getRowId;
  });
  const sync = (api: GridApi<T>) => {
    const next = latestRef.current;
    const plan = planRowUpdate(shownRef.current, next, idRef.current);
    if (plan.kind === 'update') api.applyTransactionAsync({ update: plan.update });
    else if (plan.kind === 'reset') {
      api.flushAsyncTransactions();
      api.setGridOption('rowData', [...next]);
    }
    shownRef.current = next;
  };
  useEffect(() => {
    if (!batchUpdates || !apiRef.current) return;
    sync(apiRef.current);
    // sync 只读 ref
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, batchUpdates]);
  // 选中行样式依赖 selectedId：变化时重绘行
  useEffect(() => {
    apiRef.current?.redrawRows();
  }, [selectedId]);
  const lt = useMemo(() => ({ ...LOCALE_ZH, noRowsToShow: emptyText ?? LOCALE_ZH.noRowsToShow }), [emptyText]);
  return (
    <div className="grid-wrap" data-testid={testId}>
      <AgGridReact<T>
        theme={gridTheme}
        onGridReady={(e) => {
          apiRef.current = e.api;
          if (batchUpdates) sync(e.api);
        }}
        rowData={batchUpdates ? initialRows : rows}
        rowBuffer={ROW_BUFFER}
        asyncTransactionWaitMillis={ASYNC_TX_WAIT_MS}
        onAsyncTransactionsFlushed={({ api, results }) => {
          const columnIds = columns.filter((column) => column.refreshOnRowUpdate).map((column) => column.key);
          if (!columnIds.length) return;
          const rowNodes = [...new Set(results.flatMap((result) => result.update ?? []))]
            .filter((node) => node.id !== undefined && api.getRowNode(node.id) === node);
          if (rowNodes.length) api.refreshCells({ rowNodes, columns: columnIds, force: true });
        }}
        columnDefs={colDefs}
        getRowId={(p: GetRowIdParams<T>) => getRowId(p.data)}
        getRowClass={(p: RowClassParams<T>) => {
          if (!p.data) return undefined;
          const cls = [rowClass?.(p.data), selectedId && getRowId(p.data) === selectedId ? 'row-selected' : undefined].filter(Boolean);
          return cls.length ? cls.join(' ') : undefined;
        }}
        onRowClicked={(e) => e.data && onRowClick?.(e.data)}
        onRowDoubleClicked={(e) => e.data && onRowDoubleClick?.(e.data)}
        loading={loading}
        localeText={lt}
        suppressCellFocus
        animateRows={false}
        tooltipShowDelay={400}
        rowHeight={rowHeight}
      />
    </div>
  );
}
