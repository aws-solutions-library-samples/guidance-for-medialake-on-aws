"""Node Lambda sizing per ``compute.profile``.

The table and resolver live in ``shared_utilities.compute_sizing`` (moved from the
deploy worker unchanged in value); the worker's ``_resolve_node_sizing`` reads a
version's ``compute`` block through it.

The bug this pins: ``API_PARALLEL`` is a legal value in the node catalog
(``nodes.domain.models.LambdaProfile``) and the deploy worker resolved it through
an ``else`` branch that also served as the BACKGROUND case. A node asking for one
vCPU and a 35 s timeout silently got a third of a vCPU and 300 s, and nothing
logged, raised, or reported the substitution.

``face-resolve`` is the node that made it matter — it makes ~160 concurrent
governed route calls per asset, so sub-vCPU time-slicing is the whole workload,
and the 300 s timeout hid the slowdown instead of surfacing it.

"""

from __future__ import annotations

import pytest


def _sizing(profile):
    """The profile's own sizing, as a node declaring nothing else gets it."""
    from shared_utilities.compute_sizing import PROFILE_SIZING

    return PROFILE_SIZING[profile]


class TestKnownProfiles:
    @pytest.mark.parametrize(
        ("profile", "expected"),
        [
            ("API", (512, 35, 512)),
            ("API_PARALLEL", (1769, 35, 512)),
            ("BACKGROUND", (1024, 300, 512)),
            ("HEAVY", (4096, 900, 10240)),
        ],
    )
    def test_each_profile_resolves_to_its_own_sizing(self, profile, expected):
        assert _sizing(profile) == expected

    def test_api_parallel_is_not_background(self):
        """The regression this file exists for.

        A single vCPU starts at 1769 MB — below it Lambda time-slices, which is
        precisely wrong for a node whose work is many concurrent outbound calls
        from one invocation.
        """
        assert _sizing("API_PARALLEL") != _sizing("BACKGROUND")
        assert _sizing("API_PARALLEL")[0] == 1769

    def test_api_parallel_keeps_the_api_timeout(self):
        """35 s, not 300 s. A latency-bound node that has stopped making progress
        should fail fast enough for the retry to mean something; 300 s turns a
        stall into five minutes of billed waiting."""
        assert _sizing("API_PARALLEL")[1] == _sizing("API")[1] == 35

    def test_heavy_gets_the_lambda_tmp_ceiling(self):
        # HEAVY nodes stage large media on /tmp; a stem_proxy run exhausted 4096
        # with "[Errno 28] No space left on device".
        assert _sizing("HEAVY")[2] == 10240

    def test_only_heavy_widens_ephemeral_storage(self):
        for profile in ("API", "API_PARALLEL", "BACKGROUND"):
            assert _sizing(profile)[2] == 512


class TestEveryCatalogProfileIsMapped:
    def test_the_sizing_table_covers_the_catalog_enum(self):
        """The parity check that would have caught the original bug.

        The catalog enum is the authority on which profiles exist; this table is a
        mirror of it. A value in the enum with no entry here is a node type that
        can be authored and then silently mis-sized.
        """
        from nodes.domain.models import LambdaProfile
        from shared_utilities.compute_sizing import PROFILE_SIZING as _PROFILE_SIZING

        assert {profile.value for profile in LambdaProfile} <= set(_PROFILE_SIZING)


