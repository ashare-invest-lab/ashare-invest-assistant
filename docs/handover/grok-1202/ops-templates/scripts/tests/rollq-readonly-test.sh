#!/bin/bash
# 只读测试（PC 侧）：加载 rollq.sh 函数；psql 只读；ledger 写到临时文件；不入队、不发批
. /tmp/b1/common.sh
export ROLLQ_LIB=1; . /tmp/b1/rollq.sh
T=$(mktemp -d /tmp/rqtest.XXXX); LEDGER=$T/ledger.md; LEDGER_MIRROR=$T/mirror.md
echo "== days_desc =="; days_desc | paste -sd' ' -
echo "== all_gaps（MMDD|沪缺|深缺）=="; all_gaps
for p in FM1126-B1:2026-11-26 FM1125-B1:2026-11-25 FM1113-B1:2026-11-13; do prev=$p; pick_next && echo "prev=$p → 下一批 TAG=$TAG DAY=$DAY N=$N" || echo "prev=$p → 无缺口"; done
echo "== review/ledger_done 对已完成批 FM1127-B1（写临时文件）=="
review FM1127-B1 2026-11-27 500 && ledger_done FM1127-B1 2026-11-27; echo "--- 临时 ledger ---"; cat $T/ledger.md
echo "敏感检查: $(grep -Eic 'licen|token|secret|[0-9]{6}\.(SH|SZ)|[0-9a-f]{8}-[0-9a-f]{4}-' $T/ledger.md)"
