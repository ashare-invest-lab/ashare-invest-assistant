import type { ReviewJudgement } from '../../api/types';

export const emptyJudgement: ReviewJudgement = { condition_text: '', fulfilled: null, note: null };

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

export function sameJudgements(left: ReviewJudgement[], right: ReviewJudgement[]) {
  return left.length === right.length && left.every((item, i) => (
    item.condition_text === right[i].condition_text
    && item.fulfilled === right[i].fulfilled
    && item.note === right[i].note
  ));
}

export function judgementStatus(fulfilled: ReviewJudgement['fulfilled']) {
  if (fulfilled === null) return '未知';
  return fulfilled ? '已满足' : '未满足';
}