class TestTheMirrorMatchesTheConstruct:
    """The sizing table claims to mirror ``infra/constructs/compute/lambda_profiles.py``.

    Nothing checked that claim, and it was false twice over:

    * ``API_PARALLEL`` was absent entirely and resolved through the BACKGROUND
      ``else`` branch — the bug the rest of this file pins;
    * ``API`` read 256 MB here while the construct had been on 512 MB since
      May 2026, raised there deliberately for exactly the cold-start reason this
      mirror then failed to deliver.

    Two hand-maintained copies of one table drift; that is what they do. This
    test is the cheap alternative to a shared module, which the mirror's own
    comment explains is not available — node Lambdas are provisioned at runtime
    by the deploy worker, not at synth, so it cannot import the CDK construct.

    Timeout and memory are compared. Ephemeral storage is NOT: the construct has
    no ephemeral field, and the node path widens /tmp for HEAVY because nodes
    stage media there, which is a node-specific concern with no counterpart on the
    platform side.
    """

    @staticmethod
    def _construct_profiles() -> dict[str, tuple[int, int]]:
        """``{PROFILE: (memory_mb, timeout_s)}`` parsed out of the CDK construct.

        Read as text rather than imported: the construct depends on ``aws_cdk``,
        which is an infra dependency and is not on the backend test path.
        """
        import ast
        import pathlib

        source = (
            pathlib.Path(__file__).resolve().parents[3]
            / "infra"
            / "constructs"
            / "compute"
            / "lambda_profiles.py"
        )
        tree = ast.parse(source.read_text())
        classes = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.ClassDef) and node.name == "LambdaProfiles"
        ]
        assert classes, "LambdaProfiles class not found in the construct"

        found: dict[str, tuple[int, int]] = {}
        for statement in classes[0].body:
            if not isinstance(statement, ast.Assign):
                continue
            target = statement.targets[0]
            if not isinstance(target, ast.Name) or not target.id.isupper():
                continue
            call = statement.value
            if not isinstance(call, ast.Call):
                continue
            memory = timeout = None
            for keyword in call.keywords:
                if keyword.arg == "memory_size_mb":
                    memory = ast.literal_eval(keyword.value)
                elif keyword.arg == "timeout":
                    # Duration.seconds(35) / Duration.minutes(5)
                    unit = keyword.value.func.attr
                    amount = ast.literal_eval(keyword.value.args[0])
                    timeout = amount * {"seconds": 1, "minutes": 60}[unit]
            if memory is not None and timeout is not None:
                found[target.id] = (memory, timeout)
        return found

    def test_the_construct_is_parseable(self):
        """Guards the test itself: a construct that silently parses to nothing
        would make every assertion below vacuously pass."""
        profiles = self._construct_profiles()
        assert {"API", "API_PARALLEL", "BACKGROUND", "HEAVY"} <= set(profiles)

    def test_shared_profiles_agree_on_memory_and_timeout(self):
        from shared_utilities.compute_sizing import PROFILE_SIZING as _PROFILE_SIZING

        construct = self._construct_profiles()
        mismatches = {
            name: {"node_path": (memory, timeout), "construct": construct[name]}
            for name, (memory, timeout, _ephemeral) in _PROFILE_SIZING.items()
            if name in construct and construct[name] != (memory, timeout)
        }
        assert not mismatches, (
            f"the sizing table has drifted from the construct it mirrors: {mismatches}"
        )

    def test_the_node_path_defines_no_profile_the_construct_lacks(self):
        """A profile the platform side has never heard of is a name a node author
        can use with no shared definition behind it."""
        from shared_utilities.compute_sizing import PROFILE_SIZING as _PROFILE_SIZING

        assert set(_PROFILE_SIZING) <= set(self._construct_profiles())


class TestUnreadableCompute:
    def test_a_block_that_does_not_parse_falls_back_and_warns(self, caplog):
        """Fall back rather than raise: a stale catalog row should degrade one node,
        not block every deploy in the account. But it must SAY so."""
        import logging

        with caplog.at_level(logging.WARNING):
            sizing = _resolved(
                {"compute": {"type": "lambda", "profile": "TURBO"}}, node_type="face-detect"
            )
        assert sizing == (1024, 300, 512)
        assert any("Unreadable node compute block" in r.getMessage() for r in caplog.records)
        assert any(getattr(r, "node_type", None) == "face-detect" for r in caplog.records)

    def test_a_lower_case_profile_is_refused_by_the_model(self):
        from pydantic import ValidationError

        from shared_utilities.compute_sizing import parse_compute

        with pytest.raises(ValidationError):
            parse_compute({"type": "lambda", "profile": "heavy"})


# ===========================================================================
# _resolve_node_sizing — profile baseline, node overrides, Lambda's ceiling
# ===========================================================================
#
# The profile used to be the ONLY input, so a node's declared
# `default_timeout_seconds` was dead config. Measured consequences before this
# was wired up: `generate-embeddings` declared 120 s and ran with 35 s;
# `asset-reclassify` declared 60 s and ran with 35 s. Both were capped BELOW
# what they asked for, which presents as a flaky node rather than as
# misconfiguration.


