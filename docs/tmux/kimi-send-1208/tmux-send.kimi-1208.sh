#!/bin/bash
# tmux-send.sh -- TB-01-TMUX-SEND-1207 修补版
# 位置: cli-queue/tmp-tb01/tmux-send.kimi-1208.sh（kimi 补全修复隔离副本；现役 cli-queue/tmux-send.sh 未替换）
#
# kimi 补全修复（PW-TMUX-SEND-KIMI-COMPLETION-1208，2026-12-08）:
#   kimi 家族打字后可能弹出补全候选（输入框下方「→ 候选」+「(n/m)」计数）或把候选
#   直接插入输入框尾部（13:30/13:41 实测为 .agents/ 8 字符）。Enter 前新增两路处理:
#     a) 弹窗可见（tb32，正文干净）: Escape 关弹窗，capture 复核弹窗消失且正文仍是原文
#        （或原文可见后缀），才允许 Enter；复核不过 -> PENDING，不再发键。
#     b) 正文被插入污染（tb28/tb31）: 输入框正文 = 原文 + 可确认后缀（后缀字符集合受限、
#        与原文末行同排紧邻、长度从 capture 计算）时才 Escape + BSpace×后缀字符数；
#        复核正文=原文后才允许 Enter。后缀不可确认 -> PENDING 且不发任何清理键。
#   污染/弹窗判定不了时一律零 Enter、零清理键（fail-closed）。
#   kimi 补全路径的送达判据只看历史区出现已提交正文（A_KEYHIST 且计数比发送前多），
#   输入框回显与忙碌态都不算送达；无弹窗无污染时行为与 r-next2 完全一致。
#
# 用法: tmux-send.sh <窗格> <消息文件>
# 退出码: 0=DELIVERED  2=PENDING  1=NOT-DELIVERED（轮询超时）或参数错
#
# 现役判据（保留供对照）:
#   窗格任意位置出现消息前 8 字，或整屏匹配
#   escinterrupt|Running|Working|Thinking|Esc(stop|tointerrupt) 即报 DELIVERED。
#   已知两类假阳性:
#     a) 文字停在输入框（未提交）时，前 8 字同样出现在窗格里；
#     b) 忙碌字样在 300 行历史里也会命中（例如 claude 历史里的
#        "Running in the background"、kimi 页脚的 "thinking: high"）。
#
# 本版判据（按顺序，先命中先返回）:
#   0) 发送前底部已存在确认弹框 -> PENDING(dialog-open-before-send)，一个键都不发
#      （避免随后那一次 Enter 选中弹框默认项）。
#   0a) r2 新增：识别不出输入框 -> PENDING(composer-not-identified-before-send)，一个键都不发；
#      发送后同样 fail-closed（composer-not-identified-after-literal / composer-not-identified）。
#      理由：认不出输入框就无法区分「停在输入框」与「已提交」，此时报 DELIVERED 就是假送达。
#   0b) r2 新增：发送前输入框里已有他人草稿 -> PENDING(input-box-not-empty-before-send)，
#      一个键都不发（fail-closed）。理由：2026-12-07 17:49/18:10/18:14 三次实测，%35 输入框
#      压着 ai.3 草稿时插入会把两条粘成一条并替他人提交；18:5x 复核时 %35 与 %2 输入框
#      仍各压着一条未提交草稿。TMUX_SEND_ALLOW_DIRTY=1 可显式放行（须由人判断）。
#   1) 确认弹框 -> PENDING(dialog)，不自动选任何选项。
#   2) 收下但未提交 -> PENDING：kimi 压缩队列 queued-after-compaction（will send after compaction）、
#      kimi 排在当前轮 queued-behind-current-turn（ctrl-s to steer / ↑ to edit）、
#      opencode 排在当前轮 queued-opencode（本消息所在 ┃ 块内带 QUEUED 标记）。
#   3) 消息仍在输入框 -> PENDING(input-echo / input-echo-with-prior-text)。
#   3a) r-next 新增：opencode 输入框右侧面板文字（LSP / LSPs are disabled / tmux-bridge 等）会与
#       折行后的本消息同排，旧实现把它当成「输入框里压着别人正文」而零 Enter
#       （2026-12-08 01:09 与 01:41 MST 两次实测，长派单被卡在输入框）。
#       r-next 只在 opencode-box 家族里剔除这类面板文字：文字起始列远在内容起始列之外、
#       或行内长间隔（>=20 空格）之后且落在右侧面板区的文字。
#       判据本身不变：真实草稿从内容起始列开始，仍会命中 3) 的 prior-text 判据（fail-closed 不变）。
#   4) 历史区出现消息且比发送前多一次 -> DELIVERED。
#   5) 消息出现在既非输入框也非历史区的位置 -> PENDING(key-present-composer-unknown)。
#   6) 底部 LIVE 区出现忙碌态，且发送前并不忙（即窗格「进入」忙碌态）-> DELIVERED。
#      发送前就在忙、发送后仍忙且全程找不到本消息 -> 不能归因于本消息，轮询用尽时报
#      PENDING(busy-preexisting-no-trace)，不报 DELIVERED。
#   7) mcode 空输入框又给出下一条建议 -> PENDING(mcode-suggestion-composer-empty)。
#   8) 轮询用尽 -> NOT-DELIVERED。
# 发送动作（r2 改为两段式）:
#   第一段  tmux send-keys -l <原文>            （只打字，不带 Enter）
#   核对    随后最多 3 次 capture+analyze（每次间隔 TMUX_SEND_KEYGAP）:
#             命中弹框   -> PENDING(dialog-after-literal-no-enter)，零 Enter
#             输入框里已看到本消息 -> 允许发 Enter（即使窗格里还留着更早一条排队消息的标记）
#             本消息不在输入框却命中队列 -> PENDING(queued-after-literal-no-enter)，零 Enter
#             输入框里本消息前面还压着别的正文 -> PENDING(input-echo-with-prior-text-no-enter)，零 Enter
#             输入框里看到本消息，或全屏本消息计数比发送前多 -> 允许发 Enter
#             3 次都看不到本消息 -> PENDING(literal-not-echoed-no-enter)，零 Enter
#   第二段  tmux send-keys Enter                （仅在核对通过后发，且只发一次）
# 也就是「有弹框时零 Enter」：Enter 之前必有一次落在弹框判据之后的复核。
# 全脚本最多发一次原文 + 一次 Enter：不补发、不选弹框选项、不发 Esc/Tab。
#
# 可调环境变量（缺省值与现役一致，便于自测）:
#   TMUX_SEND_LOG        发送日志路径，缺省 /mnt/f/workspace/team/cli-queue/send.log
#   TMUX_SEND_TRIES      轮询次数，缺省 12
#   TMUX_SEND_INTERVAL   轮询间隔秒，缺省 5
#   TMUX_SEND_KEYGAP     打字与 Enter 之间的间隔秒，缺省 1
#   TMUX_SEND_HISTORY    capture-pane 回看行数，缺省 300
#   TMUX_SEND_LIVE_BUSY  忙碌态只看底部多少行，缺省 15
#   TMUX_SEND_LIVE_DIALOG 弹框只看底部多少行，缺省 40
#   TMUX_SEND_ALLOW_DIRTY=1  发送前输入框未通过洁净核对（已有草稿，或识别不出输入框）时仍继续
#                          （默认 0 = 拒绝发送；放行须由人判断）
#   TMUX_SEND_DRYRUN=1   只做发送前分析，不发任何键
#   TMUX_SEND_DEBUG=1    往 stderr 打诊断行
set -u

