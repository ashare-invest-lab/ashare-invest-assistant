#!/bin/bash
# 把 /tmp/b1 拷到独立目录 /tmp/roll，后台跑 rollq.sh（持 flock；已有进程则退出）。不覆盖 roll-prev。
rm -rf /tmp/roll.new; mkdir -p /tmp/roll.new; cp /tmp/b1/* /tmp/roll.new/ 2>/dev/null
sed -i 's#/tmp/b1#/tmp/roll#g' /tmp/roll.new/rollq.sh /tmp/roll.new/batch.sh /tmp/roll.new/mon.sh
rm -rf /tmp/roll; mv /tmp/roll.new /tmp/roll
nohup setsid bash /tmp/roll/rollq.sh "$@" > ${OBS}/out-rollq.txt 2>&1 < /dev/null &
echo "rollq started pid $!"
