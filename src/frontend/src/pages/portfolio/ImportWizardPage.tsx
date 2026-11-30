import { useMemo, useState } from 'react';
import {
  Alert, Button, Checkbox, Collapse, DatePicker, Descriptions, Form, Popconfirm, Radio, Result, Select, Space, Steps, Table, Tag, Upload,
} from 'antd';
import type { TableColumnsType } from 'antd';
import dayjs from 'dayjs';
import type { Dayjs } from 'dayjs';
import { Link, Navigate, useNavigate, useParams, useSearchParams } from 'react-router';
import {
  downloadErrorsCsv, rowsAvailable, useAccounts, useConfirmImport, useDiscardImport, useImportBatch, useImportOptions, useImportRows, useResolveFinding, useRevertImport,
  useUploadImport, type RowFilter,
} from '../../api/accountQueries';
import type { ImportBatch, ImportConfirmResponse, ImportCoverageOptions, ImportFinding, ImportKind, ImportPreviewRow, ImportRow } from '../../api/accountTypes';
import { ApiError, newIdempotencyKey } from '../../api/client';
import { ENUMS } from '../../api/enums';
import { CASH_IMPORT_TEXT, IMPORT_422_TEXT, IMPORT_CODES, IMPORT_CODE_MAP, IMPORT_TONE, rowTone } from '../../api/importCodes';
import { EnumTag, ErrorBox, Loading } from '../../components/common';
import { CursorPager } from '../../components/CursorPager';
import { CASH_DEDUP_STATUS, CASH_MOVEMENT_KIND, DEDUP_STATUS, ENCODINGS, IMPORT_FIELDS, IMPORT_KIND, IMPORT_ROW_STATUS, IMPORT_STATUS, RECON_STATUS, TRADE_SIDE } from '../../i18n/importLabels';
import { ownValue } from '../../lib/enumValue';
import { applyFieldErrors } from '../../lib/formErrors';
import { fmtAmount, fmtNum, fmtTime } from '../../lib/format';
import { otherKindHint, parsersFor } from '../../lib/importKind';
import { FindingItem, FindingTag, ToneLegend } from './importParts';

const KIND_TEXT = { ...IMPORT_KIND, trades: '交割单 / 成交明细' };
const KIND_SHORT: Record<ImportKind, string> = { ...IMPORT_KIND, trades: '交割单', positions: '持仓' };
const BATCH_TITLE: Record<ImportKind, string> = { trades: '交割单导入', positions: '持仓快照导入', cash_movements: '资金流水' };
const IMPORT_KINDS = Object.keys(IMPORT_KIND) as ImportKind[];
const toIso = (d: Dayjs) => d.format('YYYY-MM-DDTHH:mm:ss+08:00');

/** 导入向导（T-F04）：上传 → 解析 → 预览与处理 → 确认写入 → 结果。 */
export function ImportWizardPage() {
  const { batchId } = useParams();
  const [sp] = useSearchParams();
  // 评审 P2：通知深链 /portfolio/import?batch=<id> 统一跳到批次页
  const legacy = sp.get('batch');
  if (!batchId && legacy) return <Navigate replace to={`/portfolio/import/${encodeURIComponent(legacy)}`} />;
  return batchId ? <BatchView key={batchId} id={batchId} /> : <UploadStep />;
}

/** 上传上限（契约 413 PAYLOAD_TOO_LARGE；评审 m7 先在前端拦截，服务端仍以 413 为准） */
const MAX_UPLOAD_BYTES = 5 * 1024 * 1024;

function StepsBar({ current, failed }: { current: number; failed?: boolean }) {
  return (
    <Steps size="small" current={current} status={failed ? 'error' : undefined} style={{ margin: '4px 0 16px' }}
      items={[{ title: '上传文件' }, { title: '解析' }, { title: '预览与处理' }, { title: '确认写入' }, { title: '完成' }]} />
  );
}

// ---------------- 1. 上传 ----------------
const COVERAGE_LABELS = { coverage_from: '覆盖起始日', coverage_to: '覆盖结束日' };
const COVERAGE_FIELDS = ['coverage_from', 'coverage_to'] as const;
type CoverageForm = Partial<Record<keyof ImportCoverageOptions, Dayjs | null>>;
interface UploadForm extends CoverageForm { account_id: string; kind: ImportKind; snapshot_as_of?: Dayjs | null }

const coverageDates = (v: CoverageForm): ImportCoverageOptions => ({
  coverage_from: v.coverage_from?.format('YYYY-MM-DD') ?? null,
  coverage_to: v.coverage_to?.format('YYYY-MM-DD') ?? null,
});

function coverageFields() {
  return COVERAGE_FIELDS.map((field) => (
    <Form.Item key={field} name={field} label={COVERAGE_LABELS[field]}
      dependencies={COVERAGE_FIELDS.filter((other) => other !== field)}
      rules={[({ getFieldValue }) => ({
        async validator(_rule, value: Dayjs | null | undefined) {
          const start = getFieldValue('coverage_from') as Dayjs | null | undefined;
          const end = getFieldValue('coverage_to') as Dayjs | null | undefined;
          if (!value && (start || end)) throw new Error('请同时填写覆盖起始日和结束日');
          if (field === 'coverage_to' && start && end?.isBefore(start, 'day')) throw new Error('覆盖结束日不能早于起始日');
        },
      })]}>
      <DatePicker format="YYYY-MM-DD" />
    </Form.Item>
  ));
}

