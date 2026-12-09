"""T-O123：会真调麦蕊的开关默认关闭。"""

from __future__ import annotations

from pathlib import Path

import pytest

import check_mairui_defaults as cmd
from conftest import REPO, write


def test_repo_defaults_are_safe() -> None:
    assert cmd.check(REPO) == []


def baseline(repo: Path) -> None:
    write(repo, cmd.BASE_COMPOSE.as_posix(), """services:
  api:
    environment:
      MAIRUI_MODE: ${MAIRUI_MODE:-replay}
      REALTIME_QUOTES_SOURCE: ${REALTIME_QUOTES_SOURCE:-off}
  ingest:
    environment:
      MAIRUI_MODE: ${MAIRUI_MODE:-replay}
      REALTIME_QUOTES_SOURCE: ${REALTIME_QUOTES_SOURCE:-off}
      DAILY_BARS_SOURCE: off
""")
    write(repo, cmd.DEV_COMPOSE.as_posix(), """services:
  api:
    environment:
      MAIRUI_MODE: ${MAIRUI_MODE:-replay}
  ingest:
    environment:
      MAIRUI_MODE: ${MAIRUI_MODE:-replay}
""")
    write(repo, "deploy/env/.env.example", "MAIRUI_MODE=replay\nDAILY_BARS_SOURCE=off\n")
    write(
        repo,
        ".github/workflows/ci.yml",
        """env:
  MAIRUI_MODE: replay
  DAILY_BARS_SOURCE: off
jobs:
  backend:
    env:
      MAIRUI_MODE: ${MAIRUI_MODE:-replay}
    steps:
      - run: echo test
        env:
          DAILY_BARS_SOURCE: ${DAILY_BARS_SOURCE:-off}
""",
    )
    write(
        repo,
        "src/backend/app/config.py",
        'from typing import Literal\n\nclass Settings:\n    daily_bars_source: Literal["off", "fake"] = "off"\n',
    )


def test_minimal_baseline_is_accepted(tmp_path: Path) -> None:
    baseline(tmp_path)
    assert cmd.check(tmp_path) == []


def test_mapping_live_is_rejected(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, "deploy/compose/docker-compose.yml", "services:\n  ingest:\n    environment:\n      MAIRUI_MODE: live\n")
    assert any("docker-compose.yml:ingest/MAIRUI_MODE" in error for error in cmd.check(tmp_path))


def test_mixed_case_spaced_keys_are_rejected(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, "deploy/compose/docker-compose.yml", "services:\n  ingest:\n    environment:\n      ' mairui_mode': live\n")
    assert any("docker-compose.yml:ingest/MAIRUI_MODE" in error for error in cmd.check(tmp_path))
    write(tmp_path, ".github/workflows/ci.yml", "env:\n  ' Daily_Bars_Source ': mairui\n")
    assert any(".github/workflows/ci.yml:env/DAILY_BARS_SOURCE" in error for error in cmd.check(tmp_path))


def test_list_live_interpolation_is_rejected(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, "deploy/compose/docker-compose.yml", "services:\n  ingest:\n    environment:\n      - MAIRUI_MODE=${MAIRUI_MODE:-live}\n")
    assert any("docker-compose.yml:ingest/MAIRUI_MODE" in error for error in cmd.check(tmp_path))


@pytest.mark.parametrize("service", ["api", "ingest"])
@pytest.mark.parametrize("mode", [None, "live", "replay"])
def test_dev_mode_requires_interpolated_replay_default(tmp_path: Path, service: str, mode: str | None) -> None:
    baseline(tmp_path)
    # #901 D2: the dev layer must not hard-code MAIRUI_MODE (a literal "replay" overrides .env); it must be ${MAIRUI_MODE:-replay}.
    # Wrong implementations caught: requiring the literal "replay" in dev, or accepting a missing setting.
    path = tmp_path / cmd.DEV_COMPOSE
    original = f"  {service}:\n    environment:\n      MAIRUI_MODE: ${{MAIRUI_MODE:-replay}}\n"
    replacement = "" if mode is None else original.replace("${MAIRUI_MODE:-replay}\n", f"{mode}\n")
    path.write_text(path.read_text(encoding="utf-8").replace(original, replacement), encoding="utf-8")
    assert any(f"docker-compose.dev.yml:{service}/MAIRUI_MODE" in error for error in cmd.check(tmp_path))


