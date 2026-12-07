import type { ReviewJudgement } from '../../api/types';

export const emptyJudgement: ReviewJudgement = { condition_text: '', fulfilled: null, note: null };

// The limits follow the backend Judgement and ReviewCreate request models.
export const maxJudgements = 100;
export const judgementCountHint = `判断最多 ${maxJudgements} 条。`;

const loneSurrogate = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;
const invalidUnicodeHint = '文本含无法发送的字符，请删除后重试。';

export function loneSurrogateError(value: string | null) {
  return value !== null && loneSurrogate.test(value) ? invalidUnicodeHint : null;
}

// UTF-16 uses at most two code units per code point. Count only near the limit.
function exceedsCharacterLimit(value: string, limit: number) {
  return value.length > limit && (value.length > limit * 2 || [...value].length > limit);
}

export function lessonsLimitError(lessons: string | null) {
  return loneSurrogateError(lessons)
    ?? (lessons !== null && exceedsCharacterLimit(lessons, 5000) ? '复盘笔记最多 5000 个字符。' : null);
}

export function judgementNoteLimitError(items: ReviewJudgement[], { checkLength = true } = {}) {
  if (items.some(({ note }) => loneSurrogateError(note))) return invalidUnicodeHint;
  return checkLength && items.some(({ note }) => note !== null && exceedsCharacterLimit(note, 1000))
    ? '备注最多 1000 个字符。' : null;
}

export function judgementLimitError(items: ReviewJudgement[], incomplete: ReviewJudgement[] = []) {
  if (items.some(({ condition_text }) => loneSurrogateError(condition_text))) return invalidUnicodeHint;
  const noteError = judgementNoteLimitError([...items, ...incomplete]);
  if (noteError === invalidUnicodeHint) return noteError;
  if (items.length > maxJudgements) return judgementCountHint;
  if (items.some(({ condition_text }) => exceedsCharacterLimit(condition_text, 500))) return '判断文字最多 500 个字符。';
  return noteError;
}

export function readJudgementRows(value: unknown) {
  if (!Array.isArray(value)) return null;
  return value.map((item: unknown) => {
    const row = item !== null && typeof item === 'object' ? item as Record<string, unknown> : {};
    const { condition_text, fulfilled, note } = row;
    return {
      condition_text: typeof condition_text === 'string' && condition_text !== '' ? condition_text : undefined,
      fulfilled: typeof fulfilled === 'boolean' || fulfilled === null ? fulfilled : undefined,
      note: typeof note === 'string' || note === null ? note : undefined,
    };
  });
}

export function judgementDraft(rows: ReturnType<typeof readJudgementRows>) {
  return {
    items: rows?.map(({ condition_text, fulfilled, note }): ReviewJudgement => ({
      condition_text: condition_text ?? '', fulfilled: fulfilled ?? null, note: note ?? null,
    })) ?? [],
    hasMalformed: rows === null || rows.some(({ condition_text, fulfilled, note }) =>
      condition_text === undefined || fulfilled === undefined || note === undefined),
  };
}

export function normalizeJudgements(items: ReviewJudgement[]) {
  return items.map(({ condition_text, fulfilled, note }) => ({
    condition_text: condition_text.trim(),
    fulfilled,
    note: note?.trim() || null,
  })).filter((item) => item.condition_text !== '');
}

export function judgementsForRevision(items: ReviewJudgement[]) {
  // The API accepts whitespace in a condition, but requires at least one character.
  return items.filter((item) => item.condition_text !== '');
}

export function incompleteJudgements(items: ReviewJudgement[]) {
  return items.filter(({ condition_text, note, fulfilled }) =>
    condition_text === '' && (Boolean(note) || fulfilled !== null));
}

export function sameJudgements(left: ReviewJudgement[], right: ReviewJudgement[]) {
  return left.length === right.length && left.every((item, i) => (
    item.condition_text === right[i].condition_text
    && item.fulfilled === right[i].fulfilled
    && item.note === right[i].note
  ));
}

export function judgementStatus(fulfilled: unknown) {
  if (fulfilled === true) return '已满足';
  if (fulfilled === false) return '未满足';
  return '未知';
}