function UploadStep() {
  const [sp] = useSearchParams();
  const navigate = useNavigate();
  const accounts = useAccounts();
  const upload = useUploadImport();
  const [file, setFile] = useState<File | null>(null);
  const [tooBig, setTooBig] = useState(false);
  const [form] = Form.useForm<UploadForm>();
  const kind = Form.useWatch('kind', form);
  const initialKind = IMPORT_KINDS.find((k) => k === sp.get('kind'));

  if (accounts.isPending) return <Loading />;
  if (accounts.isError) return <div className="page-scroll page"><ErrorBox error={accounts.error} /></div>;
  const list = accounts.data.items;
  const fileErrors = upload.error instanceof ApiError && upload.error.code === 'IMPORT_FILE_ERRORS'
    ? ((upload.error.details as { findings?: ImportFinding[] } | null)?.findings ?? []) : [];

  const submit = (v: UploadForm) => {
    if (!file) return;
    const common = { file, account_id: v.account_id };
    const body = v.kind === 'positions' ? { ...common, kind: v.kind, snapshot_as_of: v.snapshot_as_of ? toIso(v.snapshot_as_of) : null }
      : v.kind === 'cash_movements' ? { ...common, kind: v.kind, ...coverageDates(v) } : { ...common, kind: v.kind };
    upload.mutate(body, {
      onSuccess: (r) => navigate(`/portfolio/import/${r.batch_id}`, { replace: true }),
      onError: (e) => applyFieldErrors(form, e, COVERAGE_FIELDS),
    });
  };

  return (
    <div className="page-scroll page narrow" data-testid="import-upload">
      <h2 className="page-title">导入</h2>
      <StepsBar current={0} failed={fileErrors.length > 0} />
      {!list.length ? (
        <Alert type="warning" showIcon title={<span>还没有券商账户，请先到 <Link to="/portfolio">持仓与账户</Link> 新建。</span>} />
      ) : (
        <Form<UploadForm> form={form} name="upload" layout="vertical" requiredMark={false} onFinish={submit}
          initialValues={{ account_id: sp.get('account_id') ?? sp.get('account') ?? list[0].id, kind: initialKind }}>
          <Form.Item name="account_id" label="导入到账户" rules={[{ required: true }]}>
            <Select options={list.map((a) => ({ value: a.id, label: `${a.alias} · ${a.broker_name ?? '—'}` }))} style={{ maxWidth: 320 }} />
          </Form.Item>
          {/* T-F20（T-B66）：混合入口不再默认交割单，必须明确选择文件类型 */}
          <Form.Item name="kind" label="文件类型" rules={[{ required: true, message: '请选择文件类型' }]} data-testid="upload-kind">
            <Radio.Group optionType="button" options={IMPORT_KINDS.map((k) => ({ value: k, label: KIND_TEXT[k] }))} />
          </Form.Item>
          {kind === 'positions' ? (
            <Form.Item name="snapshot_as_of" label="持仓快照时间（可后补）" extra="不填时按文件推断，并给出“快照时间按推断处理”的提示">
              <DatePicker showTime={{ format: 'HH:mm' }} format="YYYY-MM-DD HH:mm" />
            </Form.Item>
          ) : null}
          {kind === 'cash_movements' ? <Space wrap>{coverageFields()}</Space> : null}
          <Form.Item label="文件" required>
            <Upload.Dragger
              accept=".txt,.csv"
              maxCount={1}
              beforeUpload={(f) => {
                upload.reset();
                if (f.size > MAX_UPLOAD_BYTES) { setFile(null); setTooBig(true); return Upload.LIST_IGNORE; }
                setTooBig(false);
                setFile(f);
                return false;
              }}
              onRemove={() => setFile(null)}
              fileList={file ? [{ uid: 'f', name: file.name, status: 'done' }] : []}
            >
              <p>把 .txt / .csv 文件拖到这里，或点击选择</p>
              <p className="muted">文件用于解析所选账户的数据，预览只显示掩码后的原始行。</p>
            </Upload.Dragger>
          </Form.Item>
          {tooBig ? <Alert type="error" showIcon title="文件超过 5 MB，请选择较小的文件" style={{ marginBottom: 8 }} data-testid="upload-too-big" /> : null}
          {fileErrors.length ? (
            <div className="imp-findings" data-testid="upload-file-errors">
              <Alert type="error" showIcon title={IMPORT_422_TEXT.IMPORT_FILE_ERRORS} style={{ marginBottom: 8 }} />
              {fileErrors.map((f) => <FindingItem key={f.id} f={f} readOnly />)}
            </div>
          ) : upload.isError ? <ErrorBox error={upload.error} prefix="上传失败" /> : null}
          <Space>
            <Button type="primary" htmlType="submit" disabled={!file || !kind} loading={upload.isPending} data-testid="upload-submit">上传并解析</Button>
            <Link to="/portfolio?tab=imports">查看导入记录</Link>
          </Space>
        </Form>
      )}
    </div>
  );
}

