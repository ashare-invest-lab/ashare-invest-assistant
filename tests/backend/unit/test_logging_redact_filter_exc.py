"""RedactFilter 对带异常的日志记录：异常文本先格式化、再脱敏。

独立直测，不靠同进程里别的测试文件先挂过滤器（CI-EFF-C3-COV-SWAP-1211）。
样本都是虚构的：一个 9 位数字（应被替换）和一个运行时生成的 UUID（应整体保留）。
"""

from __future__ import annotations

import io
import logging
import sys
import uuid

from app.common.logging import RedactFilter

NAME = "fictional.redact_filter_exc"
ACCOUNT = 123456789
BATCH = uuid.UUID(int=0x71)


def _raise() -> None:
    raise ValueError(f"account {ACCOUNT} batch {BATCH} rejected")


def test_redact_filter_formats_and_redacts_exception_text() -> None:
    record = logging.LogRecord(
        NAME, logging.ERROR, __file__, 1, "account %s batch %s rejected", (ACCOUNT, BATCH), None
    )
    try:
        _raise()
    except ValueError:
        record.exc_info = sys.exc_info()
    assert record.exc_text is None

    assert RedactFilter().filter(record) is True

    assert isinstance(record.exc_text, str)
    assert "Traceback (most recent call last)" in record.exc_text
    assert f"ValueError: account *** batch {BATCH} rejected" in record.exc_text
    assert str(ACCOUNT) not in record.exc_text
    assert record.getMessage() == f"account *** batch {BATCH} rejected" and record.args is None


def test_redact_filter_on_a_handler_redacts_the_logged_traceback() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler.addFilter(RedactFilter())
    logger = logging.getLogger(NAME + ".handler")
    logger.setLevel(logging.ERROR)
    logger.propagate = False
    logger.addHandler(handler)
    try:
        try:
            _raise()
        except ValueError:
            logger.exception("account %s failed", ACCOUNT)
    finally:
        logger.removeHandler(handler)
        handler.close()

    text = stream.getvalue()
    assert "account *** failed" in text
    assert f"ValueError: account *** batch {BATCH} rejected" in text
    assert str(ACCOUNT) not in text
