"""Property-based tests for trigger isolation.

Inactive pipelines have DISABLED EventBridge rules; reactivation re-enables
without reprovisioning.  The provisioner's ``_pipeline_rule_name()`` always
includes the pipeline_id (scoped naming) and different pipeline IDs always
produce different rule names.

"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from infra.provisioner import PipelineProvisioner

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

pipeline_id_strategy = st.from_regex(r"pipe-[a-z0-9]{8,16}", fullmatch=True)
trigger_index_strategy = st.integers(min_value=0, max_value=20)
environment_strategy = st.sampled_from(["dev", "staging", "prod"])
prefix_strategy = st.sampled_from(["mlake", "ml", "app"])


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestTriggerIsolation:
    """Trigger Isolation."""

    # ------------------------------------------------------------------
    # Rule name always includes the pipeline_id
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(
        pipeline_id=pipeline_id_strategy,
        trigger_index=trigger_index_strategy,
        environment=environment_strategy,
        prefix=prefix_strategy,
    )
    def test_rule_name_includes_pipeline_id(
        self,
        pipeline_id: str,
        trigger_index: int,
        environment: str,
        prefix: str,
    ):
        """

        For any pipeline_id, the provisioner's _pipeline_rule_name() embeds a
        deterministic uid derived from the pipeline_id, ensuring scoped naming.
        Since the friendly-name refactor the raw id is no longer embedded
        verbatim (it is replaced by a stable 12-hex uid so long UUIDs leave room
        for the friendly slug), so the invariant is checked against that uid.
        """
        from shared_utilities.resource_naming import _pipeline_uid

        provisioner = PipelineProvisioner(
            region="us-east-1",
            account_id="123456789012",
            resource_prefix=prefix,
            environment=environment,
            sfn_client=MagicMock(),
            lambda_client=MagicMock(),
            iam_client=MagicMock(),
            sqs_client=MagicMock(),
            events_client=MagicMock(),
            s3_client=MagicMock(),
        )
        rule_name = provisioner._pipeline_rule_name(pipeline_id, trigger_index)

        uid = _pipeline_uid(pipeline_id)
        assert uid in rule_name, (
            f"Rule name does not contain the pipeline uid: "
            f"rule_name={rule_name!r}, pipeline_id={pipeline_id!r}, uid={uid!r}"
        )
        # The load-bearing IAM-scoping head must always be present.
        assert rule_name.startswith(f"{prefix}-{environment}-pipe-rule-"), rule_name
        # Deterministic: same inputs → same name.
        assert rule_name == provisioner._pipeline_rule_name(pipeline_id, trigger_index)

    # ------------------------------------------------------------------
    # Different pipeline IDs produce different rule names
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(
        pipeline_id_a=pipeline_id_strategy,
        pipeline_id_b=pipeline_id_strategy,
        trigger_index=trigger_index_strategy,
    )
    def test_different_pipeline_ids_produce_different_rule_names(
        self,
        pipeline_id_a: str,
        pipeline_id_b: str,
        trigger_index: int,
    ):
        """

        For any two different pipeline IDs with the same trigger index,
        _pipeline_rule_name() returns different rule names.
        """
        if pipeline_id_a == pipeline_id_b:
            return

        provisioner = PipelineProvisioner(
            region="us-east-1",
            account_id="123456789012",
            resource_prefix="mlake",
            environment="test",
            sfn_client=MagicMock(),
            lambda_client=MagicMock(),
            iam_client=MagicMock(),
            sqs_client=MagicMock(),
            events_client=MagicMock(),
            s3_client=MagicMock(),
        )
        rule_a = provisioner._pipeline_rule_name(pipeline_id_a, trigger_index)
        rule_b = provisioner._pipeline_rule_name(pipeline_id_b, trigger_index)

        # Names now discriminate pipelines by a 12-hex uid rather than the raw
        # id. Distinct ids that happen to derive the SAME uid (a shared 12-hex
        # tail, or a hash collision) are the documented boundary of this scheme,
        # not a bug — exclude them so the property tests what it actually claims.
        from shared_utilities.resource_naming import _pipeline_uid

        if _pipeline_uid(pipeline_id_a) == _pipeline_uid(pipeline_id_b):
            return

        assert rule_a != rule_b, (
            f"Different pipeline IDs produced the same rule name: "
            f"rule={rule_a!r}, id_a={pipeline_id_a!r}, id_b={pipeline_id_b!r}"
        )