/** T-F20：候选解析器是另一种类型 → 提示按正确类型重新上传，并给一键入口（带 account_id 与 kind） */
function KindMismatch({ b }: { b: ImportBatch }) {
  const navigate = useNavigate();
  const other = otherKindHint(b);
  if (!other) return null;
  return (
    <Alert type="warning" showIcon style={{ marginBottom: 8 }} data-testid="kind-mismatch"
      title={`这是${ownValue(KIND_SHORT, other, '未知')}文件，请按${ownValue(KIND_SHORT, other, '未知')}重新上传`}
      description={`本批次按“${ownValue(KIND_TEXT, b.kind, '未知')}”上传，解析器只能在同类型内调整；编码仍会自动识别。`}
      action={<Button size="small" type="primary" data-testid="kind-reupload"
        onClick={() => navigate(`/portfolio/import?account_id=${encodeURIComponent(b.account_id)}&kind=${other}`)}>按{ownValue(KIND_SHORT, other, '未知')}重新上传</Button>} />
  );
}

// ---------------- 2+. 批次 ----------------
function BatchView({ id }: { id: string }) {
  const q = useImportBatch(id);
  const accounts = useAccounts(q.data?.kind === 'cash_movements');
  const [result, setResult] = useState<ImportConfirmResponse | null>(null);
  if (q.isPending) return <Loading />;
  if (q.isError) return <div className="page-scroll page"><ErrorBox error={q.error} /></div>;
  const b = q.data;
  const cash = b.kind === 'cash_movements';
  const account = accounts.data?.items.find((a) => a.id === b.account_id);
  const step = b.status === 'uploaded' || b.status === 'parsing' ? 1 : b.status === 'previewed' || b.status === 'failed' ? 2 : 4;
  return (
    <div className="page-scroll page" data-testid="import-batch">
      <div className="page-head">
        <Space><h2 className="page-title">{ownValue(BATCH_TITLE, b.kind, '导入')}</h2><EnumTag map={IMPORT_STATUS} value={b.status} data-testid="batch-status" /></Space>
        <Space>
          <span className="muted">{ownValue(KIND_TEXT, b.kind, '未知')} · 上传于 <span className="mono">{fmtTime(b.created_at)}</span></span>
          <Link to={`/portfolio?account_id=${b.account_id}&tab=imports`}>返回导入记录</Link>
        </Space>
      </div>
      <StepsBar current={step} failed={b.status === 'failed'} />
      {cash ? (
        <Descriptions size="small" column={4} bordered style={{ marginBottom: 8 }} data-testid="cash-batch-details"
          items={[
            { key: 'account', label: '导入到账户', children: account?.alias ?? (accounts.isPending ? '读取中…' : '—') },
            { key: 'from', label: COVERAGE_LABELS.coverage_from, children: <span id="coverage_from" tabIndex={-1}>{b.coverage?.from ?? '—'}</span> },
            { key: 'to', label: COVERAGE_LABELS.coverage_to, children: <span id="coverage_to" tabIndex={-1}>{b.coverage?.to ?? '—'}</span> },
            { key: 'source', label: '覆盖来源', children: b.coverage ? (b.coverage.source === 'declared' ? '声明' : '推断') : '—' },
          ]}
        />
      ) : null}
      {step === 1 ? <Loading text="正在解析文件…" /> : null}
      {b.status === 'previewed' || b.status === 'failed' ? <PreviewStep b={b} verifyingOptions={!!b.verifyingOptions} onCommitted={setResult} /> : null}
      {b.status === 'committed' || b.status === 'reverted' || b.status === 'discarded' ? <DoneStep b={b} result={result} /> : null}
    </div>
  );
}

function batchSnapshotTime(b: ImportBatch) {
  const assumed = b.file_findings.find(f => f.code === 'IMPORT_SNAPSHOT_AS_OF_ASSUMED');
  if (!assumed) return b.snapshot_as_of ? fmtTime(b.snapshot_as_of) : '未填';
  const time = b.snapshot_as_of ?? assumed.params.as_of;
  return typeof time === 'string' && time ? `${fmtTime(time)}（推定）` : '推定（时点未提供）';
}