def _resolved(item, **kwargs):
    """``(memory_mb, timeout_s, ephemeral_mb)`` the deploy provisions for a catalog item.

    Tests name the sizing in the old words for readability; they are translated into
    the item's ``compute`` block, which is what the worker now reads.
    """
    from pipelines.workers.deploy_pipeline.handler import _resolve_node_sizing

    if "compute" not in item:
        block = {"type": "lambda"}
        for old, new in (
            ("lambda_profile", "profile"),
            ("memory_mb", "memory_mb"),
            ("ephemeral_storage_mb", "ephemeral_mb"),
            ("default_timeout_seconds", "timeout_seconds"),
        ):
            if item.get(old) not in (None, ""):
                block[new] = item[old]
        item = {"compute": block} if len(block) > 1 else {}
    sizing = _resolve_node_sizing(item, **kwargs)
    return (sizing["memory_mb"], sizing["timeout_s"], sizing["ephemeral_storage_mb"])


class TestTheProfileIsStillTheBaseline:
    @pytest.mark.parametrize(
        ("profile", "expected"),
        [
            ("API", (512, 35, 512)),
            ("API_PARALLEL", (1769, 35, 512)),
            ("BACKGROUND", (1024, 300, 512)),
            ("HEAVY", (4096, 900, 10240)),
        ],
    )
    def test_a_node_declaring_nothing_else_gets_its_profile(self, profile, expected):
        assert _resolved({"lambda_profile": profile}) == expected

    def test_an_empty_item_gets_background(self):
        assert _resolved({}) == (1024, 300, 512)


class TestNodeDeclaredSizingOverrides:
    def test_declared_timeout_overrides_the_profile(self):
        """The regression. 120 declared and 35 delivered is the bug."""
        assert _resolved({"lambda_profile": "API", "default_timeout_seconds": 120}) == (
            512,
            120,
            512,
        )

    def test_declared_timeout_may_be_shorter_than_the_profile(self):
        """Overriding downward matters as much as upward: a node that should
        finish in 30 s and hangs should fail in 30 s, not sit for 300."""
        assert _resolved({"lambda_profile": "BACKGROUND", "default_timeout_seconds": 30}) == (
            1024,
            30,
            512,
        )

    def test_declared_memory_overrides_the_profile(self):
        assert _resolved({"lambda_profile": "BACKGROUND", "memory_mb": 3538}) == (
            3538,
            300,
            512,
        )

    def test_declared_ephemeral_overrides_the_profile(self):
        assert _resolved({"lambda_profile": "BACKGROUND", "ephemeral_storage_mb": 4096}) == (
            1024,
            300,
            4096,
        )

    def test_all_three_overrides_compose(self):
        assert _resolved(
            {
                "lambda_profile": "API",
                "default_timeout_seconds": 600,
                "memory_mb": 2048,
                "ephemeral_storage_mb": 1024,
            }
        ) == (2048, 600, 1024)

    @pytest.mark.parametrize("raw", [None, ""])
    def test_an_absent_override_leaves_the_profile_alone(self, raw):
        assert _resolved(
            {
                "lambda_profile": "BACKGROUND",
                "default_timeout_seconds": raw,
                "memory_mb": raw,
                "ephemeral_storage_mb": raw,
            }
        ) == (1024, 300, 512)

    @pytest.mark.parametrize("raw", [0, -5, "nonsense", [], {}])
    def test_an_unusable_override_is_refused_by_the_model(self, raw):
        """An override that cannot be read is refused at authoring time (the seeder
        and G1 parse every manifest), so the deploy never sees one."""
        from pydantic import ValidationError

        from shared_utilities.compute_sizing import parse_compute

        with pytest.raises(ValidationError):
            parse_compute({"type": "lambda", "memory_mb": raw})

    def test_a_decimal_override_is_accepted(self):
        """DynamoDB numerics arrive as Decimal, not int."""
        from decimal import Decimal

        assert _resolved(
            {"lambda_profile": "BACKGROUND", "default_timeout_seconds": Decimal("120")}
        ) == (1024, 120, 512)


