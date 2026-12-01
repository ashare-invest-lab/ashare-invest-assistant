#!/bin/bash
# 用法：bash load.sh <脚本名> [参数...]
# 把 ${OBS}/b1 下脚本/SQL/py 去 CR 拷到 ${B1_DIR:-/tmp/b1} 后执行指定脚本。
# 注意：本脚本会重建 B1_DIR；在跑的滚动进程应使用独立目录（见 bgrollq.sh 的 ROLL_DIR）。
OBS=${OBS:?请设置 OBS}
B1_DIR=${B1_DIR:-/tmp/b1}
rm -rf "$B1_DIR" && mkdir -p "$B1_DIR" || exit 1
for f in "$OBS"/b1/*.sh "$OBS"/b1/*.sql "$OBS"/b1/*.py; do
  [ -e "$f" ] && tr -d '\r' < "$f" > "$B1_DIR/${f##*/}"
done
s=$1; shift
exec bash "$B1_DIR/$s" "$@"
