#!/bin/bash
# 把 /tmp/b1 拷到独立目录 /tmp/roll（避免 load.sh 清 /tmp/b1 影响在跑脚本），后台跑 roll.sh
# 警告：本脚本会覆盖 roll-prev.txt。接手续跑请用 bgrollq.sh（不覆盖 prev）。
rm -rf /tmp/roll; mkdir -p /tmp/roll; cp /tmp/b1/* /tmp/roll/ 2>/dev/null
sed -i 's#/tmp/b1#/tmp/roll#g' /tmp/roll/roll.sh /tmp/roll/batch.sh
echo "FM1127-B1:2026-11-27" > ${SYNC_RUNTIME}/sync-G-OPS-MAIRUI-FULLMKT-1201/roll-prev.txt
nohup setsid bash /tmp/roll/roll.sh "$@" > ${OBS}/out-roll.txt 2>&1 < /dev/null &
echo "roll started pid $!"