class TestClampingToLambdaLimits:
    def test_the_async_wait_task_deadline_is_clamped(self):
        """The case that makes the clamp load-bearing rather than defensive.

        `wait-for-async-job` declares default_timeout_seconds=7200 — its STEP
        FUNCTIONS task deadline, a two-hour budget for an async MediaConvert job,
        and a correct thing for the manifest to say. It is not a Lambda timeout;
        the task-token handler returns in milliseconds. Unclamped, CreateFunction
        rejects anything over 900 s and EVERY deploy of EVERY pipeline containing
        an async job fails.
        """
        memory, timeout, ephemeral = _resolved(
            {"lambda_profile": "BACKGROUND", "default_timeout_seconds": 7200},
            node_type="wait-for-async-job",
        )
        assert timeout == 900
        assert (memory, ephemeral) == (1024, 512)

    @pytest.mark.parametrize(
        ("declared", "expected"),
        [(901, 900), (900, 900), (86400, 900), (1, 1)],
    )
    def test_timeout_is_clamped_to_the_lambda_ceiling(self, declared, expected):
        _, timeout, _ = _resolved(
            {"lambda_profile": "BACKGROUND", "default_timeout_seconds": declared}
        )
        assert timeout == expected

    @pytest.mark.parametrize(
        ("declared", "expected"),
        [(10240, 10240), (128, 128)],
    )
    def test_memory_within_the_lambda_range_is_honoured(self, declared, expected):
        memory, _, _ = _resolved({"lambda_profile": "BACKGROUND", "memory_mb": declared})
        assert memory == expected

    @pytest.mark.parametrize("declared", [127, 10241, 999999])
    def test_memory_outside_the_lambda_range_is_refused(self, declared):
        from pydantic import ValidationError

        from shared_utilities.compute_sizing import parse_compute

        with pytest.raises(ValidationError):
            parse_compute({"type": "lambda", "memory_mb": declared})

    @pytest.mark.parametrize(
        ("declared", "expected"),
        [(512, 512), (10240, 10240)],
    )
    def test_ephemeral_within_the_lambda_range_is_honoured(self, declared, expected):
        _, _, ephemeral = _resolved(
            {"lambda_profile": "BACKGROUND", "ephemeral_storage_mb": declared}
        )
        assert ephemeral == expected

    @pytest.mark.parametrize("declared", [256, 511, 10241])
    def test_ephemeral_outside_the_lambda_range_is_refused(self, declared):
        """/tmp has a 512 MB FLOOR, not just a ceiling: Lambda rejects less."""
        from pydantic import ValidationError

        from shared_utilities.compute_sizing import parse_compute

        with pytest.raises(ValidationError):
            parse_compute({"type": "lambda", "ephemeral_mb": declared})

    def test_clamping_is_reported(self, caplog):
        """A silently clamped node is one whose manifest says something untrue.
        The operator needs to know the deploy did not honour the declaration."""
        import logging

        with caplog.at_level(logging.INFO):
            _resolved(
                {"lambda_profile": "BACKGROUND", "default_timeout_seconds": 7200},
                node_type="wait-for-async-job",
            )
        assert any("clamped" in record.getMessage().lower() for record in caplog.records)

    def test_every_profile_is_already_within_lambda_limits(self):
        """No profile may need clamping — a profile that does is a definition
        that cannot be provisioned, and every node on it would fail."""
        from shared_utilities.compute_sizing import PROFILE_SIZING as _PROFILE_SIZING

        for name, (memory, timeout, ephemeral) in _PROFILE_SIZING.items():
            assert 128 <= memory <= 10240, name
            assert 1 <= timeout <= 900, name
            assert 512 <= ephemeral <= 10240, name


class TestEveryShippedManifestIsProvisionable:
    """End-to-end on the real manifests: every first-party node must resolve to
    a sizing Lambda will actually accept. This is the check that would have
    caught wait-for-async-job's 7200 the moment the override was honoured."""

    @staticmethod
    def _manifests():
        import json
        import pathlib

        root = pathlib.Path(__file__).resolve().parents[3] / "extensions" / "nodes"
        for path in sorted(root.glob("*/*/node-manifest.json")):
            yield path, json.loads(path.read_text())

    def test_manifests_were_found(self):
        assert len(list(self._manifests())) > 50

    def test_every_manifest_resolves_within_lambda_limits(self):
        offenders = {}
        for path, manifest in self._manifests():
            if (manifest.get("compute") or {}).get("type") not in ("lambda", "agentcore"):
                continue  # a container or a trigger has no Lambda to size
            memory, timeout, ephemeral = _resolved(
                {"compute": manifest["compute"]}, node_type=str(path)
            )
            if not (128 <= memory <= 10240 and 1 <= timeout <= 900 and 512 <= ephemeral <= 10240):
                offenders[str(path)] = (memory, timeout, ephemeral)
        assert not offenders, offenders