P="${1:-}"; F="${2:-}"
if [ -z "$P" ] || [ -z "$F" ]; then
  echo "用法: tmux-send.sh <窗格> <消息文件>" >&2; exit 1
fi
if [ ! -r "$F" ]; then
  echo "读不到消息文件: $F" >&2; exit 1
fi

L="${TMUX_SEND_LOG:-/mnt/f/workspace/team/cli-queue/send.log}"
TRIES="${TMUX_SEND_TRIES:-12}"
INTERVAL="${TMUX_SEND_INTERVAL:-5}"
KEYGAP="${TMUX_SEND_KEYGAP:-1}"
HIST="${TMUX_SEND_HISTORY:-300}"
LIVE_BUSY="${TMUX_SEND_LIVE_BUSY:-15}"
LIVE_DIALOG="${TMUX_SEND_LIVE_DIALOG:-40}"
DRY="${TMUX_SEND_DRYRUN:-0}"
DBG="${TMUX_SEND_DEBUG:-0}"
ALLOW_DIRTY="${TMUX_SEND_ALLOW_DIRTY:-0}"
MID_TRIES="${TMUX_SEND_MIDTRIES:-3}"

M="$(cat "$F")"
RAWKEY="${M:0:8}"

# ---- 归一化：去掉空白与制表符边框，让跨行折行的消息连成一段 ----
# LC_ALL=C 下 sed 按字节序列精确匹配，不会误删其它多字节字符的字节。
norm() {
  LC_ALL=C sed -e 's/│//g' -e 's/┃//g' -e 's/╭//g' -e 's/╮//g' \
                -e 's/╰//g' -e 's/╯//g' -e 's/╹//g' -e 's/▀//g' \
                -e 's/─//g' -e 's/▏//g' -e 's/▕//g' -e 's/╎//g' \
  | LC_ALL=C tr -d '[:space:]'
}

# 短键：取归一化后前 24 字节，若截在多字节字符中间则退到合法边界。
keyshort() {
  local LC_ALL=C
  local k i
  k="$(printf '%s' "$1" | cut -c1-24)"
  if command -v iconv >/dev/null 2>&1; then
    for i in 1 2 3; do
      printf '%s' "$k" | iconv -f UTF-8 -t UTF-8 >/dev/null 2>&1 && break
      k="${k%?}"
    done
  fi
  printf '%s' "$k"
}

