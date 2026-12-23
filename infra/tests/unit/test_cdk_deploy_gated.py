"""The gated deploy wrapper's exit-status and gate-invocation contract.

The bug this pins down happened twice, nine days apart, in the same shape: a
single stack failure makes ``cdk deploy`` abandon the stacks still queued behind
it and report only the failure, so three stacks were never attempted and nothing
said so (twice, the second time through a deploy path that bypassed the
gate).

So the property that matters is not "the gate exists" — it did — but **the gate
runs even when the deploy fails**, because an aborted deploy is precisely the case
it reports. A wrapper that bailed on a failing deploy would be disabled exactly
when it was needed, which is what ``set -e`` would have done here and why the real
script deliberately does not use it.

The second property is that a failing deploy keeps its OWN exit code. Otherwise
the gate's status masks the real failure and the caller is told the wrong thing
went wrong.

These drive the shell script as a subprocess with a fake ``cdk`` and a fake gate,
so nothing here touches AWS or CloudFormation.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_WRAPPER = _REPO_ROOT / "scripts" / "cdk-deploy-gated.sh"

#: The fake gate records the arguments it was handed and exits with a code the
#: test chooses, which is what lets us assert it ran at all.
_FAKE_GATE = """\
import json, os, sys
from pathlib import Path
Path(os.environ["GATE_MARKER"]).write_text(json.dumps(sys.argv[1:]))
sys.exit(int(os.environ.get("GATE_EXIT", "0")))
"""

_FAKE_CDK = """\
#!/usr/bin/env bash
echo "fake cdk called with: $*"
exit "${CDK_EXIT:-0}"
"""


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    """A minimal fake repo root: cdk.json, the real wrapper, a fake gate."""
    (tmp_path / "cdk.json").write_text("{}")
    scripts = tmp_path / "scripts"
    scripts.mkdir()

    shutil.copy2(_WRAPPER, scripts / "cdk-deploy-gated.sh")
    (scripts / "check-deploy-completeness.py").write_text(_FAKE_GATE)

    fake_cdk = tmp_path / "fake-cdk"
    fake_cdk.write_text(_FAKE_CDK)
    fake_cdk.chmod(0o755)
    return tmp_path


def _run(
    sandbox: Path,
    *args: str,
    cdk_exit: int = 0,
    gate_exit: int = 0,
    **extra_env: str,
) -> tuple[subprocess.CompletedProcess, Path]:
    marker = sandbox / "gate-argv.json"
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(sandbox),
        # Pinned so the wrapper never shells out to `aws configure get region`.
        "AWS_REGION": "us-east-1",
        "CDK_BIN": str(sandbox / "fake-cdk"),
        "CDK_EXIT": str(cdk_exit),
        "GATE_EXIT": str(gate_exit),
        "GATE_MARKER": str(marker),
        **extra_env,
    }
    proc = subprocess.run(
        ["./scripts/cdk-deploy-gated.sh", *args],
        cwd=sandbox,
        env=env,
        capture_output=True,
        text=True,
    )
    return proc, marker


class TestTheGateAlwaysRuns:
    """The regression itself: a failing deploy must not skip the gate."""

    def test_gate_runs_when_the_deploy_fails(self, sandbox):
        proc, marker = _run(sandbox, "--all", cdk_exit=1)
        assert marker.exists(), (
            "the completeness gate did not run after a failed deploy — this is the "
            f"original bug. stdout={proc.stdout!r} stderr={proc.stderr!r}"
        )

    def test_gate_runs_when_the_deploy_succeeds(self, sandbox):
        _proc, marker = _run(sandbox, "--all", cdk_exit=0)
        assert marker.exists()

    def test_it_says_why_it_is_still_checking(self, sandbox):
        """A reader of failing CI output should not think the check is noise."""
        proc, _marker = _run(sandbox, "--all", cdk_exit=1)
        assert "completeness gate anyway" in proc.stderr


class TestExitStatus:
    def test_clean_deploy_and_clean_gate_passes(self, sandbox):
        proc, _ = _run(sandbox, "--all", cdk_exit=0, gate_exit=0)
        assert proc.returncode == 0

    def test_a_failing_gate_fails_an_otherwise_successful_deploy(self, sandbox):
        """CloudFormation reporting success is not the same as the deploy being complete."""
        proc, _ = _run(sandbox, "--all", cdk_exit=0, gate_exit=1)
        assert proc.returncode == 1

    def test_a_failing_deploy_keeps_its_own_status(self, sandbox):
        """The deploy's code must survive, or the caller is told the wrong thing broke."""
        proc, _ = _run(sandbox, "--all", cdk_exit=2, gate_exit=1)
        assert proc.returncode == 2

    def test_a_failing_deploy_fails_even_when_the_gate_is_happy(self, sandbox):
        proc, _ = _run(sandbox, "--all", cdk_exit=1, gate_exit=0)
        assert proc.returncode == 1


