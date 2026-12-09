#!/usr/bin/env bash
# renew-g12.sh —— G12-RENEW-1209：F4 个人收盘分时 / F7 六指数 回执续签包装（一次性 root 容器挂回执卷）
# 状态：未执行、待编排者批。执行人：本机 tmux（编排者批准后）。截止：北京 12-15 17:10 前装好并核验。
# 用法：
#   bash renew-g12.sh --target f4                 # dry-run（默认，只读）
#   bash renew-g12.sh --target f4 --apply         # 写入（同卷备份 → 同目录临时文件 → 原子 rename → 写后核验，失败自动恢复）
#   bash renew-g12.sh --target f4 --verify        # 只读核验
#   bash renew-g12.sh --target f4 --rollback latest [--apply]   # latest=本单最新 .bak-g12-* 备份；也可写备份名
#   --target f7 同上。
# 出处：一次性 root 容器写卷 deploy/runbooks/receipts.md「用一次性 root 容器写入」；卷名 <前缀>_aia_receipts（compose/docker-compose.yml:562-563）；
#       包装结构沿用 reports/UI-PATROL-TRIAGE-1209/sql/renew-sector-close.sh。
# 凡把脚本经 stdin 送进容器的 docker run 一律带 -i（错题本 docker exec 缺 -i 两条）。
# 不调麦蕊（--network none）、不重启服务、不删卷。生效不需要重启（读取方每轮重读文件）。
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
IMAGE=${IMAGE:-aia-backend:aia-local}   # collect3.out.txt:5-6 ingest/worker 现役镜像 tag
PREFIX=${PREFIX:-aia-local}            # 卷 aia-local_aia_receipts（M1208-RECEIPT-RENEW.md:22）
VOL="${PREFIX}_aia_receipts"
docker volume inspect "$VOL" >/dev/null 2>&1 || { echo "找不到卷 $VOL（可 PREFIX=... 覆盖）"; exit 1; }
docker run --rm --network none --user 0 --entrypoint python3 "$IMAGE" -c 'pass' >/dev/null 2>&1 \
  || { echo "镜像 $IMAGE 不能以 python3 入口运行（可 IMAGE=... 覆盖）"; exit 1; }
echo "卷=$VOL  默认 dry-run（加 --apply 才写）"
docker run --rm -i --network none --user 0 -w /app/src/backend -v "$VOL:/r" --entrypoint python3 "$IMAGE" - --dir /r "$@" < "$HERE/renew_g12.py"