function DetectPanel({ b, opts }: { b: ImportBatch; opts: ReturnType<typeof useImportOptions> }) {
  const [form] = Form.useForm<CoverageForm>();
  const [encoding, setEncoding] = useState<(typeof ENCODINGS)[number]['value'] | null>(
    () => ENCODINGS.find(({ value }) => value === b.encoding_override?.toLowerCase())?.value ?? null,
  );
  const [parser, setParser] = useState<string | null>(b.parser_id);
  const [mapping, setMapping] = useState<Record<string, string>>(b.mapping ?? {});
  const [asOf, setAsOf] = useState<string | null>(b.snapshot_as_of);
  const cash = b.kind === 'cash_movements';
  const declared = b.coverage?.source === 'declared' ? b.coverage : null;
  const conf = b.encoding_confidence;
  const fieldOptions = [{ value: '', label: '（忽略此列）' }, ...Object.entries(IMPORT_FIELDS).map(([v, l]) => ({ value: v, label: `${l}（${v}）` }))];
  const reparse = (values: CoverageForm) => {
    if (opts.isPending) return;
    const dates = coverageDates(values);
    const coverageChanged = cash && (dates.coverage_from !== (declared?.from ?? null) || dates.coverage_to !== (declared?.to ?? null));
    opts.mutate({
      encoding_override: encoding,
      parser_id: parser,
      mapping: cash ? b.mapping : Object.fromEntries(Object.entries(mapping).filter(([, v]) => v)),
      ...(b.kind === 'positions' ? { snapshot_as_of: asOf } : {}),
      ...(coverageChanged ? dates : {}),
    }, { onError: (e) => applyFieldErrors(form, e, COVERAGE_FIELDS) });
  };
  return (
    <div data-testid="detect-panel">
      <Descriptions size="small" column={4} bordered
        items={[
          { label: '解析器', children: <span className="mono">{b.parser_id ? `${b.parser_id} ${b.parser_version ?? ''}` : '未识别'}</span> },
          { label: '编码', children: <span className="mono">{b.encoding_override ? `${b.encoding_override}（手选）` : (b.detected_encoding ?? '未识别')}{conf != null && !b.encoding_override ? `，置信度 ${conf.toFixed(2)}` : ''}</span> },
          { label: '格式匹配度', children: <span className="mono">{b.format_score != null ? b.format_score.toFixed(2) : '—'}</span> },
          ...(!cash ? [{ label: '快照时间', children: <span className="mono">{b.kind === 'positions' ? batchSnapshotTime(b) : '—'}</span> }] : []),
        ]}
      />
      <Collapse size="small" style={{ marginTop: 8 }} defaultActiveKey={b.status === 'failed' ? ['opt'] : []}
        items={[{
          key: 'opt', label: cash ? '调整编码 / 解析器 / 覆盖区间后重新解析' : '调整编码 / 解析器 / 列映射后重新解析',
          children: (
            <Form<CoverageForm> form={form} name="reparse" layout="vertical" onFinish={reparse} data-testid="options-form"
              initialValues={declared ? { coverage_from: dayjs(declared.from), coverage_to: dayjs(declared.to) } : undefined}>
              <Space wrap style={{ marginBottom: 8 }}>
                <span>编码</span>
                <Select aria-label="编码" allowClear placeholder="自动识别" value={encoding ?? undefined}
                  onChange={(v) => setEncoding(v ?? null)} style={{ width: 140 }} options={[...ENCODINGS]} />
                <span>解析器</span>
                <Select allowClear placeholder="自动识别" value={parser ?? undefined} onChange={(v) => setParser(v ?? null)} style={{ width: 300 }} options={parsersFor(b.kind).map((p) => ({ value: p.id, label: p.text }))} data-testid="parser-select" />
                {b.kind === 'positions' ? (
                  <>
                    <span>快照时间</span>
                    {/* 受控值用字符串保存，避免 dayjs 时区换算 */}
                    <DatePicker showTime={{ format: 'HH:mm' }} format="YYYY-MM-DD HH:mm" onChange={(d) => setAsOf(d ? toIso(d) : null)} />
                  </>
                ) : null}
              </Space>
              {cash ? <Space wrap>{coverageFields()}</Space> : null}
              {b.detected_columns.length ? (
                <Table<{ col: string }>
                  size="small" pagination={false} rowKey="col" dataSource={b.detected_columns.map((col) => ({ col }))} style={{ maxWidth: 560 }}
                  columns={[
                    { title: '文件列', dataIndex: 'col', render: (v: string) => <span className="mono">{v}</span> },
                    {
                      title: '映射到字段', key: 'f',
                      render: (_v, r) => cash ? <span className="mono">{ownValue(mapping, r.col, '—')}</span> : (
                        <Select size="small" style={{ width: 240 }} value={ownValue(mapping, r.col, '') ?? ''} options={fieldOptions}
                          labelRender={({ value, label }) => value === '' || ownValue(IMPORT_FIELDS, String(value), undefined) !== undefined ? label : '未知'}
                          onChange={(v) => setMapping((m) => ({ ...m, [r.col]: v }))} data-testid={`map-${r.col}`} />
                      ),
                    },
                  ]}
                />
              ) : <div className="muted">未识别到表头。</div>}
              <Button type="primary" size="small" style={{ marginTop: 8 }} loading={opts.isPending} htmlType="submit" data-testid="reparse">重新解析</Button>
              {opts.isError ? <ErrorBox error={opts.error} prefix="重新解析失败" /> : null}
            </Form>
          ),
        }]}
      />
    </div>
  );
}

