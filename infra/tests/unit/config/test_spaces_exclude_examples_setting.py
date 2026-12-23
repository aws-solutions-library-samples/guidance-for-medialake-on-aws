"""``deployment.spaces_exclude_examples``: leave the example Spaces out of a build.

The sync step drops a Space whose manifest has ``"example": true`` when it is told to. The
setting travels: deploy-config.yaml or ``config/environments/<env>/config.json`` ->
``DeploymentSection`` -> ``infra/app.py`` -> ``space_sync.sync_spaces`` -> the sync script.
The CDK context key ``spaces_exclude_examples`` (``cdk synth -c ...``) overrides the setting.
Absent everywhere, examples are left out (fail safe).
"""

from __future__ import annotations

import ast
import json
import shutil
import types
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

import space_sync
from config.config_manager import ConfigManager
from config.defaults import DEPLOYMENT_DEFAULTS
from config.models.merged_models import DeploymentSection
from constants import DeployConfig
from repo_paths import REPO_ROOT
from tests.test_space_sync_before_ui_asset import MANIFEST, _make_repo
from tests.unit.config.test_config_manager import create_deploy_config

INFRA = REPO_ROOT / "infra"
APP_PY = INFRA / "app.py"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def _deployment(**overrides):
    return DeploymentSection(resource_prefix="ml", environment="dev", **overrides)


def _write_deploy_config(tmp_path: Path, env_name: str, **env_extra) -> Path:
    data = create_deploy_config(env_name)
    data["environments"][env_name].update(env_extra)
    path = tmp_path / "my-deploy-config.yaml"
    path.write_text(yaml.dump(data), encoding="utf-8")
    return path


def _merged_setting(project: Path, env_name: str, monkeypatch, deploy_path: Path) -> bool:
    monkeypatch.setenv(DeployConfig.PATH_ENV, str(deploy_path))
    return ConfigManager(project).get_config(env_name).deployment.spaces_exclude_examples


# ----------------------------------------------------------------------------- the model


def test_the_model_and_the_code_defaults_leave_examples_out():
    assert DEPLOYMENT_DEFAULTS["spaces_exclude_examples"] is True
    assert _deployment().spaces_exclude_examples is True


@pytest.mark.parametrize("value", [True, False])
def test_the_model_takes_a_boolean(value):
    assert _deployment(spaces_exclude_examples=value).spaces_exclude_examples is value


def test_the_model_rejects_a_word_that_is_not_a_boolean():
    with pytest.raises(ValidationError):
        _deployment(spaces_exclude_examples="banana")


# ------------------------------------------------------------ the committed environments


def _committed(env: str) -> dict:
    return json.loads((INFRA / "config/environments" / env / "config.json").read_text())


@pytest.mark.parametrize("env", ["prod", "euw"])
def test_production_configuration_files_leave_examples_out(env):
    assert _committed(env)["deployment"]["spaces_exclude_examples"] is True


def test_the_dev_configuration_file_includes_examples():
    assert _committed("dev")["deployment"]["spaces_exclude_examples"] is False


@pytest.mark.parametrize(("env", "expected"), [("dev", False), ("prod", True), ("euw", True)])
def test_the_committed_files_reach_the_merged_configuration(env, expected, tmp_path, monkeypatch):
    deploy = _write_deploy_config(tmp_path, env)
    assert _merged_setting(INFRA, env, monkeypatch, deploy) is expected


# ------------------------------------------------------------------- deploy-config.yaml


def test_a_name_with_no_committed_file_and_no_setting_leaves_examples_out(tmp_path, monkeypatch):
    deploy = _write_deploy_config(tmp_path, "qa")
    assert _merged_setting(tmp_path, "qa", monkeypatch, deploy) is True


@pytest.mark.parametrize("value", [True, False])
def test_the_yaml_config_overrides_block_sets_it(value, tmp_path, monkeypatch):
    deploy = _write_deploy_config(
        tmp_path, "qa", config_overrides={"deployment": {"spaces_exclude_examples": value}}
    )
    assert _merged_setting(tmp_path, "qa", monkeypatch, deploy) is value


def test_the_yaml_beats_the_committed_file(tmp_path, monkeypatch):
    deploy = _write_deploy_config(
        tmp_path, "prod", config_overrides={"deployment": {"spaces_exclude_examples": False}}
    )
    assert _merged_setting(INFRA, "prod", monkeypatch, deploy) is False