# ---- kimi 补全处理用的字符串助手（全按字节，LC_ALL=C；不做任何猜测性扩展）----
# suffix_of <hay> <suf>：hay 以 suf 结尾且两者不相等
suffix_of() {
  case "$1" in
    *"$2") [ "$1" != "$2" ] && return 0 ;;
  esac
  return 1
}
# prefix_rest <hay> <pfx>：hay 以 pfx 开头时输出剩余部分
prefix_rest() {
  case "$1" in
    "$2"*) printf '%s' "${1#"$2"}"; return 0 ;;
  esac
  return 1
}
# 输入框最后一条非空行（保留原始字符与内部空白）
last_comp_line() {
  LC_ALL=C awk '{ if($0 ~ /[^ \t]/) last=$0 } END{ print last }' "$1"
}
# 去掉输入框行两侧的框线与提示符、行首行尾空白；内部空白与正文原样保留
strip_comp_line() {
  LC_ALL=C sed -e 's/^[[:space:]]*//' \
      -e 's/^│[[:space:]]*//' -e 's/^┃[[:space:]]*//' \
      -e 's/^│[[:space:]]*//' -e 's/^┃[[:space:]]*//' \
      -e 's/^>//' -e 's/^❯//' -e 's/^›//' \
      -e 's/^[[:space:]]*//' \
      -e 's/[[:space:]]*│[[:space:]]*$//' -e 's/[[:space:]]*┃[[:space:]]*$//' \
      -e 's/[[:space:]]*$//'
}

NM="$(printf '%s' "$M" | norm)"
if [ -z "$NM" ]; then
  echo "消息文件为空: $F" >&2; exit 1
fi
KEYFULL="$NM"
KEYSHORT="$(keyshort "$NM")"

has_key() {
  printf '%s' "$1" | LC_ALL=C grep -qF -e "$KEYFULL" && return 0
  printf '%s' "$1" | LC_ALL=C grep -qF -e "$KEYSHORT" && return 0
  return 1
}
count_key() {
  printf '%s' "$1" | LC_ALL=C grep -oF -e "$KEYSHORT" 2>/dev/null | wc -l | LC_ALL=C tr -d ' '
}

# ---- 分区：历史区 / 输入框 / 底部 LIVE 区 / 底部弹框区 ----
# 识别顺序（先命中先定）：kimi 方框 -> opencode 方框 -> 上下两条横线（claude/mcode）
# -> codex 的 › 提示行 + 尾部页脚。
split_regions() {
  LC_ALL=C awk -v out="$2" -v lb="$LIVE_BUSY" -v ld="$LIVE_DIALOG" '
  function trim(s){ sub(/^[ \t]+/,"",s); sub(/[ \t]+$/,"",s); return s }
  # C locale 下 awk 正则按字节解析，"─+" 只会重复末字节；改用整串剔除后判空。
  function isrule(s,  t){ t=s; gsub(/[ \t]/,"",t); if(length(t)<30) return 0; gsub(/─/,"",t); return (t=="") }
  function isfooter(s,  t){ t=trim(s)
    if(t=="") return 1
    if(index(s,"⚠")>0) return 1
    if(index(s,"←")>0) return 1
    if(index(s,"·")>0 && index(s,"/")>0) return 1
    if(index(s,"bypass permissions")>0) return 1
    if(index(s,"Never Ask")>0) return 1
    if(index(s,"context:")>0) return 1
    return 0 }
  function isstatus(s,  t){ t=trim(s)
    if(substr(t,1,3)=="•") return 1
    if(substr(t,1,3)=="▸") return 1
    if(index(s,"esc to interrupt")>0) return 1
    if(index(s,"esc interrupt")>0) return 1
    if(index(s,"Worked for")>0) return 1
    if(index(s,"Working (")>0) return 1
    return 0 }
  function isprompt(s,  t){ t=trim(s)
    return (substr(t,1,3)=="›" || substr(t,1,3)=="❯") }
  # opencode 输入框最后一行是状态行（含 · 与 max 或路径），不是草稿；
  # 真实样本里 transcript 也有 ┃ 块，靠这一条把两者分开。
  function isstatusrow(s,  t){ t=trim(s)
    if(index(t,"·")>0 && (index(t,"max")>0 || index(t,"/")>0)) return 1
    return 0 }
  # r-next2：只剔除可判定的 opencode 右侧面板 token，不按任意缩进/空白列丢正文。
  # 未命中已知面板 token 的行/后缀一律保留；无法区分时让 prior 保持 1，fail-closed。
  function ispaneltoken(s,  t){
    t=trim(s)
    if(t=="") return 0
    if(t=="LSP" || t=="LSPs are disabled" || t=="MCP" || t=="Context" ||
       t=="Click to expand" || t=="• tmux-bridge Connected" ||
       t=="tmux-bridge Connected") return 1
    if(t ~ /^[0-9][0-9,]* tokens?$/) return 1
    if(t ~ /^[0-9]+% used$/) return 1
    if(t ~ /^\$[0-9.]+ spent$/) return 1
    if(t ~ /^\/mnt\/f\/ashare-invest-assistant/) return 1
    if(t ~ /^Build .*/) return 1
    return 0
  }
  function panelcut(s,  p, rest, m, n2, j, run, gapstart, c, suffix){
    p=index(s,"┃"); if(p==0) return s
    # LC_ALL=C 下 index 返回字节位置，┃ 占 3 字节，必须按针的长度跳过，否则会把边框后半截留在正文里。
    rest=substr(s,p+length("┃")); n2=length(rest)
    m=match(rest,/[^ \t]/)
    if(m==0) return ""
    # 整行靠右：只有已知面板 token 才能丢弃；否则可能是 60 列缩进的真实草稿。
    if(m>12 && (p+m)>=60){
      suffix=substr(rest,m)
      if(ispaneltoken(suffix)) return ""
      return rest
    }
    run=0; gapstart=0
    for(j=1;j<=n2;j++){
      c=substr(rest,j,1)
      if(c==" "||c=="\t"){ if(run==0) gapstart=j; run++ }
      else {
        if(run>=20 && (p+j)>=60){
          suffix=substr(rest,j)
          if(ispaneltoken(suffix)) return substr(rest,1,gapstart-1)
        }
        run=0
      }
    }
    return rest
  }
  { L[NR]=$0 }
  END{
    n=NR; cs=0; ce=0; fam="none"
    b=0; for(i=n;i>=1;i--) if(index(L[i],"╰")>0){b=i;break}
    if(b>0){ a=0; for(i=b-1;i>=1;i--) if(index(L[i],"╭")>0){a=i;break}
             if(a>0){cs=a+1;ce=b-1;fam="kimi-box"} }
    if(fam=="none"){
      b=0; for(i=n;i>=1;i--) if(index(L[i],"╹")>0){b=i;break}
      if(b>0){ i=b-1; while(i>=1 && index(L[i],"┃")>0) i--;
               if(i<b-1 && isstatusrow(L[b-1])){cs=i+1;ce=b-1;fam="opencode-box"} }
    }
    if(fam=="none"){
      r2=0; for(i=n;i>=1;i--) if(isrule(L[i])){r2=i;break}
      if(r2>0){ r1=0; for(i=r2-1;i>=1;i--) if(isrule(L[i])){r1=i;break}
                if(r1>0){cs=r1+1;ce=r2-1;fam="rule-box"} }
    }
    if(fam=="none"){
      fstart=n+1; i=n
      while(i>=1 && isfooter(L[i])){ fstart=i; i-- }
      if(fstart<=n && isstatus(L[fstart])){ fam="codex-status" }
      else {
        p=0; for(j=fstart;j>=1;j--) if(isprompt(L[j])){p=j;break}
        if(p>0){ cs=p; ce=(fstart-1>p)?fstart-1:p; fam="codex-prompt" }
      }
    }
    H=""; C=""; V=""; D=""; CC=""
    for(i=1;i<=n;i++){
      if(cs>0 && i>=cs && i<=ce){ C=C L[i] "\n"
             if(fam=="opencode-box") CC=CC panelcut(L[i]) "\n"; else CC=CC L[i] "\n" }
      else H=H L[i] "\n"
    }
    s=(n-lb+1>1)?n-lb+1:1; for(i=s;i<=n;i++) V=V L[i] "\n"
    s=(n-ld+1>1)?n-ld+1:1; for(i=s;i<=n;i++) D=D L[i] "\n"
    # kimi 补全弹窗区：输入框底边（╰ 行）之后的候选列表（只在 kimi-box 且能定位输入框时给出）。
    PP=""
    if(fam=="kimi-box" && cs>0 && b>0 && b<n){
      e2=b+20; if(e2>n) e2=n
      for(i=b+1;i<=e2;i++) PP=PP L[i] "\n"
    }
    printf "%s", H > (out "/hist.raw")
    printf "%s", C > (out "/comp.raw")
    printf "%s", CC > (out "/comp.content.raw")
    printf "%s", V > (out "/live.raw")
    printf "%s", D > (out "/dlg.raw")
    printf "%s", PP > (out "/pop.raw")
    printf "%s %d %d %d\n", fam, cs, ce, n > (out "/meta.txt")
  }' "$1"
}