function PreviewStep({ b, verifyingOptions, onCommitted }: { b: ImportBatch; verifyingOptions: boolean; onCommitted: (r: ImportConfirmResponse) => void }) {
  const previewed = b.status === 'previewed';
  const cash = b.kind === 'cash_movements';
  const dedup = cash ? CASH_DEDUP_STATUS : DEDUP_STATUS;
  const coverageKey = JSON.stringify(b.coverage);
  // #35：failed（及 discarded）批次服务端已删预览行，不发 /rows；计数取批次头 stats
  const withRows = rowsAvailable(b.status);
  const [filter, setFilter] = useState<RowFilter>({});
  const rows = useImportRows(b.batch_id, withRows, filter);
  const allRows = useImportRows(b.batch_id, withRows, {});
  const opts = useImportOptions(b.batch_id);
  const resolve = useResolveFinding();
  const discard = useDiscardImport();
  const navigate = useNavigate();
  const [dlErr, setDlErr] = useState<unknown>(null);

  const actionable = useMemo(
    () => [...b.file_findings, ...allRows.items.flatMap((r) => r.findings)].filter((f) => f.needs_action),
    [b.file_findings, allRows.items],
  );
  const fileErrors = b.file_findings.filter((f) => f.severity === 'error');
  const s = b.stats;

  return (
    <>
      <KindMismatch b={b} />
      <DetectPanel key={`${b.parser_id}-${b.encoding_override}-${JSON.stringify(b.mapping)}-${coverageKey}`} b={b} opts={opts} />
      {b.file_findings.length ? (
        <section className="imp-section" data-testid="file-findings">
          <h3>文件级提示（{b.file_findings.length}）</h3>
          {fileErrors.length ? <Alert type="error" showIcon title={IMPORT_422_TEXT.IMPORT_FILE_ERRORS} style={{ marginBottom: 8 }} /> : null}
          {b.file_findings.map((f) => cash && f.code === 'IMPORT_NO_DATA_ROWS' ? (
            <Alert key={f.id} type="warning" showIcon title={CASH_IMPORT_TEXT.IMPORT_NO_DATA_ROWS} />
          ) : (
            <FindingItem key={`${f.id}-${f.resolution?.choice ?? ''}`} f={f} busy={resolve.isPending && resolve.variables?.v.finding_id === f.id}
              readOnly={!previewed}
              onResolve={(choice, reason) => resolve.mutate({ id: b.batch_id, v: { finding_id: f.id, choice, reason } })} />
          ))}
        </section>
      ) : null}
      {resolve.isError ? <ErrorBox error={resolve.error} prefix="处理失败" /> : null}

      {previewed ? (
        <>
          <section className="imp-section" data-testid="import-stats">
            <BatchStats s={s} cash={cash} />
            <ToneLegend />
          </section>

          <section className="imp-section">
            <Space wrap style={{ marginBottom: 8 }}>
              <Select allowClear placeholder="行状态" style={{ width: 120 }} value={filter.status} onChange={(v) => setFilter((f) => ({ ...f, status: v }))}
                options={ENUMS.import_row_status.map((x) => ({ value: x, label: ownValue(IMPORT_ROW_STATUS, x, { text: '未知' }).text }))} data-testid="filter-status" />
              <Select allowClear placeholder="去重结果" style={{ width: 160 }} value={filter.dedup_status} onChange={(v) => setFilter((f) => ({ ...f, dedup_status: v }))}
                options={ENUMS.dedup_status.map((x) => ({ value: x, label: ownValue(dedup, x, { text: '未知' }).text }))} />
              <Select allowClear showSearch placeholder="提示码" style={{ width: 260 }} value={filter.code} onChange={(v) => setFilter((f) => ({ ...f, code: v }))}
                optionFilterProp="label" options={IMPORT_CODES.filter((c) => c.scope === 'row' || (cash && c.scope === 'field')).map((c) => ({ value: c.code, label: `${cash && c.code === 'IMPORT_DUPLICATE_IN_DB' ? '跨批重复' : c.title} ${c.code}` }))} />
            </Space>
            {rows.isError && !rows.isFetchNextPageError ? <ErrorBox error={rows.error} /> : null}
            <RowsTable rows={rows.items} loading={rows.isPending} kind={b.kind} />
            <CursorPager query={rows} loaded={rows.items.length} testId="import-rows-pager" unit="行" />
          </section>

          {actionable.length || allRows.hasNextPage || allRows.isError ? (
            <section className="imp-section" data-testid="needs-action">
              <h3>需处理的警告（已加载提示中 {actionable.filter((f) => !f.resolution).length} 项未处理 / {actionable.length} 项）</h3>
              <p className="muted">可以逐项选择处理方式；也可以在确认时勾选“接受默认处理”。选择“仍然导入”等覆盖默认处理的选项时必须填写理由。</p>
              {allRows.hasNextPage ? <p className="muted">还有预览行未加载，后续行可能含需处理的警告。可继续加载全部预览行后检查。</p> : null}
              {allRows.isError && !allRows.isFetchNextPageError ? <ErrorBox error={allRows.error} prefix="警告行读取失败" /> : null}
              {actionable.filter((f) => f.row_no != null).map((f) => (
                <FindingItem key={`${f.id}-${f.resolution?.choice ?? ''}`} f={f} busy={resolve.isPending && resolve.variables?.v.finding_id === f.id}
                  onResolve={(choice, reason) => resolve.mutate({ id: b.batch_id, v: { finding_id: f.id, choice, reason } }, { onSuccess: () => void allRows.refetch() })} />
              ))}
              <CursorPager query={allRows} loaded={allRows.items.length} testId="import-action-rows-pager" unit="行" />
            </section>
          ) : null}

          <ConfirmPanel key={coverageKey} b={b} reparsePending={opts.isPending || verifyingOptions} reparseSubmittedAt={opts.submittedAt} onCommitted={onCommitted} />
        </>
      ) : (
        <>
          <Alert type="error" showIcon style={{ marginTop: 12 }} title="解析失败"
            description={cash ? '请根据提示调整编码、解析器或覆盖区间后重新解析。' : '请根据上面的提示调整编码、解析器或列映射后重新解析；也可以放弃本批次重新上传。'} />
          <section className="imp-section" data-testid="import-stats">
            <BatchStats s={s} cash={cash} />
            <div className="muted small">计数取自批次记录；解析失败的批次没有逐行预览。</div>
          </section>
        </>
      )}
      <Space style={{ marginTop: 12 }}>
        <Popconfirm title="放弃这个批次？" description="不会写入任何数据。" okText="放弃" okButtonProps={{ danger: true }}
          onConfirm={() => discard.mutate({ id: b.batch_id, v: null }, { onSuccess: () => navigate(`/portfolio?account_id=${b.account_id}&tab=imports`) })}>
          <Button danger loading={discard.isPending}>放弃本批次</Button>
        </Popconfirm>
        {/* #35：failed 批次的 errors.csv 只有表头，不提供下载 */}
        {withRows && s.error + s.warning > 0 ? <Button onClick={() => { setDlErr(null); downloadErrorsCsv(b.batch_id).catch(setDlErr); }}>下载问题清单 CSV</Button> : null}
      </Space>
      {discard.isError ? <ErrorBox error={discard.error} prefix="放弃失败" /> : null}
      {dlErr ? <ErrorBox error={dlErr} prefix="下载失败" /> : null}
    </>
  );
}

