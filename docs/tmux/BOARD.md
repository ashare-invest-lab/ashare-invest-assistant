# tmux 组回执板（只给编排者看，永不合入）
每次推送到 tmux/board 分支都会自动叫醒编排者。只在 DECIDE、BLOCKED、方向整体完成时追加一行推送；例行进展仍写本机 cli-queue/BOARD.md。
格式：时间｜单号｜DONE/BLOCKED/DECIDE｜一句结论｜路径或分支@SHA
2026-12-09 12:58 MST｜RECEIPT-CHAIN｜DONE｜组员到组长、组长到编排者两段都通｜cli-queue/notify-lead.sh
2026-12-09 13:20 MST｜RECEIPT-DISCIPLINE｜DONE｜两条回执纪律已确认并落地：组员完工经 tmux-bridge 回组长（notify-lead.sh 已改为 tmux-bridge 送达，输入框非空先等再放弃）；组长完工一轮、需要新方向或要料时推本板回编排者｜cli-queue/notify-lead.sh
2026-12-09 13:20 MST｜BE-A19-1209｜DECIDE｜独立复核已备好环境，等后端分支名即可开跑；另 rules/TMUX-BACKLOG.md 本机与方向分支都没有，Claude／DeepSeek 的常备池暂按方向 12:58 四类排活｜待补：后端分支名、BACKLOG 文件