@pytest.mark.parametrize("service", ["api", "ingest"])
def test_dev_mode_accepts_interpolated_replay_default(tmp_path: Path, service: str) -> None:
    baseline(tmp_path)
    assert not any(f"docker-compose.dev.yml:{service}/MAIRUI_MODE" in error for error in cmd.check(tmp_path))


@pytest.mark.parametrize("service", ["api", "ingest"])
@pytest.mark.parametrize("key,default,value", [
    ("MAIRUI_MODE", "replay", None),
    ("MAIRUI_MODE", "replay", "${MAIRUI_MODE:-live}"),
    ("MAIRUI_MODE", "replay", "replay"),
    ("REALTIME_QUOTES_SOURCE", "off", None),
    ("REALTIME_QUOTES_SOURCE", "off", "${REALTIME_QUOTES_SOURCE:-mairui}"),
    ("REALTIME_QUOTES_SOURCE", "off", "off"),
])
def test_base_requires_interpolated_defaults(
    tmp_path: Path, service: str, key: str, default: str, value: str | None,
) -> None:
    baseline(tmp_path)
    # A presence-only check misses open defaults; a literal-only fallback prevents .env from controlling live.
    path = tmp_path / cmd.BASE_COMPOSE
    before, definition = path.read_text(encoding="utf-8").split(f"  {service}:\n", 1)
    original = f"      {key}: ${{{key}:-{default}}}\n"
    replacement = "" if value is None else f"      {key}: {value}\n"
    path.write_text(before + f"  {service}:\n" + definition.replace(original, replacement, 1), encoding="utf-8")
    assert any(f"docker-compose.yml:{service}/{key}" in error for error in cmd.check(tmp_path))


def _add_api_environment(repo: Path, entries: str) -> None:
    path = repo / cmd.BASE_COMPOSE
    marker = "  api:\n    environment:\n"
    path.write_text(path.read_text(encoding="utf-8").replace(marker, marker + entries, 1), encoding="utf-8")


def test_source_live_interpolation_is_rejected(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, "deploy/compose/docker-compose.yml", "services:\n  ingest:\n    environment:\n      DAILY_BARS_SOURCE: ${DAILY_BARS_SOURCE:-mairui}\n")
    errors = cmd.check(tmp_path)
    assert any("DAILY_BARS_SOURCE" in error for error in errors)


def test_env_live_is_rejected(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, "deploy/env/.env.example", "MAIRUI_MODE=live\n")
    errors = cmd.check(tmp_path)
    assert any(".env.example:MAIRUI_MODE" in error for error in errors)


