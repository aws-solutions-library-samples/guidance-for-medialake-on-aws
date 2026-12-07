"""Tests for resource_naming module — AWS resource name building/sanitization.

Covers the pipeline naming bug fixes:
* a full pipeline UUID + node alias overflowed Lambda's 64-char function-name
  limit, and
* the EventBridge target ID (rule name + ``-target``) overflowed the 64-char
  ``PutTargets`` limit.

Every builder must produce valid (charset + length), deterministic names.
"""

from __future__ import annotations

import re

import pytest
from hypothesis import given
from hypothesis import strategies as st
from shared_utilities.resource_naming import (
    EVENTBRIDGE_RULE_NAME_MAX_LENGTH,
    EVENTBRIDGE_TARGET_ID_MAX_LENGTH,
    IAM_ROLE_NAME_MAX_LENGTH,
    LAMBDA_FUNCTION_NAME_MAX_LENGTH,
    PIPELINE_RESOURCE_SLUG_MAX_LENGTH,
    SQS_QUEUE_NAME_MAX_LENGTH,
    STEP_FUNCTIONS_NAME_MAX_LENGTH,
    build_eventbridge_rule_name,
    build_eventbridge_target_id,
    build_iam_role_name,
    build_lambda_function_name,
    build_pipeline_resource_name,
    build_resource_name,
    build_sqs_queue_name,
    build_step_functions_name,
    infer_pipeline_resource_slug,
    pipeline_resource_slug,
    sanitize_eventbridge_rule_name,
    sanitize_iam_role_name,
    sanitize_lambda_function_name,
    sanitize_resource_name,
    sanitize_sqs_queue_name,
    sanitize_step_functions_name,
)

# Lambda bare function-name pattern.
LAMBDA_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
# EventBridge rule name / target ID pattern (dots allowed).
EVENTBRIDGE_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
# IAM role name pattern.
IAM_ROLE_NAME_RE = re.compile(r"^[A-Za-z0-9_+=,.@\-]+$")


def _is_valid_lambda_name(name: str) -> bool:
    if not LAMBDA_NAME_RE.fullmatch(name):
        return False
    return 1 <= len(name) <= LAMBDA_FUNCTION_NAME_MAX_LENGTH


class TestBuildLambdaFunctionName:
    """build_lambda_function_name — joins, sanitizes, length-bounds."""

    def test_pipeline_node_name_fits_limit(self):
        # The exact case from the deploy failure: full UUID overflowed 64 chars.
        pipeline_id = "dc3840c9-50d6-47cc-a388-e977b329dc63"
        name = build_lambda_function_name(
            "ml2", "dev", "pipe", pipeline_id[:8], "source_media_info"
        )
        assert name == "ml2-dev-pipe-dc3840c9-source_media_info"
        assert _is_valid_lambda_name(name)

    def test_preserves_underscores_in_alias(self):
        name = build_lambda_function_name("ml2", "dev", "pipe", "abcd1234", "source_media_info")
        assert "source_media_info" in name

    def test_drops_empty_and_none_parts(self):
        name = build_lambda_function_name("ml2", "", "dev", None, "pipe")  # type: ignore[arg-type]
        assert name == "ml2-dev-pipe"

    def test_sanitizes_illegal_characters(self):
        name = build_lambda_function_name("ml2", "dev", "my pipe!", "node/alias")
        assert _is_valid_lambda_name(name)
        assert " " not in name and "/" not in name and "!" not in name

    def test_deterministic(self):
        args = ("ml2", "dev", "pipe", "dc3840c9", "source_media_info")
        assert build_lambda_function_name(*args) == build_lambda_function_name(*args)

    def test_long_alias_is_truncated_with_hash(self):
        long_alias = "a" * 200
        name = build_lambda_function_name("ml2", "dev", "pipe", "dc3840c9", long_alias)
        assert len(name) <= LAMBDA_FUNCTION_NAME_MAX_LENGTH
        assert _is_valid_lambda_name(name)
        # Truncation must stay deterministic for create/update/delete to agree.
        assert name == build_lambda_function_name("ml2", "dev", "pipe", "dc3840c9", long_alias)

    def test_distinct_long_inputs_do_not_collide(self):
        base = ("ml2", "dev", "pipe", "dc3840c9")
        name_a = build_lambda_function_name(*base, "x" * 100 + "_alpha")
        name_b = build_lambda_function_name(*base, "x" * 100 + "_beta")
        assert name_a != name_b