class TestProfileIsReusedForTheGate:
    """The gate must query the same account the deploy targeted."""

    def test_space_separated_profile_is_forwarded(self, sandbox):
        _proc, marker = _run(sandbox, "--all", "--profile", "dev-profile")
        argv = json.loads(marker.read_text())
        assert "--profile" in argv
        assert argv[argv.index("--profile") + 1] == "dev-profile"

    def test_equals_form_profile_is_forwarded(self, sandbox):
        _proc, marker = _run(sandbox, "--all", "--profile=other-profile")
        argv = json.loads(marker.read_text())
        assert argv[argv.index("--profile") + 1] == "other-profile"

    def test_no_profile_means_no_profile_flag(self, sandbox):
        """Absent a profile the gate should use ambient credentials, not a guess."""
        _proc, marker = _run(sandbox, "--all")
        assert "--profile" not in json.loads(marker.read_text())

    def test_region_is_resolved_for_the_gate(self, sandbox):
        """The gate refuses to guess a region, so the wrapper must supply one."""
        _proc, marker = _run(sandbox, "--all")
        argv = json.loads(marker.read_text())
        assert argv[argv.index("--region") + 1] == "us-east-1"

    def test_prefix_is_forwarded_when_set(self, sandbox):
        _proc, marker = _run(sandbox, "--all", DEPLOY_GATE_PREFIX="ml2-dev")
        argv = json.loads(marker.read_text())
        assert argv[argv.index("--prefix") + 1] == "ml2-dev"


class TestGuardRails:
    def test_refuses_to_run_outside_the_cdk_app_root(self, sandbox):
        """Without the cloud assembly the gate cannot compare anything."""
        (sandbox / "cdk.json").unlink()
        proc, marker = _run(sandbox, "--all")
        assert proc.returncode == 2
        assert not marker.exists(), "should not deploy or check from the wrong directory"
        assert "repo root" in proc.stderr

    def test_refuses_when_the_gate_is_missing(self, sandbox):
        """Silently deploying without the gate is the failure mode being fixed."""
        (sandbox / "scripts" / "check-deploy-completeness.py").unlink()
        proc, _ = _run(sandbox, "--all")
        assert proc.returncode == 2
        assert "completeness gate not found" in proc.stderr

    def test_cdk_arguments_are_passed_through_untouched(self, sandbox):
        proc, _ = _run(sandbox, "--all", "--concurrency", "3", "--require-approval", "never")
        assert "deploy --all --concurrency 3 --require-approval never" in proc.stdout


def test_the_checker_reads_each_stacks_own_region(tmp_path):
    """EdgeStack is pinned to us-east-1; looked up in the gate's region it read as "not
    deployed" after a clean deploy (test deployment, 2026-11-22)."""
    import importlib.util
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "scripts" / "check-deploy-completeness.py"
    spec = importlib.util.spec_from_file_location("_completeness", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "artifacts": {
                    "a": {
                        "type": "aws:cloudformation:stack",
                        "environment": "aws://1/eu-west-1",
                        "properties": {"stackName": "m2-dev-Core"},
                    },
                    "b": {
                        "type": "aws:cloudformation:stack",
                        "environment": "aws://1/us-east-1",
                        "properties": {"stackName": "m2-dev-Edge"},
                    },
                    "c": {
                        "type": "aws:cloudformation:stack",
                        "environment": "aws://unknown-account/unknown-region",
                        "properties": {"stackName": "m2-dev-Agnostic"},
                    },
                    "d": {"type": "cdk:asset-manifest"},
                }
            }
        )
    )
    assert module.stack_regions(manifest) == {
        "m2-dev-Core": "eu-west-1",
        "m2-dev-Edge": "us-east-1",
        "m2-dev-Agnostic": None,
    }
    assert module.synthesized_stacks(manifest) == [
        "m2-dev-Agnostic",
        "m2-dev-Core",
        "m2-dev-Edge",
    ]


