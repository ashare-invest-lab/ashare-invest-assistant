/** 补齐聚合 HTTP 夹具顶层截至，保留最早返回行的时间原串。 */
export function aggregateFixtureAsOf(rows: readonly { data_as_of: string | null }[]) {
  const times = rows.flatMap(row => row.data_as_of === null ? [] : [row.data_as_of]);
  const micros = (time: string) => (time.match(/\.(\d+)/)?.[1] ?? '').padEnd(6, '0').slice(3);
  times.sort((a, b) => Date.parse(a) - Date.parse(b) || Number(micros(a)) - Number(micros(b)));
  return { data_as_of: times[0] ?? null };
}