class TestSanitizeLambdaFunctionName:
    """sanitize_lambda_function_name — charset, trimming, length bounds."""

    def test_passthrough_valid_name(self):
        assert sanitize_lambda_function_name("ml2-dev-pipe-node") == "ml2-dev-pipe-node"

    def test_collapses_hyphen_runs_and_trims(self):
        assert sanitize_lambda_function_name("--ml2  dev--node--") == "ml2-dev-node"

    def test_empty_becomes_placeholder(self):
        assert sanitize_lambda_function_name("!!!") == "fn"

    def test_clamps_to_max_length(self):
        result = sanitize_lambda_function_name("z" * 100)
        assert len(result) <= LAMBDA_FUNCTION_NAME_MAX_LENGTH
        assert _is_valid_lambda_name(result)

    def test_respects_custom_max_length(self):
        result = sanitize_lambda_function_name("z" * 100, max_length=20)
        assert len(result) <= 20

    def test_rejects_too_small_max_length(self):
        with pytest.raises(ValueError):
            sanitize_lambda_function_name("anything", max_length=5)


class TestProperties:
    """Property-based invariants — output is always a valid Lambda name."""

    @given(st.text())
    def test_sanitize_always_valid(self, text: str):
        assert _is_valid_lambda_name(sanitize_lambda_function_name(text))

    @given(st.lists(st.text(), min_size=1, max_size=8))
    def test_build_always_valid(self, parts: list[str]):
        name = build_lambda_function_name(*parts)
        assert _is_valid_lambda_name(name)
        # No leading/trailing separators.
        assert name == name.strip("-_") or name == "fn"


class TestBuildEventBridgeTargetId:
    """build_eventbridge_target_id — the PutTargets 64-char fix."""

    def test_exact_deploy_failure_case_is_bounded(self):
        # The exact case from the deploy failure. The rule name itself (58) is
        # under 64 and succeeds via PutRule, but appending "-target" (65) made
        # PutTargets reject the target Id. The builder must bound it to <= 64.
        rule = build_eventbridge_rule_name(
            "mlake", "dev", "pipe-rule", "954357de-a9cf-48e0-a8b4-39c92523f4a9", 0
        )
        assert rule == "mlake-dev-pipe-rule-954357de-a9cf-48e0-a8b4-39c92523f4a9-0"
        assert len(rule) == 58  # under the 64 limit -> PutRule succeeds
        # The naive target Id that AWS rejected:
        assert len(f"{rule}-target") == 65
        target_id = build_eventbridge_target_id(rule)
        assert len(target_id) <= EVENTBRIDGE_TARGET_ID_MAX_LENGTH
        assert EVENTBRIDGE_NAME_RE.fullmatch(target_id)

    def test_short_rule_keeps_readable_suffix(self):
        # When it fits, the target Id stays "{rule}-target" so existing (already
        # deployed) rules keep the same target Id and PutTargets is idempotent.
        rule = build_eventbridge_rule_name("ml", "dev", "pipe-rule", "pipe-abc123", 0)
        assert build_eventbridge_target_id(rule) == f"{rule}-target"

    def test_deterministic(self):
        rule = build_eventbridge_rule_name(
            "mlake", "dev", "pipe-rule", "954357de-a9cf-48e0-a8b4-39c92523f4a9", 0
        )
        assert build_eventbridge_target_id(rule) == build_eventbridge_target_id(rule)

    def test_custom_suffix(self):
        rule = build_eventbridge_rule_name("ml", "dev", "pipe-rule", "abc12345", 1)
        assert build_eventbridge_target_id(rule, "sqs") == f"{rule}-sqs"

    @given(st.text(min_size=1), st.integers(min_value=0, max_value=999))
    def test_always_bounded_and_valid(self, pid: str, idx: int):
        rule = build_eventbridge_rule_name("mlake", "staging", "pipe-rule", pid, idx)
        target_id = build_eventbridge_target_id(rule)
        assert 1 <= len(target_id) <= EVENTBRIDGE_TARGET_ID_MAX_LENGTH
        assert EVENTBRIDGE_NAME_RE.fullmatch(target_id)