# ===========================================================================
# The vCPU ladder
# ===========================================================================
#
# Lambda allocates CPU strictly in proportion to memory: 1,769 MB is exactly one
# vCPU, scaling linearly either side. The VCPU_* rungs therefore name what a node
# actually gets, and a rung whose name overstates its allocation is worse than no
# rung at all — a node author would pick it expecting parallelism and get
# time-slicing.
#
# (Lives in the pipelines suite rather than beside the enum in tests/nodes:
# backend domains import siblings flat and run one process per domain, so a nodes
# test cannot import the pipelines deploy handler.)

_ONE_VCPU_MB = 1769


class TestTheVcpuLadder:
    RUNGS = [("VCPU_1", 1), ("VCPU_2", 2), ("VCPU_4", 4), ("VCPU_6", 6)]

    def test_every_rung_exists(self):
        from shared_utilities.compute_sizing import PROFILE_SIZING as _PROFILE_SIZING

        for name, _cores in self.RUNGS:
            assert name in _PROFILE_SIZING, name
        assert "LIGHT" in _PROFILE_SIZING

    def test_memory_ascends_with_the_name(self):
        from shared_utilities.compute_sizing import PROFILE_SIZING as _PROFILE_SIZING

        memories = [_PROFILE_SIZING[name][0] for name, _ in self.RUNGS]
        assert memories == sorted(memories)

    @pytest.mark.parametrize(("name", "cores"), [("VCPU_1", 1), ("VCPU_2", 2), ("VCPU_4", 4)])
    def test_a_rung_delivers_the_cores_it_names(self, name, cores):
        from shared_utilities.compute_sizing import PROFILE_SIZING as _PROFILE_SIZING

        assert _PROFILE_SIZING[name][0] == _ONE_VCPU_MB * cores

    def test_vcpu_6_is_the_memory_ceiling_and_falls_short_of_its_name(self):
        """10,240 MB is Lambda's maximum and is ~5.79 vCPU, not 6 — the ceiling is
        not a whole multiple of 1,769. This rung is named for the ~6 cores it
        approaches, and this test records that the shortfall is deliberate rather
        than an arithmetic slip in the table."""
        from shared_utilities.compute_sizing import PROFILE_SIZING as _PROFILE_SIZING

        memory = _PROFILE_SIZING["VCPU_6"][0]
        assert memory == 10240
        assert memory < _ONE_VCPU_MB * 6
        assert round(memory / _ONE_VCPU_MB, 2) == 5.79

    def test_no_ladder_rung_carries_an_api_gateway_timeout(self):
        """35 s is API Gateway's 29 s limit plus buffer. A node is invoked by Step
        Functions and a worker by SQS/EventBridge; inheriting that number is the
        mistake this ladder exists to stop making."""
        from shared_utilities.compute_sizing import PROFILE_SIZING as _PROFILE_SIZING

        for name in [n for n, _ in self.RUNGS] + ["LIGHT"]:
            assert _PROFILE_SIZING[name][1] != 35, name

    def test_real_parallelism_starts_at_vcpu_2(self):
        """Below a full core Lambda time-slices, so concurrent work interleaves
        rather than running at once. VCPU_1 is the first rung that is not
        time-sliced; VCPU_2 is the first with two threads to actually use."""
        from shared_utilities.compute_sizing import PROFILE_SIZING as _PROFILE_SIZING

        assert _PROFILE_SIZING["VCPU_1"][0] == _ONE_VCPU_MB
        assert _PROFILE_SIZING["VCPU_2"][0] >= _ONE_VCPU_MB * 2
        assert _PROFILE_SIZING["LIGHT"][0] < _ONE_VCPU_MB
        assert _PROFILE_SIZING["BACKGROUND"][0] < _ONE_VCPU_MB

    def test_the_ladder_gives_a_full_vcpu_without_an_api_timeout(self):
        """The gap that made this necessary: before VCPU_1 the only way to reach a
        full vCPU was API_PARALLEL, so asking for CPU meant also accepting a 35 s
        API-shaped timeout — and the only alternative was HEAVY at 4 GB."""
        from shared_utilities.compute_sizing import PROFILE_SIZING as _PROFILE_SIZING

        memory, timeout, _ = _PROFILE_SIZING["VCPU_1"]
        assert memory >= _ONE_VCPU_MB
        assert timeout >= 300