# ---- 分析一帧 ----
analyze() {
  local raw="$1" out="$2"
  mkdir -p "$out"
  split_regions "$raw" "$out"
  A_FAM="$(cut -d' ' -f1 "$out/meta.txt")"
  A_CS="$(cut -d' ' -f2 "$out/meta.txt")"
  A_CE="$(cut -d' ' -f3 "$out/meta.txt")"
  A_N="$(cut -d' ' -f4 "$out/meta.txt")"
  # 识别不出输入框（cs=0）时，无法区分「停在输入框」与「已提交」，一律 fail-closed。
  A_NOCOMP=0
  [ "$A_CS" = "0" ] && A_NOCOMP=1
  A_COMP="$(norm < "$out/comp.raw")"
  A_COMPCONTENT="$(norm < "$out/comp.content.raw")"
  A_HIST="$(norm < "$out/hist.raw")"
  A_ALL="$(norm < "$raw")"
  A_LIVE="$(LC_ALL=C tr -d '[:space:]' < "$out/live.raw")"

  # 弹框：要求同一帧里至少两个特征串，且所在行不含本消息（消息原文里可能提到这些词）
  local hits
  hits="$(LC_ALL=C grep -E -e 'Compact and continue' -e 'Start a new session' \
        -e 'Continue as-is' -e "Don't ask me again" -e 'Cache expired' \
        "$out/dlg.raw" 2>/dev/null | LC_ALL=C grep -v -F -e "$KEYSHORT" || true)"
  A_DIALOG=0
  if [ -n "$hits" ]; then
    local c=0
    printf '%s' "$hits" | LC_ALL=C grep -qF -e 'Compact and continue' && c=$((c+1))
    printf '%s' "$hits" | LC_ALL=C grep -qF -e 'Start a new session' && c=$((c+1))
    printf '%s' "$hits" | LC_ALL=C grep -qF -e 'Continue as-is' && c=$((c+1))
    printf '%s' "$hits" | LC_ALL=C grep -qF -e "Don't ask me again" && c=$((c+1))
    printf '%s' "$hits" | LC_ALL=C grep -qF -e 'Cache expired' && c=$((c+1))
    [ "$c" -ge 2 ] && A_DIALOG=1
  fi

  # kimi 有两种「已收下但尚未提交」样式：
  #   a) 压缩队列   「↑ to edit · will send after compaction」
  #   b) 排在当前轮 「↑ to edit · ctrl-s to steer immediately」（2026-12-07 19:10 MST 实取）
  # 两者都不是已提交，必须报 PENDING，否则会把排队误判成 DELIVERED。
  A_QUEUED=0; A_QUEUED_WHY=""
  if LC_ALL=C grep -q -e 'will send after compaction' "$out/dlg.raw" 2>/dev/null; then
    A_QUEUED=1; A_QUEUED_WHY="queued-after-compaction"
  elif LC_ALL=C grep -qF -e 'ctrl-s to steer' -e '↑ to edit' "$out/dlg.raw" 2>/dev/null; then
    A_QUEUED=1; A_QUEUED_WHY="queued-behind-current-turn"
  fi

  # opencode 排队态：消息被收下但排在当前轮之后，渲染成输入框上方一个 ┃ 块，块内带 QUEUED 标记。
  # 2026-12-07 19:34 MST 受控真发送实取（%4 忙碌时发消息即如此），修补版当时因 keyhist 增多误报 DELIVERED。
  # 只有当本消息就在带 QUEUED 的那个 ┃ 块里才算「本次消息被排队」，避免被更早的排队消息误拦。
  A_QUEUED_OC=0
  if LC_ALL=C grep -q -e 'QUEUED' "$out/dlg.raw" 2>/dev/null; then
    local qblock qn
    qblock="$(LC_ALL=C awk '
      { L[NR]=$0 }
      END{
        for(i=1;i<=NR;i++){
          if(index(L[i],"QUEUED")>0){
            a=i; while(a>1 && index(L[a-1],"┃")>0) a--;
            b=i; while(b<NR && index(L[b+1],"┃")>0) b++;
            for(j=a;j<=b;j++) print L[j];
            exit
          }
        }
      }' "$out/dlg.raw")"
    qn="$(printf '%s' "$qblock" | norm)"
    if [ -n "$qn" ] && has_key "$qn"; then A_QUEUED_OC=1; fi
  fi

  A_SUGGEST=0
  if LC_ALL=C grep -q -e 'Suggested next message' "$out/dlg.raw" 2>/dev/null; then
    A_SUGGEST=1
  fi

  A_BUSY=0
  # kimi 真实忙碌样式（2026-12-07 18:13 实取）：「⠹ Working for 17s · Tip: ...」与「🌑 Working… · Press Ctrl+B ...」；
  # kimi 页脚的「[1 task running]」是后台任务、忙碌结束后仍在（18:42-18:44 实取），不算忙碌。
  if printf '%s' "$A_LIVE" | LC_ALL=C grep -qE \
      -e 'escinterrupt' -e 'esctointerrupt' -e 'escstop' -e 'Escstop' \
      -e 'Working\(' -e 'Thinking\(' -e 'Workingfor' -e 'Working…' \
      -e 'tok/s' -e '▣'; then
    A_BUSY=1
  fi

  # 发送前脏草稿：输入框里除提示符、placeholder、建议占位、opencode 状态行以外还有正文。
  A_COMPDRAFT=0; A_DRAFTTEXT=""
  if [ "$A_SUGGEST" != 1 ]; then
    local nlines idx=0 t
    # 发送前脏草稿判据保持保守：读未过滤的 comp.raw（面板/转录文字若落进输入框块，一律按有草稿处理）。
    nlines="$(wc -l < "$out/comp.raw" | LC_ALL=C tr -d ' ')"
    while IFS= read -r line; do
      idx=$((idx+1))
      t="$(printf '%s' "$line" | LC_ALL=C sed -e 's/│//g' -e 's/┃//g' -e 's/›//g' \
            -e 's/❯//g' -e 's/>//g' -e 's/❮//g' | LC_ALL=C tr -d '[:space:]')"
      [ -z "$t" ] && continue
      case "$t" in
        AskCodextodoanything|AskMcodetodoanything) continue ;;
        Suggestednextmessage*|Tabaccept) continue ;;
      esac
      if [ "$A_FAM" = "opencode-box" ] && [ "$idx" = "$nlines" ]; then
        case "$t" in *·*max*|*·*/*) continue ;; esac
      fi
      A_COMPDRAFT=1; A_DRAFTTEXT="$t"; break
    done < "$out/comp.raw"
  fi

  A_KEYCOMP=0; has_key "$A_COMP" && A_KEYCOMP=1
  A_KEYHIST=0; has_key "$A_HIST" && A_KEYHIST=1
  A_KEYHISTN="$(count_key "$A_HIST")"
  A_KEYANY="$(count_key "$A_ALL")"

  # ---- kimi 补全：弹窗与正文污染的特征判定（2026-12-08 13:30/13:41/13:54 MST 实帧）----
  # 输入框正文去掉行首提示符后的归一化串；分类只用于 kimi 家族的新增分支，
  # 其余分支沿用 r-next2 判据不变。
  A_COMPBODY="$(printf '%s' "$A_COMP" | LC_ALL=C sed -e 's/^>//' -e 's/^❯//' -e 's/^›//')"
  A_KBODYLEN="$(printf '%s' "$A_COMPBODY" | LC_ALL=C wc -c | LC_ALL=C tr -d ' ')"
  A_POPUP=0; A_KSTATE=""; A_KPOLLUTE_SUFFIX=""; A_KPOLLUTE_LEN=0; A_KPOLLUTE_OK=0
  if [ "$A_FAM" = "kimi-box" ]; then
    # 弹窗：输入框底边之下出现「(n/m)」计数，且上方 12 行内有一条「→ 候选」。
    if LC_ALL=C awk '
      { t=$0
        sub(/^[ \t]+/,"",t)
        while(substr(t,1,3)=="│" || substr(t,1,3)=="┃"){ t=substr(t,4); sub(/^[ \t]*/,"",t) }
        sub(/[ \t]+$/,"",t)
        while(length(t)>=3 && (substr(t,length(t)-2,3)=="│" || substr(t,length(t)-2,3)=="┃")){
          t=substr(t,1,length(t)-3); sub(/[ \t]+$/,"",t) }
        T[NR]=t }
      END{
        c=0
        for(i=1;i<=NR;i++) if(T[i] ~ /^\([0-9]+\/[0-9]+\)$/){ c=i; break }
        if(c==0) exit 1
        for(i=c-1;i>=1 && i>=c-12;i--)
          if(substr(T[i],1,3)=="→" || substr(T[i],1,3)=="❯") exit 0
        exit 1
      }' "$out/pop.raw" 2>/dev/null; then
      A_POPUP=1
    fi
    if [ -n "$NM" ] && [ -n "$A_COMPBODY" ]; then
      if [ "$A_COMPBODY" = "$NM" ]; then
        A_KSTATE="exact"
      elif [ "$A_KBODYLEN" -ge 24 ] && suffix_of "$NM" "$A_COMPBODY"; then
        # 长消息把输入框顶部顶出可见区：可见正文是原文的完整后缀，未多出任何字符。
        A_KSTATE="tail"
      else
        local krest=""
        if krest="$(prefix_rest "$A_COMPBODY" "$NM")"; then
          A_KSTATE="polluted"; A_KPOLLUTE_SUFFIX="$krest"
        else
          A_KSTATE="unknown"
        fi
      fi
    elif [ -z "$A_COMPBODY" ]; then
      A_KSTATE="empty"
    else
      A_KSTATE="unknown"
    fi
    # 污染后缀必须可确认：字符集合受限、长度从 capture 计算、与原文末行同排紧邻、
    # 去掉后缀后的该行正文仍是原文后缀。任一不满足即 fail-closed（不删任何字符）。
    if [ "$A_KSTATE" = "polluted" ]; then
      local ks="$A_KPOLLUTE_SUFFIX" klast klast2 kpre kpren
      A_KPOLLUTE_LEN="$(printf '%s' "$ks" | LC_ALL=C wc -c | LC_ALL=C tr -d ' ')"
      if [ "$A_KPOLLUTE_LEN" -ge 1 ] && [ "$A_KPOLLUTE_LEN" -le 48 ] \
         && printf '%s' "$ks" | LC_ALL=C grep -qE '^[A-Za-z0-9._/-]+$' \
         && ! printf '%s' "$ks" | LC_ALL=C grep -qE '^/|//'; then
        # 至少含「.」或「/」：只认补全候选常见形态（目录/文件名），裸单词 fail-closed。
        case "$ks" in
          *.*|*/*)
            klast="$(last_comp_line "$out/comp.raw")"
            klast2="$(printf '%s\n' "$klast" | strip_comp_line)"
            case "$klast2" in
              *"$ks")
                kpre="${klast2%"$ks"}"
                case "${kpre: -1}" in
                  ' '|$'\t') : ;;
                  *)
                    kpren="$(printf '%s' "$kpre" | norm)"
                    if [ -n "$kpren" ] && suffix_of "$NM" "$kpren"; then
                      A_KPOLLUTE_OK=1
                    fi ;;
                esac ;;
            esac ;;
        esac
      fi
      [ "$A_KPOLLUTE_OK" = 1 ] || A_KSTATE="polluted-unconfirmed"
    fi
  fi

  # 输入框里在消息之前是否还压着别的正文（发送前输入框里可能有他人草稿）
  A_COMPPRIOR=0; A_COMPPRIOR_PRE=""
  if [ "$A_KEYCOMP" = 1 ]; then
    local pre=""
    if [ "$A_FAM" = "opencode-box" ]; then
      # r-next：长消息把输入框顶高后，上方 transcript 的 ┃ 块会与输入框块连成一片（2026-12-08 01:41 实测，
      # 输入框首行上面紧贴一条 transcript 表格行）。只认「与本消息首行相邻、中间没有空行」的正文，
      # 避免把 transcript 行当成他人草稿。真实草稿会被 send-keys -l 追加在本消息之前，中间不会隔空行；
      # 若单行里找不到 key（本消息首行被折行拆开），退回整块前缀判据，保持 fail-closed。
      pre="$(LC_ALL=C awk -v key="$KEYSHORT" '
        { n++; row=$0; gsub(/[ \t]/,"",row); R[n]=row }
        END{
          k=0
          for(i=1;i<=n;i++){ if(index(R[i],key)>0){ k=i; break } }
          if(k==0){ print "__R_NEXT_FALLBACK__"; exit }
          pre=substr(R[k],1,index(R[k],key)-1)
          j=k-1
          while(j>=1 && R[j]!=""){ pre=R[j] pre; j-- }
          print pre
        }' "$out/comp.content.raw")"
      if [ "$pre" = "__R_NEXT_FALLBACK__" ]; then
        pre="${A_COMPCONTENT%%"$KEYSHORT"*}"
      fi
    else
      pre="${A_COMPCONTENT%%"$KEYSHORT"*}"
    fi
    pre="${pre//›/}"; pre="${pre//❯/}"; pre="${pre//>/}"; pre="${pre//❮/}"
    pre="${pre//AskCodextodoanything/}"; pre="${pre//AskMcodetodoanything/}"
    pre="${pre//Suggestednextmessage/}"; pre="${pre//Tabaccept/}"
    A_COMPPRIOR_PRE="$pre"
    [ -n "$pre" ] && A_COMPPRIOR=1
  fi
}

dbg() {
  [ "$DBG" = 1 ] || return 0
  echo "[dbg] $1 fam=$A_FAM comp=$A_CS-$A_CE n=$A_N nocomp=$A_NOCOMP dialog=$A_DIALOG queued=$A_QUEUED/$A_QUEUED_WHY queuedoc=$A_QUEUED_OC busy=$A_BUSY suggest=$A_SUGGEST compdraft=$A_COMPDRAFT keycomp=$A_KEYCOMP compprior=$A_COMPPRIOR keyhist=$A_KEYHIST keyhistn=$A_KEYHISTN keyany=$A_KEYANY popup=${A_POPUP:-0} kstate=${A_KSTATE:-} kpollute=${A_KPOLLUTE_LEN:-0}/${A_KPOLLUTE_OK:-0} base_hist=${BASE_HIST:-} base_any=${BASE_ANY:-} base_busy=${BASE_BUSY:-}" >&2
  if [ "$DBG" = 1 ] && [ "${A_COMPDRAFT:-0}" = 1 ]; then
    echo "[dbg] $1 draft=<$A_DRAFTTEXT>" >&2
  fi
  if [ "$DBG" = 1 ] && [ "${A_COMPPRIOR:-0}" = 1 ]; then
    echo "[dbg] $1 prior=<$A_COMPPRIOR_PRE>" >&2
  fi
}

log_line() {
  echo "$(date '+%F %T') $1 $P $RAWKEY${2:+ $2}" >> "$L"
}
report_delivered() {
  echo "DELIVERED $P $(date +%T)"
  log_line OK ""
  exit 0
}
report_pending() {
  echo "PENDING $P $(date +%T) reason=$1"
  log_line PEND "reason=$1"
  exit 2
}

capture() { tmux capture-pane -p -J -t "$P" -S "-$HIST"; }

TMPD="$(mktemp -d)"
trap 'rm -rf "$TMPD"' EXIT

# ---- 发送前基线 ----
capture > "$TMPD/pre.raw"
analyze "$TMPD/pre.raw" "$TMPD/pre"
BASE_HIST="$A_KEYHISTN"; BASE_ANY="$A_KEYANY"; BASE_BUSY="$A_BUSY"
dbg "pre"

if [ "$A_DIALOG" = 1 ]; then
  report_pending "dialog-open-before-send"
fi

if [ "$A_NOCOMP" = 1 ] && [ "$ALLOW_DIRTY" != 1 ]; then
  report_pending "composer-not-identified-before-send"
fi

if [ "$A_COMPDRAFT" = 1 ] && [ "$ALLOW_DIRTY" != 1 ]; then
  report_pending "input-box-not-empty-before-send"
fi

if [ "$DRY" = 1 ]; then
  echo "DRYRUN $P $(date +%T) fam=$A_FAM dialog=$A_DIALOG busy=$A_BUSY suggest=$A_SUGGEST compdraft=$A_COMPDRAFT keycomp=$A_KEYCOMP keyhist=$A_KEYHIST"
  exit 0
fi

# ---- 发送第一段：只打原文，不带 Enter ----
tmux send-keys -t "$P" -l "$M"

# ---- Enter 前复核：弹框/队列/看不到本消息 一律零 Enter ----
ENTER_OK=0
KIMI_ACTED=0
KIMI_STREAM=0
j=0
while [ "$j" -lt "$MID_TRIES" ]; do
  sleep "$KEYGAP"
  capture > "$TMPD/mid.raw"
  analyze "$TMPD/mid.raw" "$TMPD/mid"
  dbg "mid$j"
  # 顺序要紧：本消息已经在输入框里（keycomp=1）时，即使窗格里还留着更早一条排队消息的
  # 「↑ to edit · ctrl-s to steer immediately」标记，也应当允许发 Enter；否则会把派单卡住。
  # （2026-12-07 19:13 MST 实测：%3 有一条排队中的旧消息时，queued 判据会误拦本次发送。）
  # 反过来，本消息不在输入框里却出现排队标记，才说明它被收进了队列，此时零 Enter。
  if [ "$A_DIALOG" = 1 ]; then report_pending "dialog-after-literal-no-enter"; fi
  if [ "$A_NOCOMP" = 1 ]; then report_pending "composer-not-identified-after-literal"; fi
  # kimi 补全（裁定 13:50：先清污染再提交；弹窗可见与正文污染分开处理）：
  #   污染后缀不可确认 -> 零 Enter、零清理键；弹窗可见但正文不可判定 -> 同样零键。
  #   可确认时：Escape 关弹窗（污染路径再按 capture 算出的字符数 BSpace），
  #   随后 capture 复核正文=原文（或原文可见后缀）才允许 Enter；复核不过 -> PENDING。
  if [ "$A_FAM" = "kimi-box" ] && [ "$KIMI_ACTED" = 0 ]; then
    if [ "$A_KSTATE" = "polluted-unconfirmed" ]; then
      report_pending "completion-pollution-unconfirmed-no-enter"
    fi
    if [ "$A_POPUP" = 1 ] && [ "$A_KSTATE" != "exact" ] && [ "$A_KSTATE" != "tail" ] && [ "$A_KSTATE" != "polluted" ]; then
      report_pending "completion-popup-body-unverified-no-enter"
    fi
    if [ "$A_POPUP" = 1 ] || [ "$A_KSTATE" = "polluted" ]; then
      KIMI_ACTED=1; KIMI_STREAM=1
      if [ "$DBG" = 1 ]; then
        echo "[dbg] kimi-act popup=$A_POPUP state=$A_KSTATE suffix=<$A_KPOLLUTE_SUFFIX> bs=$A_KPOLLUTE_LEN" >&2
      fi
      if [ "$A_KSTATE" = "polluted" ]; then
        # 先 Escape 关弹窗（无弹窗时同样按 13:30 实测的人工步骤执行），
        # 再按 capture 中确认的后缀字符数 BSpace；不猜长度、不重打正文。
        tmux send-keys -t "$P" Escape
        kk=0; KBARGS=""
        while [ "$kk" -lt "$A_KPOLLUTE_LEN" ]; do
          KBARGS="$KBARGS BSpace"; kk=$((kk+1))
        done
        tmux send-keys -t "$P" $KBARGS
      else
        tmux send-keys -t "$P" Escape
      fi
      sleep "$KEYGAP"
      capture > "$TMPD/fix.raw"
      analyze "$TMPD/fix.raw" "$TMPD/fix"
      dbg "fix"
      if [ "$A_POPUP" != 0 ]; then
        report_pending "completion-popup-unresolved-no-enter"
      fi
      if [ "$A_KSTATE" = "exact" ] || [ "$A_KSTATE" = "tail" ]; then
        ENTER_OK=1; break
      fi
      report_pending "completion-cleanup-verify-failed-no-enter"
    fi
  fi
  if [ "$A_KEYCOMP" = 1 ] && [ "$A_COMPPRIOR" = 1 ]; then
    report_pending "input-echo-with-prior-text-no-enter"
  fi
  if [ "$A_KEYCOMP" = 1 ]; then ENTER_OK=1; break; fi
  if [ "$A_QUEUED" = 1 ]; then report_pending "queued-after-literal-no-enter"; fi
  if [ "$A_QUEUED_OC" = 1 ]; then report_pending "queued-opencode-after-literal-no-enter"; fi
  if [ "$A_KEYANY" -gt "$BASE_ANY" ]; then ENTER_OK=1; break; fi
  j=$((j+1))
done

if [ "$ENTER_OK" != 1 ]; then
  report_pending "literal-not-echoed-no-enter"
fi

# ---- 发送第二段：一次 Enter ----
tmux send-keys -t "$P" Enter

i=0
while [ "$i" -lt "$TRIES" ]; do
  sleep "$INTERVAL"
  capture > "$TMPD/cur.raw"
  analyze "$TMPD/cur.raw" "$TMPD/cur"
  dbg "poll$i"
  if [ "$A_NOCOMP" = 1 ]; then report_pending "composer-not-identified"; fi
  if [ "$A_DIALOG" = 1 ]; then report_pending "dialog"; fi
  if [ "$A_QUEUED" = 1 ]; then report_pending "$A_QUEUED_WHY"; fi
  if [ "$A_QUEUED_OC" = 1 ]; then report_pending "queued-opencode"; fi
  if [ "$A_KEYCOMP" = 1 ]; then
    if [ "$A_COMPPRIOR" = 1 ]; then report_pending "input-echo-with-prior-text"; fi
    report_pending "input-echo"
  fi
  if [ "$A_KEYHIST" = 1 ] && [ "$A_KEYHISTN" -gt "$BASE_HIST" ]; then
    report_delivered
  fi
  if [ "$A_KEYANY" -gt "$BASE_ANY" ]; then report_pending "key-present-composer-unknown"; fi
  # kimi 补全路径的送达判据只看历史区已提交正文；忙碌态不作为送达证据。
  if [ "$KIMI_STREAM" != 1 ] && [ "$A_BUSY" = 1 ] && [ "$BASE_BUSY" = 0 ]; then report_delivered; fi
  if [ "$A_SUGGEST" = 1 ]; then report_pending "mcode-suggestion-composer-empty"; fi
  i=$((i+1))
done

if [ "$A_BUSY" = 1 ] && [ "$BASE_BUSY" = 1 ]; then
  report_pending "busy-preexisting-no-trace"
fi

echo "NOT-DELIVERED $P"
log_line FAIL ""
exit 1