class TestBuildEventBridgeRuleName:
    """build_eventbridge_rule_name / sanitize — charset (dots ok), length."""

    def test_passthrough_realistic_name(self):
        rule = build_eventbridge_rule_name("mlake", "dev", "pipe-rule", "pipe-abc12345", 0)
        assert rule == "mlake-dev-pipe-rule-pipe-abc12345-0"

    def test_preserves_dots(self):
        # EventBridge rule names allow dots; they must not be stripped.
        assert "." in sanitize_eventbridge_rule_name("my.rule.name")

    def test_long_name_truncated_with_hash(self):
        rule = build_eventbridge_rule_name("mlake", "dev", "pipe-rule", "z" * 100, 0)
        assert len(rule) <= EVENTBRIDGE_RULE_NAME_MAX_LENGTH
        assert EVENTBRIDGE_NAME_RE.fullmatch(rule)
        assert rule == build_eventbridge_rule_name("mlake", "dev", "pipe-rule", "z" * 100, 0)


class TestBuildSqsQueueName:
    """build_sqs_queue_name — 80-char limit, alnum/_/- charset."""

    def test_passthrough_trigger_queue(self):
        name = build_sqs_queue_name("mlake", "dev", "pipe", "954357de", "trigger")
        assert name == "mlake-dev-pipe-954357de-trigger"

    def test_bounds_to_80(self):
        name = build_sqs_queue_name("mlake", "dev", "pipe", "z" * 200, "trigger")
        assert len(name) <= SQS_QUEUE_NAME_MAX_LENGTH
        assert LAMBDA_NAME_RE.fullmatch(name)  # same charset as Lambda

    def test_sanitize_strips_illegal_dot(self):
        # Standard SQS names disallow dots.
        assert "." not in sanitize_sqs_queue_name("my.queue.name")


class TestBuildIamRoleName:
    """build_iam_role_name — 64-char limit, extended charset."""

    def test_passthrough_role_name(self):
        name = build_iam_role_name("mlake", "dev", "pipe-role", "954357de-a9cf-48e0-a8b4-39c9")
        assert name == "mlake-dev-pipe-role-954357de-a9cf-48e0-a8b4-39c9"
        assert len(name) <= IAM_ROLE_NAME_MAX_LENGTH

    def test_bounds_to_64(self):
        name = build_iam_role_name("mlake", "dev", "pipe-role", "z" * 100)
        assert len(name) <= IAM_ROLE_NAME_MAX_LENGTH
        assert IAM_ROLE_NAME_RE.fullmatch(name)

    def test_preserves_extended_charset(self):
        # IAM role names allow + = , . @ in addition to alnum/_/-.
        assert sanitize_iam_role_name("role.name@team") == "role.name@team"


class TestBuildStepFunctionsName:
    """build_step_functions_name — 80-char limit."""

    def test_passthrough_state_machine_name(self):
        name = build_step_functions_name("mlake", "dev", "pipeline", "954357de-a9cf-48e0")
        assert name == "mlake-dev-pipeline-954357de-a9cf-48e0"

    def test_bounds_to_80(self):
        name = build_step_functions_name("mlake", "dev", "pipeline", "z" * 200)
        assert len(name) <= STEP_FUNCTIONS_NAME_MAX_LENGTH
        assert LAMBDA_NAME_RE.fullmatch(name)


