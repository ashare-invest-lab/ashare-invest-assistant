#!/usr/bin/env python3
# 生成 PW-TMUX-SEND-KIMI-COMPLETION-1208 的假 tmux 夹具帧。
# 真实帧取自 tmp-tb01/real/lead-frames/{tb28-header,tb31-accept,tb32-baseline}；
# 派生帧只做三类可复核改动：删弹窗候选行、把输入框正文改为空、把已提交原文写入历史区。
# 不联网、不访问任何真实窗格。
import os, sys, textwrap

BASE = os.path.dirname(os.path.abspath(__file__))
TB = os.path.normpath(os.path.join(BASE, '..'))
Q = os.path.normpath(os.path.join(TB, '..'))
OUT = os.path.join(BASE, 'frames')
os.makedirs(OUT, exist_ok=True)

def read(p):
    with open(p, encoding='utf-8') as f:
        return f.read().splitlines()

def write(name, lines):
    p = os.path.join(OUT, name)
    with open(p, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(lines) + ('\n' if lines else ''))
    return p

def box_span(lines):
    bottom = None
    for i in range(len(lines) - 1, -1, -1):
        if '╰' in lines[i]:
            bottom = i
            break
    top = None
    if bottom is not None:
        for i in range(bottom - 1, -1, -1):
            if '╭' in lines[i]:
                top = i
                break
    return top, bottom

def popup_lines(lines, bottom):
    # 输入框底边之后、footer 之前的候选列表（行首可带空格再带 │）
    out = []
    i = bottom + 1
    while i < len(lines):
        s = lines[i].lstrip(' ')
        if s.startswith('│'):
            out.append(i)
            i += 1
            continue
        break
    return out

def strip_popup(lines):
    top, bottom = box_span(lines)
    if bottom is None:
        return list(lines)
    drop = set(popup_lines(lines, bottom))
    return [l for i, l in enumerate(lines) if i not in drop]

def empty_composer(lines):
    top, bottom = box_span(lines)
    if top is None:
        raise SystemExit('no composer box')
    top_line = lines[top]
    width = max(len(top_line), 60)
    body = ' │ >' + ' ' * (width - len(' │ >') - 1) + '│'
    return lines[:top + 1] + [body] + lines[bottom:]

def submitted_block(msg, width=92):
    parts = [msg[i:i + width] for i in range(0, len(msg), width)] or ['']
    out = [' ❯ ' + parts[0]]
    for p in parts[1:]:
        out.append('   ' + p)
    return out

def make_post(src, msg):
    lines = strip_popup(read(src))
    top, bottom = box_span(lines)
    if top is None:
        raise SystemExit('no box in ' + src)
    ec = empty_composer(lines)
    return lines[:top] + submitted_block(msg) + [''] + ec[top:]

def make_clean_mid(src, pollution):
    lines = strip_popup(read(src))
    out = []
    for l in lines:
        if pollution and pollution in l:
            l = l.replace(pollution, ' ' * len(pollution))
        out.append(l)
    return out

def replace_composer_body(lines, body):
    top, bottom = box_span(lines)
    return lines[:top + 1] + [' │ > ' + body] + lines[bottom:]

def append_popup(lines):
    top, bottom = box_span(lines)
    popup = [' │   → .agents/', ' │     .git/', ' │     (1/29)']
    tail = lines[bottom + 1:]
    head = lines[:bottom + 1]
    return head + popup + tail

tb28 = os.path.join(Q, 'tmp-tb01/real/lead-frames/tb28-header/post-133057.txt')
tb31 = os.path.join(Q, 'tmp-tb01/real/lead-frames/tb31-accept/post-134039.txt')
tb32 = os.path.join(Q, 'tmp-tb01/real/lead-frames/tb32-baseline/post-135425.txt')
msg28 = open(os.path.join(Q, 'msg-tb28-header-add.txt'), encoding='utf-8').read().strip()
msg31 = open(os.path.join(Q, 'msg-tb31-accept.txt'), encoding='utf-8').read().strip()
msg32 = open(os.path.join(Q, 'msg-tb32-baseline.txt'), encoding='utf-8').read().strip()

# tb28 / tb31：真实污染帧（正文末尾被插入 .agents/ 8 字符）、清理后、提交后
write('tb28_mid1.txt', read(tb28))
write('tb28_mid2.txt', make_clean_mid(tb28, '.agents/'))
write('tb28_post.txt', make_post(tb28, msg28))
write('tb31_mid1.txt', read(tb31))
write('tb31_mid2.txt', make_clean_mid(tb31, '.agents/'))
write('tb31_post.txt', make_post(tb31, msg31))

