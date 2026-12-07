"""Parsing for explicit market-data timestamps."""

from __future__ import annotations

import datetime as dt
import re

# Match the wire format before parsing. fromisoformat silently truncates excess
# precision and can normalize an offset with out-of-range minutes.
_ZONED_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:[0-5]\d)",
    re.ASCII,
)


def parse_zoned_timestamp(value: str) -> dt.datetime | None:
    if not _ZONED_TIMESTAMP.fullmatch(value):
        return None
    try:
        return dt.datetime.fromisoformat(value).astimezone(dt.UTC)
    except (ValueError, OverflowError):
        return None