class TestGenericResourceName:
    """sanitize_resource_name / build_resource_name — the shared core."""

    def test_respects_custom_max_length(self):
        assert len(sanitize_resource_name("z" * 100, max_length=20)) <= 20

    def test_rejects_too_small_max_length(self):
        with pytest.raises(ValueError):
            sanitize_resource_name("anything", max_length=5)

    def test_empty_uses_fallback(self):
        assert sanitize_resource_name("!!!", max_length=64, fallback="res") == "res"

    def test_build_drops_empty_parts(self):
        assert build_resource_name("ml2", "", None, "x", max_length=64) == "ml2-x"  # type: ignore[arg-type]

    def test_truncation_is_deterministic_and_distinct(self):
        a = build_resource_name("p", "x" * 100 + "alpha", max_length=40)
        b = build_resource_name("p", "x" * 100 + "beta", max_length=40)
        assert len(a) <= 40 and len(b) <= 40
        assert a != b
        assert a == build_resource_name("p", "x" * 100 + "alpha", max_length=40)


class TestNewBuilderProperties:
    """Property-based invariants for the new per-service builders."""

    @given(st.text())
    def test_eventbridge_rule_always_valid(self, text: str):
        name = sanitize_eventbridge_rule_name(text)
        assert EVENTBRIDGE_NAME_RE.fullmatch(name)
        assert 1 <= len(name) <= EVENTBRIDGE_RULE_NAME_MAX_LENGTH

    @given(st.text())
    def test_iam_role_always_valid(self, text: str):
        name = sanitize_iam_role_name(text)
        assert IAM_ROLE_NAME_RE.fullmatch(name)
        assert 1 <= len(name) <= IAM_ROLE_NAME_MAX_LENGTH

    @given(st.text())
    def test_sqs_queue_always_valid(self, text: str):
        name = sanitize_sqs_queue_name(text)
        assert LAMBDA_NAME_RE.fullmatch(name)
        assert 1 <= len(name) <= SQS_QUEUE_NAME_MAX_LENGTH

    @given(st.text())
    def test_step_functions_always_valid(self, text: str):
        name = sanitize_step_functions_name(text)
        assert LAMBDA_NAME_RE.fullmatch(name)
        assert 1 <= len(name) <= STEP_FUNCTIONS_NAME_MAX_LENGTH


# ---------------------------------------------------------------------------
# Step Functions vended log groups
# ---------------------------------------------------------------------------
# These names are a DATA CHANNEL, not cosmetics. A CloudWatch Logs subscription
# payload identifies its source only by ``logGroup``, and every pipeline
# execution row is tenant-partitioned, so the tenant embedded here is the only
# thing that lets the step-lifecycle consumer resolve a partition without a
# per-event lookup. Writer and reader therefore live in this one module and are
# tested as a pair: if they diverge, the ingest silently drops everything.