# tb32：真实弹窗帧（正文干净、可见部分是原文后缀）、关弹窗后、提交后
tb32_lines = read(tb32)
write('tb32_mid1.txt', tb32_lines)
write('tb32_mid2.txt', strip_popup(tb32_lines))
write('tb32_post.txt', make_post(tb32, msg32))

# 弹窗 + 正文不可判定（他人草稿）：应零键 PENDING
write('tb32_unknown.txt', replace_composer_body(tb32_lines, '他人的旧草稿未提交'))

# 弹窗 + 正文=原文（非滚动可见）：Escape 后提交
popup_exact = [
    ' ● 已写回同回执：',
    '',
    '  Worked for 2m 56s · done 5:51 PM',
    ' ╭──────────────────────────────────────────────────────────────╮',
    ' │ > POPUP-EXACT-888881                                          │',
    ' ╰──────────────────────────────────────────────────────────────╯',
    ' │   → .agents/                                                 │',
    ' │     .git/                                                    │',
    ' │     (1/29)                                                   │',
    ' Never Ask  K3.1 Pro thinking: high  /mnt/f/ashare-invest-assistant  team-b [+10]',
]
write('popup_exact_mid1.txt', popup_exact)
write('popup_exact_mid2.txt', strip_popup(popup_exact))
write('popup_exact_post.txt', make_post(os.path.join(OUT, 'popup_exact_mid1.txt'), 'POPUP-EXACT-888881'))

# 污染 + 弹窗同时可见：Escape + BSpace×8 后提交
write('tb28_popup_mid1.txt', append_popup(read(tb28)))
write('tb28_popup_mid2.txt', make_clean_mid(tb28, '.agents/'))
write('tb28_popup_post.txt', make_post(tb28, msg28))

# 污染后缀不可确认（非 ASCII 后缀）：零清理键 PENDING
suffix_bad = [
    ' ● 已写回同回执：',
    '',
    '  Worked for 2m 56s · done 5:51 PM',
    ' ╭──────────────────────────────────────────────────────╮',
    ' │ > FAILCLOSED-POLLUTION-777771乱码                   │',
    ' ╰──────────────────────────────────────────────────────╯',
    ' Never Ask  K3.1 Pro thinking: high  /mnt/f/ashare-invest-assistant  team-b [+10]',
]
write('poll_unconfirmed_mid1.txt', suffix_bad)

# 污染在独立一行（有空白分隔，不能确认）：零清理键 PENDING
suffix_newline = [
    ' ● 已写回同回执：',
    '',
    '  Worked for 2m 56s · done 5:51 PM',
    ' ╭──────────────────────────────────────────────────────╮',
    ' │ > NEWLINE-POLLUTION-999991                           │',
    ' │     .agents/                                         │',
    ' ╰──────────────────────────────────────────────────────╯',
    ' Never Ask  K3.1 Pro thinking: high  /mnt/f/ashare-invest-assistant  team-b [+10]',
]
write('poll_newline_mid1.txt', suffix_newline)

# 污染后缀是裸单词（不含 . 或 /，不像补全候选）：零清理键 PENDING
suffix_bare = [
    ' ● 已写回同回执：',
    '',
    '  Worked for 2m 56s · done 5:51 PM',
    ' ╭──────────────────────────────────────────────────────╮',
    ' │ > BAREWORD-POLLUTION-666661xyz                      │',
    ' ╰──────────────────────────────────────────────────────╯',
    ' Never Ask  K3.1 Pro thinking: high  /mnt/f/ashare-invest-assistant  team-b [+10]',
]
write('poll_bareword_mid1.txt', suffix_bare)

# 清理后复核仍见污染：PENDING，不再发 Enter
write('tb28_still_mid2.txt', read(tb28))

# 关弹窗后复核仍见弹窗：PENDING
write('tb32_still_mid2.txt', read(tb32))

# 清理并提交后，历史区没有正文、只有忙碌态：kimi 补全路径不得判 DELIVERED
post_busy = make_post(tb28, msg28)
for i, l in enumerate(post_busy):
    if 'Worked for' in l:
        post_busy[i] = ' ⠹ Working for 17s · Tip: press ctrl+b to background'
        break
post_busy = [l for l in post_busy if not l.startswith(' ❯ ') and not l.startswith('   ')]
write('tb28_post_busy.txt', post_busy)

print('frames written to', OUT)
for n in sorted(os.listdir(OUT)):
    print(' ', n)
