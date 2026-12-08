# ruff: noqa: S101
"""T-T1207-TB114-HOOK 回归：tb114 文件跑完后，同进程的后续用例不再受 netguard 审计钩子影响。

文件名排在 test_tb114_bootstrap_restart_t_t47.py 之后（zz），同一 pytest 进程按路径排序时先跑 tb114。
本文件不自己调用 ingest_worker.main()：修复是 tb114 文件内的 autouse 夹具，只有经过 tb114 文件的用例才生效。
所以必须与 tb114 文件同一进程、按路径顺序一起运行，才有回归意义。
"""

from __future__ import annotations

import subprocess
import sys


def test_subprocess_allowed_after_tb114_file() -> None:
    proc = subprocess.run(
        [sys.executable, "-c", "print('ok')"],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "ok"