class TestSfnLogGroupNaming:
    def test_round_trip(self):
        from shared_utilities.resource_naming import (
            build_sfn_log_group_name,
            parse_sfn_log_group_name,
        )

        name = build_sfn_log_group_name("ml2", "dev", "t-123", "pipe-abc")
        assert name == "/aws/vendedlogs/states/ml2-dev-pipe/tenant/t-123/pipeline/pipe-abc"
        assert parse_sfn_log_group_name(name) == ("t-123", "pipe-abc")

    @given(
        tenant=st.text(min_size=1, max_size=40),
        pipeline=st.text(min_size=1, max_size=40),
    )
    def test_any_ids_round_trip_within_the_limit(self, tenant, pipeline):
        """Property: whatever the ids, the name is legal AND the parse recovers
        a non-empty tenant. Tenant recovery is the load-bearing half — an empty
        tenant means the consumer must skip the batch.
        """
        from shared_utilities.resource_naming import (
            LOG_GROUP_NAME_MAX_LENGTH,
            build_sfn_log_group_name,
            parse_sfn_log_group_name,
        )

        name = build_sfn_log_group_name("ml2", "dev", tenant, pipeline)
        assert len(name) <= LOG_GROUP_NAME_MAX_LENGTH
        assert re.fullmatch(r"[A-Za-z0-9_./#-]+", name), name
        recovered_tenant, recovered_pipeline = parse_sfn_log_group_name(name)
        assert recovered_tenant
        assert recovered_pipeline

    def test_illegal_characters_are_replaced_not_dropped(self):
        from shared_utilities.resource_naming import sanitize_log_group_segment

        assert sanitize_log_group_segment("a b:c") == "a_b_c"

    def test_empty_segment_never_produces_an_empty_path_level(self):
        """CloudWatch rejects ``//`` and it would also break the marker parse."""
        from shared_utilities.resource_naming import (
            build_sfn_log_group_name,
            parse_sfn_log_group_name,
        )

        name = build_sfn_log_group_name("ml2", "dev", "", "")
        assert "//" not in name
        assert parse_sfn_log_group_name(name) == ("unknown", "unknown")

    def test_slash_cannot_forge_a_path_level(self):
        """A tenant id containing ``/`` must not be able to shift the parse."""
        from shared_utilities.resource_naming import (
            build_sfn_log_group_name,
            parse_sfn_log_group_name,
        )

        name = build_sfn_log_group_name("ml2", "dev", "a/pipeline/b", "real-pipe")
        tenant, pipeline = parse_sfn_log_group_name(name)
        assert "/" not in tenant
        assert pipeline == "real-pipe"

    def test_overflow_truncates_the_pipeline_not_the_tenant(self):
        from shared_utilities.resource_naming import (
            LOG_GROUP_NAME_MAX_LENGTH,
            build_sfn_log_group_name,
            parse_sfn_log_group_name,
        )

        tenant = "t" * 180
        name = build_sfn_log_group_name("ml2", "dev", tenant, "p" * 500)
        assert len(name) <= LOG_GROUP_NAME_MAX_LENGTH
        assert parse_sfn_log_group_name(name)[0] == tenant

    def test_truncation_is_deterministic(self):
        """Two deploys of the same pipeline must resolve to the same group."""
        from shared_utilities.resource_naming import build_sfn_log_group_name

        args = ("ml2", "dev", "t" * 180, "p" * 500)
        assert build_sfn_log_group_name(*args) == build_sfn_log_group_name(*args)

    def test_prefix_length_does_not_shift_the_parse(self):
        from shared_utilities.resource_naming import (
            build_sfn_log_group_name,
            parse_sfn_log_group_name,
        )

        short = build_sfn_log_group_name("a", "b", "t-1", "p-1")
        long = build_sfn_log_group_name("much-longer-prefix", "staging-eu", "t-1", "p-1")
        assert parse_sfn_log_group_name(short) == parse_sfn_log_group_name(long) == ("t-1", "p-1")

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "/aws/lambda/ml2-dev-pipe-abc",
            "/aws/vendedlogs/states/ml2-dev-pipe",
            "/aws/vendedlogs/states/ml2-dev-pipe/tenant/t-1",
            "/aws/vendedlogs/states/ml2-dev-pipe/tenant/t-1/pipeline",
        ],
    )
    def test_foreign_or_partial_names_resolve_to_nothing(self, name):
        """Returning empties (not raising, not guessing) is the contract.

        An unrecognised group means "not ours"; the caller must skip it rather
        than write one tenant's data into another's partition.
        """
        from shared_utilities.resource_naming import parse_sfn_log_group_name

        assert parse_sfn_log_group_name(name) == ("", "")


