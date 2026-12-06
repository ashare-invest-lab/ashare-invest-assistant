"""Synthetic inputs for the offline benchmark price package."""

import gzip
import json
from datetime import date
from pathlib import Path

import pytest
import tdx_index_reference as tool

START = date(2026, 8, 7)
END = date(2026, 8, 11)


def day_row(day_number):
    return tool.ref.tdx_local.DAY_LAYOUT.pack(
        day_number, 123400, 124000, 123000, 123700, 0, 0, 0
    )


@pytest.fixture
def roots(tmp_path):
    vipdoc, out = tmp_path / "vipdoc", tmp_path / "out"
    (vipdoc / tool.SOURCE).parent.mkdir(parents=True)
    out.mkdir()
    return vipdoc, out


def test_package_contains_points_and_keeps_missing_days(roots):
    vipdoc, out = roots
    raw = day_row(20260807) + day_row(20260810)
    (vipdoc / tool.SOURCE).write_bytes(raw)
    origin = tool.ref.sha(raw)
    result = tool.build(vipdoc, out, origin, START, END)
    path = Path(result["path"])
    assert path == out / tool.AREA / f"{result['sha256']}.json.gz"
    assert tool.ref.sha(path.read_bytes()) == result["sha256"]
    data = json.loads(gzip.decompress(path.read_bytes()))
    assert data == {
        "schema": "tdx-index-price-v1",
        "source": "tdx_local",
        "usage": "historical_reference_only",
        "unit": "points",
        "code": "000300.SH",
        "source_sha256": origin,
        "calendar_sha256": tool.ref.sha(tool.ref.CALENDAR.read_bytes()),
        "registered_at": result["registered_at"],
        "dates": ["2026-08-07", "2026-08-10", "2026-08-11"],
        "bars": [
            [0, 123400, 124000, 123000, 123700],
            [1, 123400, 124000, 123000, 123700],
        ],
    }
    assert result["latest"] == "2026-08-10" and result["through"] == "2026-08-11"


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (day_row(20260807) + day_row(20260807), "date_order"),
        (day_row(20260807) + day_row(20260808), "off_calendar_bar"),
        (day_row(20260807) + b"x", "invalid_daily_bar"),
        (day_row(20260806), "empty_series"),
    ],
)
def test_rejects_invalid_input_without_writing(roots, raw, reason):
    vipdoc, out = roots
    (vipdoc / tool.SOURCE).write_bytes(raw)
    with pytest.raises(tool.ref.Refused, match=reason):
        tool.build(vipdoc, out, tool.ref.sha(raw), START, END)
    assert not list(out.iterdir())


def test_rejects_changes_to_pinned_source(roots):
    vipdoc, out = roots
    (vipdoc / tool.SOURCE).write_bytes(day_row(20260807))
    with pytest.raises(tool.ref.Refused, match="source_mismatch"):
        tool.build(vipdoc, out, tool.ref.sha(day_row(20260810)), START, END)
    assert not list(out.iterdir())
