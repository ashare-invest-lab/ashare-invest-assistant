#!/bin/bash
# 一次性同步脚本模板（SYNC-615 已完成）。不要在有在途批时执行；BASE/TARGET 用环境变量，见 MANIFEST。
# SYNC-615：等指定批结算+复核 → 整体同步（sync-guard S1）→ 五服务重启（S2）→ 核对 → se1 抽核。BASE/TARGET 见 MANIFEST。
. /tmp/b1/common.sh; setup_sg
export SYNC_BASE=${SYNC_BASE:?请设置 SYNC_BASE} SYNC_TARGET=${SYNC_TARGET:?请设置 SYNC_TARGET}
log=$LOGD/s615-$(date +%H%M%S).log; exec > >(tee -a "$log") 2>&1
ts() { echo "[$(date '+%F %T')] $*"; }
STEP=${1:-all}
if [ "$STEP" = all ]; then
  ts "等在跑批结束（FM1127-B1）"
  . /tmp/b1/mon.sh; wait_idle || exit 11
  bash /tmp/b1/roll.sh >/tmp/b1/s615-review.out 2>&1; rc=$?; grep REVIEW /tmp/b1/s615-review.out | tail -1; [ $rc = 0 ] || { ts "STOP FM1127-B1 复核未过 rc=$rc"; exit 3; }
  . /tmp/b1/mon.sh; hb_after_batch || exit 14
  [ "$2" = waitonly ] && { ts "wait+review 完成"; exit 0; }
  hm=$(date +%H%M); [[ $hm > 1659 && $hm < 1746 ]] && { ts "锁窗，停"; exit 4; }
  [ "$(git -C $SYNC_LIVE rev-parse HEAD)" = "$SYNC_BASE" ] || { ts "HEAD 非 $SYNC_BASE，停"; exit 1; }
  ts "S1 同步 → f26db718"
  bash /tmp/sg/sync-s1.sh; rc=$?; ts "s1 rc=$rc"; [ $rc = 0 ] || exit 5
fi
if [ "$STEP" = restart ] || [ "$STEP" = all ]; then
  export SYNC_MERGED_SHA=$(cat $LOGD/merged_sha.txt)
  export SYNC_APPROVED="ingest worker beat signal-rt api" SYNC_PLAN="api worker beat signal-rt ingest"
  . /tmp/b1/mon.sh; [ "$(running_n)" = 0 ] || { ts "STOP 重启前在途批≠0"; exit 7; }
  ts "S2 重启 五服务（在途批=0 已核）"
  bash /tmp/sg/sync-s2-restart.sh; rc=$?; ts "s2 rc=$rc"; [ $rc = 0 ] || exit 6
fi
ts "核对"
cd $SYNC_LIVE; ts "HEAD=$(git rev-parse HEAD) status=[$(git status --porcelain --untracked-files=all)]"
ts "ingest.py sha8=$(sha256sum $SYNC_DIRTY | cut -c1-8)"
for f in cli/__main__.py cli/daily_bars_gaps.py cli/daily_bars_se1.py marketdata/daily_bars_gaps.py marketdata/daily_bars_recovery.py; do
  a=$(git rev-parse HEAD:src/backend/app/$f); b=$(git hash-object src/backend/app/$f); c=$(docker exec aia-local-ingest-1 git hash-object /app/src/backend/app/$f 2>/dev/null || docker exec aia-local-ingest-1 sh -c "sha1sum < /app/src/backend/app/$f" | cut -c1-8)
  echo "  $f git=${a:0:8} file=${b:0:8}"
done
ts "se1 文件 sha8=$(sha256sum src/backend/app/cli/daily_bars_se1.py | cut -c1-8) 容器内=$(docker exec aia-local-ingest-1 sha256sum /app/src/backend/app/cli/daily_bars_se1.py | cut -c1-8)"
for c in api worker beat signal-rt ingest; do echo "$c $(docker inspect -f '{{.State.Status}}/{{.State.Health.Status}} {{.State.StartedAt}}' aia-local-$c-1)"; done
ts "se1 抽核（dry-run，sent=0，不外呼）"
code=$(docker exec aia-local-ingest-1 sh -c 'head -1 /run/aia/receipts/fm1127-b1.txt')
docker exec aia-local-ingest-1 python -m app.cli daily-bars-se1 --code "$code" --trade-date 2026-11-27 --receipt-dir /tmp/se1-sample > /tmp/b1/se1.out 2>&1; echo "se1 rc=$?"
ts "se1 输出行数=$(wc -l < /tmp/b1/se1.out)"
echo "  uuid形态=$(grep -Eoc '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}' /tmp/b1/se1.out)  长hex(>=32)=$(grep -Eoc '[0-9a-fA-F]{32,}' /tmp/b1/se1.out)  licen=$(grep -ic 'licen' /tmp/b1/se1.out)  token/secret/key/password=$(grep -Eic 'token|secret|api[_-]?key|password' /tmp/b1/se1.out)  user_id=$(grep -Eic 'user[_-]?id' /tmp/b1/se1.out)  代码形态(6位.SH/SZ，含用户自带的 --code 回显)=$(grep -Eoc '[0-9]{6}\.(SH|SZ)' /tmp/b1/se1.out)"
sed -E 's/[0-9]{6}\.(SH|SZ)/CODE/g; s/[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}/UUID/g' /tmp/b1/se1.out | cut -c1-140 | head -8
rm -f /tmp/b1/se1.out