class TestBuildPipelineResourceName:
    """build_pipeline_resource_name — friendly-name-aware, uid-preserving."""

    # A realistic pipeline UUID.
    PID = "dc3840c9-50d6-47cc-a388-e977b329dc63"
    UID = "e977b329dc63"  # trailing 12 hex of PID (no hyphens)

    def test_embeds_friendly_name_and_preserves_head_and_uid(self):
        name = build_pipeline_resource_name(
            "tst1",
            "dev",
            "pipeline",
            self.PID,
            "Default Video Ingest & Embeddings",
            max_length=STEP_FUNCTIONS_NAME_MAX_LENGTH,
        )
        assert name.startswith("tst1-dev-pipeline-")
        assert name.endswith(f"-{self.UID}")
        assert "Default-Video-Ingest-Embeddings" in name
        assert len(name) <= STEP_FUNCTIONS_NAME_MAX_LENGTH
        assert re.fullmatch(r"[A-Za-z0-9_-]+", name)

    def test_empty_name_degrades_to_id_only(self):
        name = build_pipeline_resource_name(
            "tst1", "dev", "pipeline", self.PID, "", max_length=STEP_FUNCTIONS_NAME_MAX_LENGTH
        )
        assert name == f"tst1-dev-pipeline-{self.UID}"

    def test_long_name_truncates_slug_never_uid_or_head(self):
        name = build_pipeline_resource_name(
            "tst1",
            "dev",
            "pipeline",
            self.PID,
            "A" * 200,
            max_length=STEP_FUNCTIONS_NAME_MAX_LENGTH,
        )
        assert len(name) == STEP_FUNCTIONS_NAME_MAX_LENGTH
        assert name.startswith("tst1-dev-pipeline-")
        # The uid is the last segment and must survive intact.
        assert name.endswith(f"-{self.UID}")

    def test_extra_suffix_follows_uid(self):
        # Lambda: friendly slug in the middle, node alias trailing the uid.
        name = build_pipeline_resource_name(
            "tst1",
            "dev",
            "pipe",
            self.PID,
            "My Pipeline",
            "source_media_info",
            max_length=LAMBDA_FUNCTION_NAME_MAX_LENGTH,
        )
        assert name == f"tst1-dev-pipe-My-Pipeline-{self.UID}-source_media_info"
        assert len(name) <= LAMBDA_FUNCTION_NAME_MAX_LENGTH

    def test_suffix_and_uid_survive_when_slug_truncated(self):
        name = build_pipeline_resource_name(
            "tst1",
            "dev",
            "pipe",
            self.PID,
            "X" * 80,
            "source_media_info",
            max_length=LAMBDA_FUNCTION_NAME_MAX_LENGTH,
        )
        assert len(name) <= LAMBDA_FUNCTION_NAME_MAX_LENGTH
        assert name.startswith("tst1-dev-pipe-")
        assert name.endswith(f"-{self.UID}-source_media_info")

    def test_deterministic(self):
        a = build_pipeline_resource_name(
            "tst1", "dev", "pipeline", self.PID, "My Pipeline", max_length=80
        )
        b = build_pipeline_resource_name(
            "tst1", "dev", "pipeline", self.PID, "My Pipeline", max_length=80
        )
        assert a == b

    def test_non_uuid_id_uses_deterministic_hash_uid(self):
        # A short/custom id without 12 hex chars falls back to a stable hash.
        n1 = build_pipeline_resource_name("tst1", "dev", "pipeline", "pipe-001", "", max_length=80)
        n2 = build_pipeline_resource_name("tst1", "dev", "pipeline", "pipe-001", "", max_length=80)
        assert n1 == n2
        assert n1.startswith("tst1-dev-pipeline-")
        # uid segment is 12 hex chars.
        uid = n1.rsplit("-", 1)[-1]
        assert re.fullmatch(r"[a-f0-9]{12}", uid)

    def test_iam_charset_role_name(self):
        from shared_utilities.resource_naming import _CHARSET_IAM

        name = build_pipeline_resource_name(
            "tst1",
            "dev",
            "pipe-role",
            self.PID,
            "My Pipeline",
            max_length=IAM_ROLE_NAME_MAX_LENGTH,
            invalid_chars=_CHARSET_IAM,
        )
        assert name == f"tst1-dev-pipe-role-My-Pipeline-{self.UID}"
        assert len(name) <= IAM_ROLE_NAME_MAX_LENGTH


