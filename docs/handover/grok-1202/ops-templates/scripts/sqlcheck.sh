#!/bin/bash
# 只读：校验 mon.sh 中 3 条真实 SQL 能解析执行（不写库）
. /tmp/b1/common.sh
. /tmp/b1/mon.sh
echo "batch_dur=$(batch_dur)"; echo "running_n=$(running_n) reserved_now=$(reserved_now) alive_age=$(alive_age)"
echo "routine_count=$(echo "select count(*) from app.daily_bars_outbox where batch_kind='daily' and (created_at at time zone 'Asia/Shanghai')::date=(now() at time zone 'Asia/Shanghai')::date;" | RO)"
echo "batch_kind 取值: $(echo "select string_agg(distinct batch_kind::text, ',') from app.daily_bars_outbox;" | RO)"
latest_starts
