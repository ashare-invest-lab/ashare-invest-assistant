"""历史回放的输入、输出和可调用替身限于当前 pytest 临时工作区。"""
from pathlib import Path

workspace: Path | None = None


def require_workspace(*paths: Path) -> None:
    if workspace is None or any(not path.resolve().is_relative_to(workspace) for path in paths):
        raise RuntimeError("历史回放需要当前测试的临时目录")