def _load_checker():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "scripts" / "check-deploy-completeness.py"
    spec = importlib.util.spec_from_file_location("_completeness", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_checker_reads_the_synthesized_accounts(tmp_path):
    import json

    module = _load_checker()
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "artifacts": {
                    "a": {
                        "type": "aws:cloudformation:stack",
                        "environment": "aws://111111111111/eu-west-1",
                    },
                    "b": {
                        "type": "aws:cloudformation:stack",
                        "environment": "aws://111111111111/us-east-1",
                    },
                    "c": {
                        "type": "aws:cloudformation:stack",
                        "environment": "aws://unknown-account/unknown-region",
                    },
                }
            }
        )
    )
    assert module.synthesized_accounts(manifest) == {"111111111111"}


def test_wrong_account_is_refused_not_reported_as_undeployed():
    """A make target that dropped the profile read another account and reported all
    49 stacks "NOT DEPLOYED AT ALL" after a clean deploy. It must say wrong account."""
    module = _load_checker()
    message = module.account_mismatch({"111111111111"}, "222222222222")
    assert message is not None
    assert "wrong account" in message
    assert "222222222222" in message and "111111111111" in message
    assert "NOT DEPLOYED" not in message


def test_matching_or_unknown_account_is_not_refused():
    module = _load_checker()
    assert module.account_mismatch({"111111111111"}, "111111111111") is None
    # Environment-agnostic synth: no account to compare, so the check proceeds.
    assert module.account_mismatch(set(), "222222222222") is None


# --- Freshness: a partial `cdk deploy --all` -----------------------------------------
# A stack left over from an EARLIER deploy is COMPLETE and present, so presence and
# status alone pass a deploy that never reached it. The gate also needs the stack to have
# been written by THIS deploy: updated inside the window, or (cdk skips a stack whose
# template has not changed) still carrying the synthesized template.

from datetime import UTC, datetime, timedelta  # noqa: E402

_SINCE = datetime(2026, 12, 22, 1, 0, tzinfo=UTC)


def _stack(status="UPDATE_COMPLETE", minutes=5):
    """A DescribeStacks-shaped stack updated ``minutes`` after (negative: before) _SINCE."""
    return {"StackStatus": status, "LastUpdatedTime": _SINCE + timedelta(minutes=minutes)}


def _never_same(_name):
    return False


def test_a_stack_updated_in_this_deploy_window_passes():
    module = _load_checker()
    verdict = module.evaluate(["s"], {"s": _stack(minutes=5)}, _SINCE, _never_same)
    assert verdict.ok
    assert (verdict.missing, verdict.unhealthy, verdict.stale) == ([], [], [])


def test_a_complete_stack_from_an_earlier_deploy_fails():
    module = _load_checker()
    verdict = module.evaluate(["s"], {"s": _stack(minutes=-90)}, _SINCE, _never_same)
    assert not verdict.ok
    assert [name for name, _ in verdict.stale] == ["s"]


def test_an_unchanged_stack_that_cdk_skipped_passes():
    """cdk deploys nothing for a stack whose template is unchanged, so its timestamp stays
    old. The deployed template matching the synthesized one is the proof it is current."""
    module = _load_checker()
    verdict = module.evaluate(["s"], {"s": _stack(minutes=-90)}, _SINCE, lambda n: n == "s")
    assert verdict.ok


