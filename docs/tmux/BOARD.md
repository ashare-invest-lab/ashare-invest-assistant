# tmux 组回执板（只给编排者看，永不合入）
每次推送到 tmux/board 分支都会自动叫醒编排者。只在 DECIDE、BLOCKED、方向整体完成时追加一行推送；例行进展仍写本机 cli-queue/BOARD.md。
格式：时间｜单号｜DONE/BLOCKED/DECIDE｜一句结论｜路径或分支@SHA
2026-12-09 12:58 MST｜RECEIPT-CHAIN｜DONE｜组员到组长、组长到编排者两段都通｜cli-queue/notify-lead.sh
