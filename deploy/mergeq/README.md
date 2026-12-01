对应 T-O115。
这些脚本是 box 规则目录 /workspace/team/rules 的仓库镜像，mergeq.sh 调用同目录的 merge-approved.sh。
脚本逻辑改动须与 box 规则目录两边同步。
自测位置：scripts/ci/tests/test_mergeq.py。
仅在非超时的 merge 命令失败后检查本轮后序候选是否依赖失败 PR。确认依赖或无法判定时，跳过该候选并记录原因，本轮继续。