const isTradeRow = (r: ImportPreviewRow): r is ImportRow => r.kind !== 'cash_movement' && r.kind !== 'snapshot_position';
const securityColumn: TableColumnsType<ImportPreviewRow>[number] = {
  title: '证券', key: 's', width: 160,
  render: (_v, r) => r.kind !== 'cash_movement' && r.normalized
    ? <span><span className="mono">{r.normalized.security_code}</span> {r.normalized.name}</span> : '—',
};
const tradeColumns: TableColumnsType<ImportPreviewRow> = [
  { title: '日期', key: 'd', width: 150, render: (_v, r) => <span className="mono">{isTradeRow(r) && r.normalized ? `${r.normalized.trade_date} ${r.normalized.trade_time ?? ''}` : '—'}</span> },
  securityColumn,
  { title: '业务', key: 'b', width: 110, render: (_v, r) => isTradeRow(r) && r.normalized ? (r.normalized.side ? <EnumTag map={TRADE_SIDE} value={r.normalized.side} /> : r.normalized.biz_type_raw) : '—' },
  { title: '数量', key: 'q', width: 80, align: 'right', render: (_v, r) => <span className="mono">{isTradeRow(r) && r.normalized ? fmtNum(r.normalized.qty, 0) : '—'}</span> },
  { title: '价格', key: 'p', width: 80, align: 'right', render: (_v, r) => <span className="mono">{isTradeRow(r) && r.normalized ? fmtNum(r.normalized.price, 3) : '—'}</span> },
  { title: '金额', key: 'a', width: 110, align: 'right', render: (_v, r) => <span className="mono">{isTradeRow(r) && r.normalized ? fmtAmount(r.normalized.amount) : '—'}</span> },
];

const previewValue = (v: string | null) => <span className="mono">{v || '—'}</span>;
const cashColumns: TableColumnsType<ImportPreviewRow> = [
  { title: '发生日期', dataIndex: ['normalized', 'occurred_on'], width: 120, render: previewValue },
  { title: '发生时间', dataIndex: ['normalized', 'occurred_time'], width: 110, render: previewValue },
  { title: '方向', dataIndex: ['normalized', 'kind'], width: 100, render: (v: string | null) => v ? ownValue(CASH_MOVEMENT_KIND, v, '未知') : '—' },
  { title: '金额', dataIndex: ['normalized', 'amount'], width: 130, align: 'right', render: previewValue },
  { title: '资金余额', dataIndex: ['normalized', 'balance_after'], width: 130, align: 'right', render: previewValue },
  { title: '业务名称', dataIndex: ['normalized', 'biz_type_raw'], width: 130, render: previewValue },
];

const positionColumns: TableColumnsType<ImportPreviewRow> = [
  securityColumn,
  { title: '持仓数量', dataIndex: ['normalized', 'qty'], width: 100, align: 'right', render: previewValue },
  { title: '成本价', dataIndex: ['normalized', 'cost_price'], width: 100, align: 'right', render: previewValue },
  { title: '现价', dataIndex: ['normalized', 'last_price'], width: 100, align: 'right', render: previewValue },
  { title: '市值', dataIndex: ['normalized', 'market_value'], width: 130, align: 'right', render: previewValue },
];

export function RowsTable({ rows, loading, kind = 'trades' }: { rows: ImportPreviewRow[]; loading?: boolean; kind?: ImportKind }) {
  const cash = kind === 'cash_movements';
  return (
    <Table<ImportPreviewRow>
      size="small" rowKey="row_no" loading={loading} dataSource={rows} pagination={{ pageSize: 50, hideOnSinglePage: true }}
      scroll={{ x: 1200 }}
      rowClassName={(r) => { const t = rowTone(r); return t ? ownValue(IMPORT_TONE, t, { rowClass: '' }).rowClass : ''; }}
      locale={{ emptyText: '没有符合条件的行' }}
      data-testid="rows-table"
      columns={[
        { title: '行', dataIndex: 'row_no', width: 56, render: (v: number) => <span className="mono">{v}</span> },
        { title: '状态', dataIndex: 'status', width: 70, render: (v: ImportPreviewRow['status']) => <EnumTag map={IMPORT_ROW_STATUS} value={v} /> },
        { title: '去重', dataIndex: 'dedup_status', width: 130, render: (v: ImportPreviewRow['dedup_status']) => (v ? <EnumTag map={cash ? CASH_DEDUP_STATUS : DEDUP_STATUS} value={v} /> : <span className="muted">—</span>) },
        ...(cash ? cashColumns : kind === 'positions' ? positionColumns : tradeColumns),
        { title: '提示', key: 'f', render: (_v, r) => <Space size={2} wrap>{r.findings.map((f) => (
          cash && f.code === 'IMPORT_DUPLICATE_IN_DB'
            ? <Tag key={f.id} color="gold" data-code={f.code}>{CASH_IMPORT_TEXT.IMPORT_DUPLICATE_IN_DB}</Tag>
            : <FindingTag key={f.id} f={f} />
        ))}</Space> },
        { title: '原始行（掩码）', dataIndex: 'raw_masked', width: 260, ellipsis: true, render: (v: string | null) => <span className="mono muted">{v || '—'}</span> },
      ]}
    />
  );
}