# ===========================================================================
# No first-party node may sit on an API-shaped profile
# ===========================================================================


class TestNoFirstPartyNodeDeclaresAnApiProfile:
    """``API`` and ``API_PARALLEL`` are for API Gateway handlers, not nodes.

    Their 35 s timeout is not a workload judgement — it is API Gateway's 29 s
    integration limit plus buffer. A pipeline node is invoked by Step Functions,
    which has no such ceiling, so inheriting that number is meaningless at best.
    At worst it is a cap: a node needing 36 s dies for a reason that has nothing
    to do with it.

    20 node manifests were on ``API`` and 4 on ``API_PARALLEL``. The three
    analysis planners among them (`frame-extract-plan`, `shot-plan`, `face-plan`)
    were running at 0.29 vCPU and spending ~8 s per fresh container on boto3
    client construction, credential resolution and TLS handshakes.

    Both values stay LEGAL in the enum so a third-party node already declaring
    one still resolves to real sizing instead of falling back silently — this test
    constrains the manifests in this repository, which is where the mistake was
    made and where it can be prevented.
    """

    FORBIDDEN = {"API", "API_PARALLEL"}

    @staticmethod
    def _manifests():
        import json
        import pathlib

        root = pathlib.Path(__file__).resolve().parents[3] / "extensions" / "nodes"
        for path in sorted(root.glob("*/*/node-manifest.json")):
            yield path, json.loads(path.read_text())

    def test_manifests_were_found(self):
        """Guards the test: a bad glob would make the assertion vacuous."""
        assert len(list(self._manifests())) > 50

    def test_no_manifest_declares_an_api_profile(self):
        offenders = {
            str(path.relative_to(path.parents[3])): manifest.get("lambda_profile")
            for path, manifest in self._manifests()
            if manifest.get("lambda_profile") in self.FORBIDDEN
        }
        assert not offenders, (
            "these nodes declare an API-shaped profile; pick a rung of the vCPU "
            f"ladder instead (LIGHT / BACKGROUND / VCPU_1 / VCPU_2 / VCPU_4 / "
            f"VCPU_6): {offenders}"
        )

    def test_every_declared_profile_is_known(self):
        """A typo'd profile resolves to BACKGROUND with only a log line to say so,
        which is how API_PARALLEL was silently mis-sized for as long as it was."""
        from shared_utilities.compute_sizing import PROFILE_SIZING as _PROFILE_SIZING

        offenders = {
            str(path.relative_to(path.parents[3])): manifest["lambda_profile"]
            for path, manifest in self._manifests()
            if manifest.get("lambda_profile") and manifest["lambda_profile"] not in _PROFILE_SIZING
        }
        assert not offenders, offenders

    def test_the_analysis_planners_get_a_full_vcpu(self):
        """The measured case, pinned so a future edit cannot quietly undo it.

        These three are ~10 s states whose work is client setup and one or two
        HTTP round trips. At 0.29 vCPU that setup dominated; a full core is the
        cheapest available fix and Lambda bills GB-ms, so a change that more than
        halves duration is roughly cost-neutral.
        """
        wanted = {"frame-extract-plan", "shot-plan", "face-plan"}
        seen = {}
        for path, manifest in self._manifests():
            node_id = path.parents[1].name
            if node_id in wanted:
                memory, _timeout, _tmp = _resolved(manifest, node_type=node_id)
                seen[node_id] = memory
        assert set(seen) == wanted, f"planner manifests not found: {wanted - set(seen)}"
        for node_id, memory in seen.items():
            assert memory >= 1769, f"{node_id} is below one full vCPU at {memory} MB"

    def test_every_node_keeps_the_timeout_it_declares(self):
        """Moving these nodes between profiles must not silently change their
        deadlines. Every node that declares a timeout inside Lambda's range must
        get exactly that, whatever profile it sits on — which is what made the
        profile migration a pure memory change.
        """
        mismatches = {}
        for path, manifest in self._manifests():
            declared = manifest.get("default_timeout_seconds")
            if not isinstance(declared, int) or not (1 <= declared <= 900):
                continue
            _memory, timeout, _tmp = _resolved(manifest, node_type=str(path))
            if timeout != declared:
                mismatches[path.parents[1].name] = {"declared": declared, "got": timeout}
        assert not mismatches, mismatches
