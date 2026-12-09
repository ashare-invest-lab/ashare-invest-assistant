"""Shared refusal for retired probe entry points."""

import sys

OFFLINE_MESSAGE = "探针已离线。真实诊断请由运维通过共享出口执行。"


class ProbeOffline(SystemExit):
    def __init__(self) -> None:
        super().__init__(OFFLINE_MESSAGE)


def refuse() -> int:
    print(OFFLINE_MESSAGE, file=sys.stderr)
    return 1
