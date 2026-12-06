import type { DailyReport } from '../../api/types';
import { fmtTime } from '../../lib/format';

export function ArchivedValuation({ report }: { report: DailyReport }) {
  return (
    <span className="muted small">
      估值取自 {report.date} 日报{report.generated_at ? `（${fmtTime(report.generated_at)} 生成）` : ''}。终端估值随可用行情更新。
    </span>
  );
}
