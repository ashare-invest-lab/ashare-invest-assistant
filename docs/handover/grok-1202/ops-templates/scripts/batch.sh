#!/bin/bash
# 通用续批：bash batch.sh <TAG> <YYYY-MM-DD> <N≤500> <dry|apply>；新 tag、单日、显式清单、--max-calls=N
. /tmp/b1/common.sh
TAG=$1 D=$2 N=$3 MODE=${4:-dry}
log=$LOGD/batch-$TAG-$MODE-$(date +%H%M%S).log; exec > >(tee -a "$log") 2>&1
ts() { echo "[$(date '+%F %T')] $*"; }
[[ $TAG =~ ^[A-Z0-9][A-Z0-9_-]{0,31}$ ]] && [ "$N" -ge 1 ] && [ "$N" -le 500 ] || { ts "参数不符"; exit 1; }
[ -e $SYNC_LIVE/src/backend/probes/results/STOP ] && { ts "STOP 在，停"; exit 1; }
docker exec aia-local-ingest-1 ls /run/aia/state/halt/ | grep -qx 'mairui-daily-bars.HALTED' && { ts "文件闩被重挂，停"; exit 1; }
h=$(echo "select count(*) from app.daily_bars_outbox where status='halted';" | RO); [ "$h" = 0 ] || { ts "库闩 halted=$h，停"; exit 1; }
ts "t1138：取消日上限，不做日累计拦截"
dup=$(echo "select count(*) from app.pipeline_runs where stats->'call_cap'->>'tag'='$TAG';" | RO)
F=/run/aia/receipts/$(echo $TAG | tr 'A-Z' 'a-z').txt
if [ "$MODE" = dry ]; then
  [ "$dup" = 0 ] || { ts "tag 已用，停"; exit 1; }
  docker exec aia-local-ingest-1 test -e $F && { ts "清单已存在（沿用）"; } || {
    RO -v d=$D -v n=$N < /tmp/b1/batch-list.sql > /tmp/b1/list.txt || { ts "选池失败"; exit 1; }
    k=$(grep -c . /tmp/b1/list.txt); ksh=$(grep -c '\.SH$' /tmp/b1/list.txt); ksz=$(grep -c '\.SZ$' /tmp/b1/list.txt)
    ts "选出 $k 只（交错取样）SH=$ksh SZ=$ksz"; [ "$k" -ge 1 ] || exit 1
    echo "LIST $TAG $D n=$k SH=$ksh SZ=$ksz sha8=$(sha256sum /tmp/b1/list.txt | cut -c1-8)" >> $LOGD/list-info.txt
    docker run --rm -i --network none --user 0:0 -v aia-local_aia_receipts:/receipts --entrypoint sh aia-backend:aia-local \
      -c "set -C; cat > /receipts/${F##*/} && chown --reference=/receipts/mairui-daily-bars.json /receipts/${F##*/} && chmod 0444 /receipts/${F##*/}" < /tmp/b1/list.txt || { ts "写卷失败"; exit 1; }
    rm -f /tmp/b1/list.txt; }
fi
ts "清单 $F 非空行=$(docker exec aia-local-ingest-1 grep -c . $F) sha=$(docker exec aia-local-ingest-1 sha256sum $F | cut -c1-12)"
A=(--universe listed-sh-sz --start $D --end $D --codes-file $F --max-calls $N --tag $TAG)
docker exec aia-local-ingest-1 python -m app.cli daily-bars-backfill "${A[@]}"; rc=$?; ts "dry-run rc=$rc"; [ $rc = 0 ] || exit 2
[ "$MODE" = apply ] || exit 0
[ "$dup" = 0 ] || { ts "tag 已有运行行，不重复入队"; exit 1; }
date -u '+%F %T' > $LOGD/start-$TAG-utc.txt
docker exec aia-local-ingest-1 python -m app.cli daily-bars-backfill "${A[@]}" --apply; rc=$?; ts "apply rc=$rc"; exit $rc
