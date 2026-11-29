"""Offline checks of the explicit migration snapshot; no database or DDL execution."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from .tt21_head import expected_main_head

BACKEND = Path(__file__).resolve().parents[3] / 'src/backend'


def test_explicit_mainline_snapshot_has_reviewed_0041_head():
    manifest = json.loads(Path(__file__).with_name('tt21_mainline.json').read_text())
    assert manifest['baseline'] == '18e27b3aadc3bd3fb21e829f1a97c25498cbf0d2'
    assert manifest['main_migration_baseline'] == '465e02046fa8d971897603742497444f884e89a2'
    assert manifest['expected_head'] == '0041'
    assert len(manifest['migrations']) == 40

    config = Config()
    config.set_main_option('script_location', str(BACKEND / 'migrations'))
    script = ScriptDirectory.from_config(config)
    assert len(script.get_heads()) == 1
    assert script.get_bases() == ['0001']
    chain = list(script.walk_revisions())
    revisions = [revision.revision for revision in chain]
    assert '0020' in revisions
    assert manifest['expected_head'] in revisions
    assert [revision.down_revision for revision in chain] == [*revisions[1:], None]
    reviewed_chain = chain[revisions.index(manifest['expected_head']):]
    assert {Path(revision.path).name for revision in reviewed_chain} == {
        row['migration_file'] for row in manifest['migrations']
    }


@pytest.mark.parametrize('mutation', ['change', 'add', 'remove'])
def test_explicit_mainline_snapshot_rejects_unreviewed_migrations(tmp_path, mutation):
    target = tmp_path / 'backend'
    shutil.copytree(BACKEND / 'migrations', target / 'migrations')
    versions = target / 'migrations/versions'
    if mutation == 'change':
        migration = versions / '0034_tb133_minute_bars_sources.py'
        migration.write_bytes(migration.read_bytes() + b'\n# unreviewed change\n')
    elif mutation == 'add':
        (versions / '0037_unreviewed.py').write_text("revision = '0037'\ndown_revision = '0036'\n")
    else:
        (versions / '0034_tb133_minute_bars_sources.py').unlink()
    with pytest.raises(AssertionError, match='受测迁移文件不是固定main'):
        expected_main_head(target)
