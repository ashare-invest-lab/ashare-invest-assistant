#!/bin/bash
# mon.sh 自测：全部用伪造输入；只在独立临时目录写；不碰真实批/服务/DB（RO、docker 均被桩替换）
T=$(mktemp -d /tmp/montest.XXXX); LOGD=$T; export LOGD
. "${MON:-$(dirname "$0")/../mon.sh}"
# 桩（覆盖 mon.sh 里的真实函数）
RO() { cat >/dev/null; echo "${FAKE_RO:-0}"; }
FAKE_NOW=0; FAKE_EPOCH=1000; FAKE_DOW=3
epoch() { echo $FAKE_EPOCH; }
pause() { FAKE_EPOCH=$((FAKE_EPOCH+$1)); STEPS=$((STEPS+1)); [ -n "$ON_PAUSE" ] && $ON_PAUSE; }
nowmin() { echo $FAKE_NOW; }
dow() { echo $FAKE_DOW; }
pass=0; fail=0
chk() { # 名称 期望rc 实际rc
  if [ "$2" = "$3" ]; then echo "PASS $1（rc=$3）"; pass=$((pass+1)); else echo "FAIL $1（期望 $2 实得 $3）"; fail=$((fail+1)); fi; }
alerts() { grep -c ALERT $T/ALERT.txt 2>/dev/null || echo 0; }
reset() { rm -f $T/ALERT.txt $T/roll-state.txt; STEPS=0; ON_PAUSE=; FAKE_EPOCH=1000; }

echo "== 对照（不应告警）=="
# C1 有进展长批：reserved 在涨，批在 10 个轮询后结束 → rc0，无告警
reset; FAKE_NOW=300; echo 0 > $T/n; echo 0 > $T/r; running_n() { local n=$(<$T/n); echo $((n+1)) > $T/n; [ $n -lt 10 ] && echo 1 || echo 0; }; reserved_now() { local r=$(<$T/r); echo $((r+13)) > $T/r; echo $((r+13)); }; proc_running() { true; }
wait_idle; chk "对照 有进展长批不告警" 0 $?; chk "  且无 ALERT 行" 0 $(alerts)
# C2 心跳正常
reset; alive_age() { echo 4; }; hb_after_batch >/dev/null; chk "对照 批末心跳正常" 0 $?
reset; FAKE_NOW=300; pre_idle_checks; chk "对照 空档心跳正常（凌晨）" 0 $?
reset; FAKE_NOW=1100; FAKE_RO=1; pre_idle_checks; chk "对照 17:50 后已有例行批" 0 $?
reset; FAKE_NOW=1100; FAKE_RO=0; FAKE_DOW=6; pre_idle_checks; chk "对照 周六不要求例行批" 0 $?
reset; running_n() { echo 1; }; wait_visible X >/dev/null; chk "对照 入队后在途批可见" 0 $?

echo "== 逐项触发 =="
# 11 进程退出
reset; FAKE_NOW=300; running_n() { echo 1; }; reserved_now() { echo 5; }; proc_running() { false; }
wait_idle >/dev/null; chk "告警11 ingest 进程退出" 11 $?; grep -q '进程已退出' $T/ALERT.txt && echo "  ALERT 文本命中"
# 12 reserved 超 3 分钟不涨（伪造恒定 reserved=326，时间每轮询 +20s，第 10 轮 >180s）
reset; FAKE_NOW=300; running_n() { echo 1; }; reserved_now() { echo 326; }; proc_running() { true; }
wait_idle >/dev/null; rc=$?; chk "告警12 reserved 不涨" 12 $rc; echo "  触发于第 $STEPS 次轮询（约 $((STEPS*20))s 后，>180s）"
# 12b 边界：涨过一次再停
reset; FAKE_NOW=300; echo 0 > $T/k; reserved_now() { local k=$(<$T/k); echo $((k+1)) > $T/k; [ $k -lt 3 ] && echo $(((k+1)*10)) || echo 30; }
wait_idle >/dev/null; chk "告警12b 先涨后停同样触发" 12 $?
# 13 批在途时伪造时间进入禁区 09:25
reset; FAKE_NOW=566; running_n() { echo 1; }; reserved_now() { echo $RANDOM; }; proc_running() { true; }
wait_idle >/dev/null; chk "告警13 批在途进入禁区(09:26)" 13 $?
reset; FAKE_NOW=1030; wait_idle >/dev/null; chk "告警13b 17:10 例行窗口" 13 $?
# 14 批末 2 分钟仍无心跳
reset; alive_age() { echo 9999; }; hb_after_batch >/dev/null; rc=$?; chk "告警14 批末无心跳" 14 $rc; echo "  轮询 $STEPS 次×10s=$((STEPS*10))s（2 分钟内）"
# 15 空档无心跳
reset; FAKE_NOW=300; alive_age() { echo 9999; }; pre_idle_checks >/dev/null; chk "告警15 空档无心跳" 15 $?
reset; FAKE_NOW=300; alive_age() { echo ""; }; pre_idle_checks >/dev/null; chk "告警15b 存活文件不存在" 15 $?
# 16 17:50 后工作日无例行日线批
reset; FAKE_NOW=1100; FAKE_RO=0; FAKE_DOW=3; alive_age() { echo 5; }; pre_idle_checks >/dev/null; chk "告警16 17:50 后无例行日线批" 16 $?
# 17 入队后 150s 无在途批
reset; running_n() { echo 0; }; wait_visible FMTEST >/dev/null; rc=$?; chk "告警17 入队后无在途批" 17 $rc; echo "  轮询 $STEPS 次×5s=$((STEPS*5))s"

echo "== 守卫（伪造时间；batch_dur 桩=32 → 窗口 42 分）=="
batch_dur() { echo 32; }
g() { FAKE_NOW=$1; guard_start; echo $?; }
chk "守卫 08:43 可启" 0 $(g 523); chk "守卫 08:44 不可启(禁区)" 1 $(g 524); chk "守卫 09:30 在禁区" 1 $(g 570)
chk "守卫 11:35 可启" 0 $(g 695); chk "守卫 12:13 可启" 0 $(g 733); chk "守卫 12:14 不可启" 1 $(g 734)
chk "守卫 16:18 可启" 0 $(g 978); chk "守卫 16:19 不可启" 1 $(g 979); chk "守卫 17:50 可启" 0 $(g 1070)
chk "守卫 22:45 不启(太晚)" 2 $(g 1365); chk "守卫 22:44 可启" 0 $(g 1364)
chk "禁区等待 08:44 → 到 09:25 的禁区止点 11:35 还需 171 分（z-now）" 171 $(FAKE_NOW=524; next_slot_wait_min)
chk "禁区等待 在空档为 0" 0 $(FAKE_NOW=600; FAKE_NOW=300; next_slot_wait_min)
echo "== 今天各空档最晚启动 =="; latest_starts
echo "SUMMARY pass=$pass fail=$fail tmpdir=$T"
[ $fail = 0 ]