def test_a_missing_stack_fails():
    module = _load_checker()
    verdict = module.evaluate(["s", "t"], {"s": _stack()}, _SINCE, _never_same)
    assert not verdict.ok
    assert verdict.missing == ["t"]


def test_an_unhealthy_stack_fails_whatever_its_age():
    module = _load_checker()
    verdict = module.evaluate(
        ["s"], {"s": _stack("ROLLBACK_COMPLETE", minutes=5)}, _SINCE, _never_same
    )
    assert verdict.unhealthy == [("s", "ROLLBACK_COMPLETE")]


def test_without_a_window_freshness_is_not_checked():
    """`make deploy-completeness-check` runs outside a deploy and has no window."""
    module = _load_checker()
    verdict = module.evaluate(["s"], {"s": _stack(minutes=-9000)}, None, _never_same)
    assert verdict.ok


def test_a_new_stack_uses_its_creation_time():
    """A stack never updated since creation has no LastUpdatedTime."""
    module = _load_checker()
    created = {"StackStatus": "CREATE_COMPLETE", "CreationTime": _SINCE + timedelta(minutes=2)}
    assert module.evaluate(["s"], {"s": created}, _SINCE, _never_same).ok


def test_deployed_stacks_keeps_status_and_times():
    module = _load_checker()
    page = {
        "Stacks": [
            {"StackName": "s", **_stack(minutes=1), "CreationTime": _SINCE},
            {"StackName": "t", "StackStatus": "CREATE_COMPLETE", "CreationTime": _SINCE},
        ]
    }

    class _Client:
        def get_paginator(self, name):
            assert name == "describe_stacks"
            return type("P", (), {"paginate": lambda self: iter([page])})()

    session = type("S", (), {"client": lambda self, svc: _Client()})()
    stacks = module.deployed_stacks(session)
    assert stacks["s"]["StackStatus"] == "UPDATE_COMPLETE"
    assert module.last_written(stacks["s"]) == _SINCE + timedelta(minutes=1)
    assert module.last_written(stacks["t"]) == _SINCE


def test_same_template_compares_parsed_json(tmp_path):
    module = _load_checker()
    (tmp_path / "s.template.json").write_text(json.dumps({"Resources": {"A": {"Type": "X"}}}))

    class _Cfn:
        def __init__(self, body):
            self.body = body

        def get_template(self, StackName, TemplateStage):
            assert TemplateStage == "Original"
            return {"TemplateBody": self.body}

    path = tmp_path / "s.template.json"
    assert module.same_template(_Cfn({"Resources": {"A": {"Type": "X"}}}), "s", path)
    assert module.same_template(_Cfn('{"Resources": {"A": {"Type": "X"}}}'), "s", path)
    assert not module.same_template(_Cfn({"Resources": {"A": {"Type": "Y"}}}), "s", path)


def test_same_template_ignores_non_ascii_that_cloudformation_stored_as_question_marks(tmp_path):
    """CloudFormation returns a stored template with each non-ASCII character as '?'."""
    module = _load_checker()
    path = tmp_path / "s.template.json"
    path.write_text(
        json.dumps({"Description": "Auth \u2014 users", "Resources": {}}, ensure_ascii=False),
        encoding="utf-8",
    )

    class _Cfn:
        def __init__(self, body):
            self.body = body

        def get_template(self, StackName, TemplateStage):
            return {"TemplateBody": self.body}

    assert module.same_template(_Cfn('{"Description": "Auth ? users", "Resources": {}}'), "s", path)
    assert module.same_template(
        _Cfn({"Description": "Auth \u2014 users", "Resources": {}}), "s", path
    )
    assert not module.same_template(
        _Cfn('{"Description": "Auth - users", "Resources": {}}'), "s", path
    )


def test_the_wrapper_passes_the_deploy_start_time(sandbox):
    before = datetime.now(UTC).replace(microsecond=0)
    _proc, marker = _run(sandbox, "--all")
    argv = json.loads(marker.read_text())
    since = datetime.fromisoformat(argv[argv.index("--since") + 1])
    assert before - timedelta(seconds=5) <= since <= datetime.now(UTC)
