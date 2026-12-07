"""The Playback journal is reachable only from the workers that need it.

Every Lambda in PipelinesServiceStack used to run under a single FGAC category
role, ``pipelines``. Because IAM grants attach to a function's ROLE, not to the
function, ``journal_bucket.grant_write(writer_fn)`` and
``grant_read(replay_fn)`` both landed on that shared role — so all seven
Lambdas holding it carried journal read AND write, including the
``pipelines_search_indexer``, the ``execution_stream_dispatcher``, and the
public API Lambda. The journal is the authoritative event archive
 and the source the rebuild tools replay from.

Each Playback worker now has its own FGAC identity. These tests pin the
property that matters and would not survive a regression to the shared role:
exactly one identity can write the journal, exactly one can read it, and the
shared role cannot touch it at all.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from constants import OpenSearch as OsConst
from stacks.core_stack import CoreStack, CoreStackProps
from stacks.pipelines_service_stack import PipelinesServiceStack, PipelinesServiceStackProps

# The journal bucket is imported by deterministic NAME, so its ARN appears in
# policy documents as a literal — no SSM indirection to unwrap.
JOURNAL = "playback-journal"

# Imported roles are referenced through the SSM parameter that carries their
# ARN. CloudFormation strips the separators from the parameter path when it
# builds the Ref, so `/mlake/dev/opensearch/roles/pipelines-role-arn` becomes
# `...mlakedevopensearchrolespipelinesrolearn...`.
SHARED_ROLE = "opensearchrolespipelinesrolearn"


def _role_ref(category: str) -> str:
    return "opensearchroles" + category.replace("-", "") + "rolearn"


WRITER_ROLE = _role_ref(OsConst.CATEGORY_PIPELINES_PLAYBACK_WRITER)
REPLAY_ROLE = _role_ref(OsConst.CATEGORY_PIPELINES_PLAYBACK_REPLAY)
REBUILD_ROLE = _role_ref(OsConst.CATEGORY_PIPELINES_PLAYBACK_REBUILD)
COVERAGE_ROLE = _role_ref(OsConst.CATEGORY_PIPELINES_PLAYBACK_COVERAGE)
ARCHIVER_ROLE = _role_ref(OsConst.CATEGORY_PIPELINES_EXECUTION_ARCHIVER)


@pytest.fixture(scope="module")
def template() -> Template:
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    CoreStack(
        app,
        "Core-dev",
        props=CoreStackProps(environment="dev", resource_prefix="mlake"),
        env=env,
    )
    stack = PipelinesServiceStack(
        app,
        "Pipelines-dev",
        props=PipelinesServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
        ),
        env=env,
    )
    return Template.from_stack(stack)


def _roles_with(template: Template, predicate) -> set[str]:
    """Every imported-role reference whose policy has a matching statement.

    Returns the SSM-derived role reference fragments, so a test can say
    "only the writer role" without knowing CloudFormation logical IDs.
    """
    found: set[str] = set()
    for resource in template.find_resources("AWS::IAM::Policy").values():
        roles = json.dumps(resource["Properties"].get("Roles", []))
        for statement in resource["Properties"]["PolicyDocument"]["Statement"]:
            actions = statement.get("Action", [])
            actions = [actions] if isinstance(actions, str) else actions
            resources = json.dumps(statement.get("Resource", ""))
            if predicate(statement, actions, resources):
                for fragment in (
                    SHARED_ROLE,
                    WRITER_ROLE,
                    REPLAY_ROLE,
                    REBUILD_ROLE,
                    COVERAGE_ROLE,
                    ARCHIVER_ROLE,
                ):
                    if fragment in roles:
                        found.add(fragment)
    return found


class TestJournalReachability:
    def test_only_the_writer_can_write_the_journal(self, template: Template) -> None:
        writers = _roles_with(
            template,
            lambda st, actions, res: (
                JOURNAL in res
                and any(a in ("s3:PutObject", "s3:PutObjectAcl", "s3:Abort*") for a in actions)
            ),
        )
        assert writers == {WRITER_ROLE}, (
            "journal write must be held by the playback-writer identity alone; "
            f"found {sorted(writers)}"
        )

    def test_only_the_replay_tool_can_read_the_journal(self, template: Template) -> None:
        readers = _roles_with(
            template,
            lambda st, actions, res: (
                JOURNAL in res
                and any(a in ("s3:GetObject", "s3:GetObject*", "s3:List*") for a in actions)
            ),
        )
        assert readers == {REPLAY_ROLE}, (
            f"journal read must be held by the §10.2 replay identity alone; found {sorted(readers)}"
        )

    def test_the_shared_role_cannot_touch_the_journal(self, template: Template) -> None:
        """The regression that mattered: the indexer, dispatcher and API Lambda
        all run on the shared role."""
        touching = _roles_with(template, lambda st, actions, res: JOURNAL in res)
        assert SHARED_ROLE not in touching, (
            "the shared pipelines role has a statement on the journal bucket — "
            "the indexer, stream dispatcher and public API Lambda run on it"
        )

    def test_journal_kms_grants_follow_the_journal(self, template: Template) -> None:
        """A KMS grant is as good as bucket access: the journal is SSE-KMS, so a
        role holding the key condition is one grant away from the data."""
        holders = _roles_with(
            template,
            lambda st, actions, res: str(st.get("Sid", "")).startswith("KMSForPlaybackJournal"),
        )
        assert holders == {WRITER_ROLE, REPLAY_ROLE}, sorted(holders)

    def test_nothing_holds_both_read_and_write(self, template: Template) -> None:
        writers = _roles_with(
            template,
            lambda st, actions, res: JOURNAL in res and "s3:PutObject" in actions,
        )
        readers = _roles_with(
            template,
            lambda st, actions, res: (
                JOURNAL in res and any(a.startswith("s3:GetObject") for a in actions)
            ),
        )
        assert not (writers & readers), f"both read and write: {sorted(writers & readers)}"


class TestWorkerIdentities:
    @pytest.mark.parametrize(
        ("function_name", "expected_role"),
        [
            ("mlake-dev-pipeline-playback-event-writer", WRITER_ROLE),
            ("mlake-dev-pipeline-playback-journal-replay", REPLAY_ROLE),
            ("mlake-dev-pipeline-playback-state-rebuild", REBUILD_ROLE),
            ("mlake-dev-pipeline-playback-coverage", COVERAGE_ROLE),
            ("mlake-dev-pipeline-execution-archiver", ARCHIVER_ROLE),
        ],
    )
    def test_each_worker_runs_under_its_own_identity(
        self, template: Template, function_name: str, expected_role: str
    ) -> None:
        matches = [
            fn
            for fn in template.find_resources("AWS::Lambda::Function").values()
            if fn["Properties"].get("FunctionName") == function_name
        ]
        assert len(matches) == 1, f"expected exactly one {function_name}"
        role = json.dumps(matches[0]["Properties"]["Role"])
        assert expected_role in role, f"{function_name} is not on {expected_role}: {role[:200]}"
        assert SHARED_ROLE not in role, f"{function_name} is still on the shared pipelines role"

    def test_the_four_identities_are_distinct(self, template: Template) -> None:
        roles = {
            json.dumps(fn["Properties"]["Role"])
            for fn in template.find_resources("AWS::Lambda::Function").values()
            if str(fn["Properties"].get("FunctionName", "")).startswith(
                "mlake-dev-pipeline-playback-"
            )
        }
        assert len(roles) == 4, f"expected 4 distinct playback roles, got {len(roles)}"


class TestColdTierReachability:
    """``ColdTierTable.grant_writer`` is documented as confining one writer to one
    namespace. That guarantee is a property of the ROLE, not of the Lambda, so it
    only holds while the archiver has an identity of its own.
    """

    COLD_ACTIONS = (
        "s3tables:PutTableData",
        "s3tables:UpdateTableMetadataLocation",
        "glue:UpdateTable",
    )

    def test_only_the_archiver_holds_cold_tier_write(self, template: Template) -> None:
        holders = _roles_with(
            template,
            lambda st, actions, res: any(a in self.COLD_ACTIONS for a in actions),
        )
        assert holders == {ARCHIVER_ROLE}, (
            "Iceberg write on the executions table must be held by the archiver "
            f"identity alone; found {sorted(holders)}"
        )

    def test_the_shared_role_cannot_write_the_cold_tier(self, template: Template) -> None:
        """The regression that mattered: the indexer, the stream dispatcher and
        the public Pipelines API Lambda all run on the shared role."""
        holders = _roles_with(
            template,
            lambda st, actions, res: any(a in self.COLD_ACTIONS for a in actions),
        )
        assert SHARED_ROLE not in holders
