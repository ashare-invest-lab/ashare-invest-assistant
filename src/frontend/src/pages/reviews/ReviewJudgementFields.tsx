import { Input } from 'antd';
import type { ReviewJudgement } from '../../api/types';
import { judgementStatus } from './reviewJudgement';

type Props = {
  value: ReviewJudgement;
  onChange: (value: ReviewJudgement) => void;
  disabled: boolean;
  testIdPrefix: string;
  testIdSuffix?: string;
};

export function ReviewJudgementFields({ value, onChange, disabled, testIdPrefix, testIdSuffix = '' }: Props) {
  return (
    <div style={{ display: 'grid', gap: 6 }}>
      <label>
        判断文字
        <Input value={value.condition_text} maxLength={500} disabled={disabled}
          data-testid={`${testIdPrefix}-condition${testIdSuffix}`}
          onChange={(event) => onChange({ ...value, condition_text: event.target.value })} />
      </label>
      <label>
        判断状态{' '}
        <select value={value.fulfilled === null ? '' : String(value.fulfilled)} disabled={disabled}
          data-testid={`${testIdPrefix}-fulfilled${testIdSuffix}`} style={{ colorScheme: 'dark' }}
          onChange={(event) => {
            const selected = event.target.value;
            onChange({ ...value, fulfilled: selected === '' ? null : selected === 'true' });
          }}>
          <option value="">{judgementStatus(null)}</option>
          <option value="true">{judgementStatus(true)}</option>
          <option value="false">{judgementStatus(false)}</option>
        </select>
      </label>
      <label>
        备注
        <Input.TextArea value={value.note ?? ''} rows={2} maxLength={1000} disabled={disabled}
          data-testid={`${testIdPrefix}-note${testIdSuffix}`}
          onChange={(event) => onChange({ ...value, note: event.target.value || null })} />
      </label>
    </div>
  );
}