# --------------------------------------------------------------- the context key and app.py


@pytest.mark.parametrize(
    ("context", "setting", "expected"),
    [
        (None, True, True),
        (None, False, False),
        (None, None, True),  # no configuration at all: fail safe
        ("true", False, True),
        ("1", False, True),
        ("YES", False, True),
        (True, False, True),
        ("false", True, False),
        ("  false  ", True, False),  # spaces around the value
        ("  TRUE ", False, True),
        ("0", True, False),
        ("no", True, False),
        (False, True, False),
        ("banana", False, True),  # unreadable: fail safe
    ],
)
def test_the_context_key_wins_over_the_setting(context, setting, expected):
    assert space_sync.spaces_exclude_examples(context, setting) is expected


def _app_py_exclude_expression():
    """The ``exclude_examples=`` argument of the one ``sync_spaces(...)`` call in app.py."""
    tree = ast.parse(APP_PY.read_text(encoding="utf-8"))
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "sync_spaces"
    ]
    assert len(calls) == 1
    (keyword,) = [k for k in calls[0].keywords if k.arg == "exclude_examples"]
    return keyword.value


def _run_app_py_expression(context_value, setting):
    """Evaluate app.py's own expression with a fake app and a fake merged configuration."""
    expression = ast.Expression(_app_py_exclude_expression())
    ast.fix_missing_locations(expression)
    app = types.SimpleNamespace(
        node=types.SimpleNamespace(
            try_get_context=lambda key: context_value if key == KEY else 1 / 0
        )
    )
    config = (
        None
        if setting == "no-config"
        else types.SimpleNamespace(
            deployment=types.SimpleNamespace(spaces_exclude_examples=setting)
        )
    )
    scope = {
        "spaces_exclude_examples": space_sync.spaces_exclude_examples,
        "app": app,
        "config": config,
    }
    return eval(compile(expression, "app.py", "eval"), scope)  # noqa: S307 - our own source line


KEY = "spaces_exclude_examples"


def test_app_py_call_has_the_right_shape():
    call = _app_py_exclude_expression()
    assert isinstance(call, ast.Call) and call.func.id == "spaces_exclude_examples"
    context_arg, setting_arg = call.args
    assert ast.unparse(context_arg) == "app.node.try_get_context('spaces_exclude_examples')"
    assert (
        ast.unparse(setting_arg) == "config.deployment.spaces_exclude_examples if config else None"
    )
    assert not any(isinstance(n, (ast.UnaryOp, ast.BoolOp)) for n in ast.walk(call))


@pytest.mark.parametrize(
    ("context", "setting", "expected"),
    [
        (None, True, True),
        (None, False, False),  # a negated or constant call gives the other answer
        (None, "no-config", True),
        ("true", False, True),
        ("false", True, False),  # swapped arguments give the other answer
        (" false ", True, False),
        (None, None, True),
    ],
)
def test_app_py_expression_gives_the_resolved_answer(context, setting, expected):
    assert _run_app_py_expression(context, setting) is expected


# ----------------------------------------------------------- the whole chain, end to end


@needs_node
@pytest.mark.parametrize(
    ("env", "env_extra", "context", "example_present"),
    [
        ("prod", {}, None, False),
        ("dev", {}, None, True),
        ("qa", {}, None, False),
        (
            "qa",
            {"config_overrides": {"deployment": {"spaces_exclude_examples": False}}},
            None,
            True,
        ),
        (
            "qa",
            {"config_overrides": {"deployment": {"spaces_exclude_examples": True}}},
            None,
            False,
        ),
        ("dev", {}, "true", False),
        ("prod", {}, "false", True),
    ],
)
def test_a_value_reaches_the_sync_and_the_build_output(
    env, env_extra, context, example_present, tmp_path, monkeypatch
):
    deploy = _write_deploy_config(tmp_path, env, **env_extra)
    monkeypatch.setenv(DeployConfig.PATH_ENV, str(deploy))
    config = ConfigManager(INFRA).get_config(env)
    ui = _make_repo(tmp_path / "repo", extra={"sample": {**MANIFEST, "example": True}})
    space_sync.sync_spaces(
        str(ui),
        exclude_examples=space_sync.spaces_exclude_examples(
            context, config.deployment.spaces_exclude_examples
        ),
    )
    built = sorted(p.name for p in (ui / "src" / "spaces").iterdir())
    assert built == (["demo", "sample"] if example_present else ["demo"])