function ConfirmPanel({ b, reparsePending, reparseSubmittedAt, onCommitted }: {
  b: ImportBatch; reparsePending: boolean; reparseSubmittedAt: number; onCommitted: (r: ImportConfirmResponse) => void;
}) {
  const confirm = useConfirmImport();
  const cash = b.kind === 'cash_movements';
  const inferred = cash && b.coverage?.source === 'inferred' ? b.coverage : null;
  const [mode, setMode] = useState<'all' | 'valid_rows_only'>(b.stats.error ? 'valid_rows_only' : 'all');
  const [ack, setAck] = useState(false);
  // 即使重解析后的区间相同，也必须重新勾选。
  const [acknowledgedReparse, setAcknowledgedReparse] = useState<number | null>(null);
  const ackCoverage = acknowledgedReparse === reparseSubmittedAt;
  // 同一次确认（同一请求体）的重试复用同一个 Idempotency-Key；改动请求体后换新 key
  const [key, setKey] = useState(newIdempotencyKey);
  const change = (fn: () => void) => { fn(); setKey(newIdempotencyKey()); confirm.reset(); };
  const e = confirm.error instanceof ApiError ? confirm.error : null;
  const details = e?.details as {
    codes?: string[]; field?: string; fields?: { field: string }[]; findings?: ImportFinding[]; error_rows?: number[] | number;
  } | null | undefined;
  const errorTitle = e ? (cash ? ownValue(CASH_IMPORT_TEXT, e.code, undefined) : undefined)
    ?? ownValue(IMPORT_422_TEXT, e.code, e.status === 422 ? '未知' : undefined) : undefined;
  const findings = details?.findings ?? [];
  const fields = new Set([
    details?.field, ...(details?.fields ?? []).map((f) => f.field),
    ...findings.filter((f) => f.row_no == null).map((f) => f.field),
    ...(e?.code === 'IMPORT_WARNINGS_UNACKNOWLEDGED' ? ['acknowledge_warnings'] : []),
  ].filter(Boolean));
  const rowNumbers = Array.isArray(details?.error_rows) ? details.error_rows.filter((n) => !findings.some((f) => f.row_no === n)) : [];
  const targets = { ...(cash ? COVERAGE_LABELS : {}), ...(inferred ? { acknowledge_coverage: '确认推断覆盖区间' } : {}), acknowledge_warnings: '接受默认处理' };
  return (
    <section className="imp-section imp-confirm" data-testid="confirm-panel">
      <h3>确认写入</h3>
      <Space orientation="vertical">
        <Radio.Group value={mode} disabled={confirm.isPending} onChange={(ev) => change(() => setMode(ev.target.value as typeof mode))}>
          <Radio value="all">全部写入（有错误行时会被拒绝）</Radio>
          <Radio value="valid_rows_only">{cash ? '只写入有效行' : '只写入有效行（正常 / 警告且为新成交）'}</Radio>
        </Radio.Group>
        <Checkbox id="acknowledge_warnings" checked={ack} disabled={confirm.isPending} onChange={(ev) => change(() => setAck(ev.target.checked))}
          aria-invalid={fields.has('acknowledge_warnings') || undefined} data-testid="ack-warnings">
          {cash ? '已查看警告，接受默认处理' : `对未逐项处理的警告，接受默认处理（${b.stats.needs_action_open} 项）`}
        </Checkbox>
        {inferred ? (
          <Checkbox id="acknowledge_coverage" checked={ackCoverage} disabled={confirm.isPending || reparsePending}
            onChange={(ev) => change(() => setAcknowledgedReparse(ev.target.checked ? reparseSubmittedAt : null))}
            aria-invalid={fields.has('acknowledge_coverage') || undefined} data-testid="ack-coverage">
            确认推断覆盖区间（{inferred.from} 至 {inferred.to}）
          </Checkbox>
        ) : null}
        <Button type="primary" loading={confirm.isPending} disabled={reparsePending || (!!inferred && !ackCoverage)} data-testid="confirm-import"
          onClick={() => confirm.mutate({
            id: b.batch_id, key,
            body: { mode, acknowledge_warnings: ack, ...(inferred && ackCoverage ? { acknowledge_coverage: true } : {}) },
          }, { onSuccess: (r) => { if (r.status === 'committed') onCommitted(r); } })}>
          确认写入
        </Button>
      </Space>
      {e && (errorTitle !== undefined || fields.size > 0 || findings.length > 0 || rowNumbers.length > 0) ? (
        <Alert type="error" showIcon style={{ marginTop: 8 }} data-testid="confirm-error" data-code={e.code} title={errorTitle ?? '写入失败'}
          description={<Space orientation="vertical">
            {e.message ? <span>{e.message}</span> : null}
            {Object.entries(targets).filter(([f]) => fields.has(f)).map(([f, label]) => <a key={f} href={`#${f}`}>{label}</a>)}
            {details?.codes?.length ? <Space size={2} wrap>{details.codes.map((c) => {
              const spec = IMPORT_CODE_MAP.get(c);
              const title = cash ? ownValue(CASH_IMPORT_TEXT, c, spec?.title ?? '未知') : spec?.title ?? '未知';
              return <Tag key={c} color={spec ? 'orange' : undefined}>{title}</Tag>;
            })}</Space> : null}
            {rowNumbers.length ? <span>问题行：{rowNumbers.join('、')}</span> : null}
            {findings.map((f) => cash && f.code === 'IMPORT_DUPLICATE_IN_DB'
              ? <div key={f.id}>第 {f.row_no} 行 · {CASH_IMPORT_TEXT.IMPORT_DUPLICATE_IN_DB}</div>
              : <FindingItem key={f.id} f={f} readOnly />)}
          </Space>} />
      ) : confirm.isError ? <ErrorBox error={confirm.error} prefix="写入失败" /> : null}
    </section>
  );
}