def test_env_get_normalization_and_last_value(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(
        tmp_path,
        "deploy/env/.env.example",
        'MAIRUI_MODE="replay"\nMAIRUI_MODE= replay\n',
    )
    assert cmd.check(tmp_path) == []
    write(
        tmp_path, "deploy/env/.env.example", "MAIRUI_MODE=replay\nMAIRUI_MODE = live\n"
    )
    assert any(".env.example:MAIRUI_MODE" in error for error in cmd.check(tmp_path))


def test_env_any_unsafe_line_or_interpolation_is_rejected(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, "deploy/env/.env.example", "MAIRUI_MODE=live\nMAIRUI_MODE=replay\n")
    assert any(".env.example:MAIRUI_MODE" in error for error in cmd.check(tmp_path))
    write(tmp_path, "deploy/env/.env.example", "MAIRUI_MODE=${MAIRUI_MODE:-replay}\n")
    assert any(".env.example:MAIRUI_MODE" in error for error in cmd.check(tmp_path))


def test_env_comments_and_inline_comment_cannot_hide_live(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, "deploy/env/.env.example", "MAIRUI_MODE=live # replay\n")
    assert any(".env.example:MAIRUI_MODE" in error for error in cmd.check(tmp_path))
    write(
        tmp_path, "deploy/env/.env.example", "# MAIRUI_MODE=replay\nMAIRUI_MODE=live\n"
    )
    assert any(".env.example:MAIRUI_MODE" in error for error in cmd.check(tmp_path))


def test_workflow_comment_decoy_does_not_hide_live(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(
        tmp_path,
        ".github/workflows/ci.yml",
        "# MAIRUI_MODE: replay\nenv:\n  MAIRUI_MODE: live\n",
    )
    assert any(
        ".github/workflows/ci.yml:env/MAIRUI_MODE" in error
        for error in cmd.check(tmp_path)
    )


def test_workflow_mode_aliases_are_rejected_at_each_scope(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(
        tmp_path,
        ".github/workflows/ci.yml",
        """env:
  ' mairui_mode ': "live"
jobs:
  backend:
    env:
      mairui_mode: live
    steps:
      - env:
          'MAIRUI_MODE ': live
""",
    )
    errors = cmd.check(tmp_path)
    assert sum("MAIRUI_MODE" in error for error in errors) >= 3


def test_config_mairui_default_is_rejected(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(
        tmp_path,
        "src/backend/app/config.py",
        """from typing import Literal

class Settings:
    daily_bars_source: Literal["off", "mairui"] = "mairui"

# daily_bars_source: Literal["off", "mairui"] = "off"
DECOY = 'daily_bars_source: Literal["off", "mairui"] = "off"'
""",
    )
    assert any("config.py:daily_bars_source" in error for error in cmd.check(tmp_path))


def test_new_switch_live_is_rejected(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, "deploy/compose/docker-compose.yml", "services:\n  api:\n    environment:\n      MAIRUI_QUOTES_ENABLED: true\n")
    errors = cmd.check(tmp_path)
    assert any("services/api/MAIRUI_QUOTES_ENABLED：默认必须关闭" in error for error in errors)


def test_new_switch_off_is_accepted(tmp_path: Path) -> None:
    baseline(tmp_path)
    _add_api_environment(tmp_path, "      MAIRUI_QUOTES_ENABLED: ${MAIRUI_QUOTES_ENABLED:-off}\n      INTRADAY_QUOTES_ENABLED: false\n      PRICES_SOURCE: replay\n")
    assert cmd.check(tmp_path) == []


def test_non_switch_mairui_key_is_exempt(tmp_path: Path) -> None:
    baseline(tmp_path)
    _add_api_environment(tmp_path, "      MAIRUI_QUOTES_URL: https://example.invalid\n      MAIRUI_QUOTES_TIMEOUT_S: 30\n      MAIRUI_QUOTES_TOKEN_FILE: /run/secrets/token\n")
    assert cmd.check(tmp_path) == []


def test_env_example_open_switch_is_rejected(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, "deploy/env/.env.example", "MAIRUI_MODE=replay\nDAILY_BARS_SOURCE=off\nMAIRUI_QUOTES_ENABLED=true\n")
    assert any(".env.example:MAIRUI_QUOTES_ENABLED：默认必须关闭" in error for error in cmd.check(tmp_path))


def test_inherited_switch_values_are_rejected(tmp_path: Path) -> None:
    # 空值、无等号列表项、裸 $VAR、无默认值 ${VAR} 都会继承主机环境。
    for env in (
        "      MAIRUI_QUOTES_ENABLED:\n",
        "      MAIRUI_QUOTES_ENABLED: $MAIRUI_QUOTES_ENABLED\n",
        "      MAIRUI_QUOTES_ENABLED: ${MAIRUI_QUOTES_ENABLED}\n",
        "      MAIRUI_QUOTES_ENABLED: ${MAIRUI_QUOTES_ENABLED:-true}\n",
    ):
        baseline(tmp_path)
        write(tmp_path, "deploy/compose/docker-compose.yml", "services:\n  api:\n    environment:\n" + env)
        errors = cmd.check(tmp_path)
        assert any("services/api/MAIRUI_QUOTES_ENABLED：默认必须关闭" in error for error in errors), env
    baseline(tmp_path)
    write(tmp_path, "deploy/compose/docker-compose.yml", "services:\n  api:\n    environment:\n      - INTRADAY_QUOTES_ENABLED\n")
    errors = cmd.check(tmp_path)
    assert any("services/api/INTRADAY_QUOTES_ENABLED：默认必须关闭" in error for error in errors)


def test_empty_fallback_interpolation_is_accepted(tmp_path: Path) -> None:
    baseline(tmp_path)
    _add_api_environment(tmp_path, "      MAIRUI_QUOTES_ENABLED: ${MAIRUI_QUOTES_ENABLED:-}\n")
    assert cmd.check(tmp_path) == []


def test_workflow_job_mode_live_is_rejected(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(
        tmp_path,
        ".github/workflows/ci.yml",
        "jobs:\n  backend:\n    env:\n      MAIRUI_MODE: live\n",
    )
    assert any(".github/workflows/ci.yml:jobs/backend/env/MAIRUI_MODE" in error for error in cmd.check(tmp_path))


def test_workflow_step_source_mairui_is_rejected(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(
        tmp_path,
        ".github/workflows/ci.yml",
        "jobs:\n  backend:\n    steps:\n      - env:\n          DAILY_BARS_SOURCE: mairui\n",
    )
    assert any(
        ".github/workflows/ci.yml:jobs/backend/steps[0]/env/DAILY_BARS_SOURCE" in error
        for error in cmd.check(tmp_path)
    )


def test_workflow_top_level_mode_live_is_rejected(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, ".github/workflows/ci.yml", "env:\n  MAIRUI_MODE: live\n")
    assert any(".github/workflows/ci.yml:env/MAIRUI_MODE" in error for error in cmd.check(tmp_path))


def test_workflow_yaml_suffix_is_checked(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, ".github/workflows/extra.yaml", "env:\n  MAIRUI_MODE: live\n")
    assert any(".github/workflows/extra.yaml:env/MAIRUI_MODE" in error for error in cmd.check(tmp_path))


def test_compose_yaml_suffix_is_checked(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, "deploy/compose/extra.yaml", "services:\n  ingest:\n    environment:\n      MAIRUI_MODE: live\n")
    assert any("extra.yaml:ingest/MAIRUI_MODE" in error for error in cmd.check(tmp_path))


def test_workflow_unquoted_allowed_values_are_accepted(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(
        tmp_path,
        ".github/workflows/ci.yml",
        """env:
  MAIRUI_MODE: replay
  DAILY_BARS_SOURCE: off
""",
    )
    assert cmd.check(tmp_path) == []


def test_config_field_default_with_single_quotes_is_accepted(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(
        tmp_path,
        "src/backend/app/config.py",
        """from typing import Literal
from pydantic import Field

class Settings:
    daily_bars_source: Literal['off', 'mairui'] = Field(default='off')
""",
    )
    assert cmd.check(tmp_path) == []


@pytest.mark.parametrize("setting", ["export MAIRUI_MODE=live", "MAIRUI_MODE: live", "export REALTIME_QUOTES_SOURCE=mairui"])
def test_env_example_compose_assignment_forms(tmp_path: Path, setting: str) -> None:
    baseline(tmp_path)
    with (tmp_path / cmd.ENV_EXAMPLE).open("a") as example:
        example.write(setting + "\n")
    key = "REALTIME_QUOTES_SOURCE" if "SOURCE" in setting else "MAIRUI_MODE"
    assert any(f".env.example:{key}" in e for e in cmd.check(tmp_path))


def test_safe_env_example_comments(tmp_path: Path) -> None:
    baseline(tmp_path)
    write(tmp_path, str(cmd.ENV_EXAMPLE), "export MAIRUI_MODE='replay' # fixture\nREALTIME_QUOTES_SOURCE=off # fixture\n")
    assert cmd.check(tmp_path) == []