class TestPipelineResourceSlug:
    """pipeline_resource_slug / infer_pipeline_resource_slug — frozen friendly slug."""

    PID = "dc3840c9-50d6-47cc-a388-e977b329dc63"
    UID = "e977b329dc63"

    @pytest.mark.parametrize(
        ("display_name", "slug"),
        [
            ("Sports Review: Q3 (v2)", "Sports-Review-Q3-v2"),
            ("  leading & trailing!!  ", "leading-trailing"),
            ("Café Übersicht", "Cafe-Ubersicht"),
            ("ニュース 🎬", ""),  # nothing ASCII-safe survives -> id-only names
            ("my-pipeline_01", "my-pipeline_01"),  # legacy-valid names are unchanged
            ("", ""),
        ],
    )
    def test_slug(self, display_name, slug):
        assert pipeline_resource_slug(display_name) == slug

    def test_slug_is_bounded(self):
        slug = pipeline_resource_slug("word " * 100)
        assert len(slug) <= PIPELINE_RESOURCE_SLUG_MAX_LENGTH
        assert not slug.endswith(("-", "_"))

    def test_infer_round_trips(self):
        sfn = build_pipeline_resource_name(
            "tst1",
            "dev",
            "pipeline",
            self.PID,
            "Sports-Review",
            max_length=STEP_FUNCTIONS_NAME_MAX_LENGTH,
        )
        assert infer_pipeline_resource_slug(sfn, "tst1", "dev", "pipeline", self.PID) == (
            "Sports-Review"
        )

    def test_infer_id_only_name(self):
        name = f"tst1-dev-pipeline-{self.UID}"
        assert infer_pipeline_resource_slug(name, "tst1", "dev", "pipeline", self.PID) == ""

    @pytest.mark.parametrize(
        "name",
        [
            "other-dev-pipeline-Sports-e977b329dc63",  # wrong prefix
            "tst1-dev-pipeline-Sports-000000000000",  # another pipeline's uid
            "tst1-dev-pipe-Sports-e977b329dc63",  # wrong infix
            "unrelated",
        ],
    )
    def test_infer_rejects_foreign_names(self, name):
        assert infer_pipeline_resource_slug(name, "tst1", "dev", "pipeline", self.PID) is None

    @given(display_name=st.text(max_size=128))
    def test_inferred_slug_rebuilds_every_resource_name(self, display_name):
        """The slug read back from the state machine name reproduces the names
        of every other per-pipeline resource built from the original slug —
        which is what lets a pre-existing deployment be pinned after a rename."""
        slug = pipeline_resource_slug(display_name)
        sfn = build_pipeline_resource_name(
            "tst1", "dev", "pipeline", self.PID, slug, max_length=STEP_FUNCTIONS_NAME_MAX_LENGTH
        )
        inferred = infer_pipeline_resource_slug(sfn, "tst1", "dev", "pipeline", self.PID)
        assert inferred is not None
        for infix, suffix, limit in [
            ("pipe", ("extract_audio",), LAMBDA_FUNCTION_NAME_MAX_LENGTH),
            ("pipe-role", (), IAM_ROLE_NAME_MAX_LENGTH),
            ("pipe-role", ("trigger",), IAM_ROLE_NAME_MAX_LENGTH),
            ("pipe", ("trigger-dlq",), SQS_QUEUE_NAME_MAX_LENGTH),
            ("pipe-rule", ("0", "cond1"), EVENTBRIDGE_RULE_NAME_MAX_LENGTH),
        ]:
            original = build_pipeline_resource_name(
                "tst1", "dev", infix, self.PID, slug, *suffix, max_length=limit
            )
            rebuilt = build_pipeline_resource_name(
                "tst1", "dev", infix, self.PID, inferred, *suffix, max_length=limit
            )
            assert rebuilt == original