/** 批次头 stats 计数（previewed / failed / discarded 共用；#35 后者只能看这里的计数） */
function BatchStats({ s, cash = false }: { s: ImportBatch['stats']; cash?: boolean }) {
  return (
    <Space wrap size={6}>
      <span>共 <b className="mono">{s.rows}</b> 行</span>
      <Tag color="green">正常 {s.ok}</Tag><Tag color="gold">警告 {s.warning}</Tag><Tag color="red">错误 {s.error}</Tag><Tag>跳过 {s.skipped}</Tag>
      <span className="muted">｜</span>
      <Tag color="green">{cash ? '新行' : '新成交'} {s.new}</Tag><Tag>{cash ? '跨批重复' : '库内已有'} {s.duplicate_in_db}</Tag><Tag>文件内重复 {s.duplicate_in_file}</Tag>
      {!cash ? <Tag color="orange">疑似手动录入重复 {s.possible_duplicate_of_manual}</Tag> : null}
      {s.needs_action_open ? <Tag color="orange">待处理 {s.needs_action_open}</Tag> : <Tag color="green">无待处理项</Tag>}
    </Space>
  );
}

function DoneStep({ b, result }: { b: ImportBatch; result: ImportConfirmResponse | null }) {
  const revert = useRevertImport();
  const [dlErr, setDlErr] = useState<unknown>(null);
  const cash = b.kind === 'cash_movements';
  const toRecon = `/portfolio?account_id=${b.account_id}&tab=reconciliation`;
  if (b.status === 'discarded') {
    // #35：放弃后预览行已删除，只显示批次头 stats 的计数，不请求 /rows、不提供只有表头的 errors.csv
    return (
      <Result status="info" title="本批次已放弃" subTitle="没有写入任何数据。" extra={<Link to="/portfolio/import">重新上传</Link>} data-testid="import-discarded">
        <div data-testid="import-stats"><BatchStats s={b.stats} cash={cash} /><div className="muted small">计数取自批次记录；已放弃的批次不再提供逐行预览。</div></div>
      </Result>
    );
  }
  if (b.status === 'reverted') {
    const description = cash ? '本批资金流水与覆盖区间已撤销。' : '写入的成交已标记为作废，持仓与对账已重算。';
    return <Result status="info" title="本批次已撤销" subTitle={`撤销于 ${b.reverted_at ? fmtTime(b.reverted_at) : '—'}。${description}`} extra={cash ? null : <Link to={toRecon}>查看对账</Link>} data-testid="import-reverted" />;
  }
  const rec = result?.reconciliation;
  return (
    <Result
      status="success"
      title="已写入"
      data-testid="import-done"
      subTitle={
        <div>
          {result ? (
            cash ? <div>写入资金流水 {result.written.cash_movements} 条</div>
              : <div>写入成交 {result.written.trades} 条、事件 {result.written.events} 条、快照持仓 {result.written.snapshot_positions} 条。</div>
          ) : <div>写入于 {b.committed_at ? fmtTime(b.committed_at) : '—'}。</div>}
          {rec ? <div>对账：<EnumTag map={RECON_STATUS} value={rec.status} />{rec.diff_count ? `${rec.diff_count} 项差异` : ''}</div> : null}
        </div>
      }
      extra={[
        (rec || (!result && !cash)) ? <Link key="r" to={toRecon}><Button type="primary">查看对账</Button></Link> : null,
        <Popconfirm key="v" title="撤销这批导入？" description={cash ? '将撤销本批资金流水与覆盖区间。' : '写入的成交记录会标记为作废（不物理删除）。'} okText="撤销" okButtonProps={{ danger: true }} onConfirm={() => revert.mutate(b.batch_id)}>
          <Button danger loading={revert.isPending} data-testid="revert-batch">撤销本批次</Button>
        </Popconfirm>,
        <Button key="c" onClick={() => { setDlErr(null); downloadErrorsCsv(b.batch_id).catch(setDlErr); }}>下载问题清单 CSV</Button>,
      ]}
    >
      {revert.isError ? <ErrorBox error={revert.error} prefix="撤销失败" /> : null}
      {dlErr ? <ErrorBox error={dlErr} prefix="下载失败" /> : null}
    </Result>
  );
}
