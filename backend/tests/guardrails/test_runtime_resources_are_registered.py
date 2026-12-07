"""Guardrail: every AWS resource created at RUNTIME must be registered for teardown.

WHY THIS IS A GUARDRAIL AND NOT A CONVENTION
--------------------------------------------
Media Lake services provision real AWS resources from Lambda code — per-pipeline
IAM roles and state machines, per-connector queues and rules, per-tenant
Rekognition collections, per-index vector indexes. CloudFormation does not own
any of them, so ``cdk destroy`` cannot delete them. The only thing that can is
the DeprovisionStack sweeper, and it can only delete what a service RECORDED via
``shared_utilities.runtime_registry.RuntimeResourceRegistry``.

Registration is a single best-effort call wrapped in ``except Exception``, which
makes forgetting it completely silent: the resource is created, the deploy
succeeds, the tests pass, and the omission surfaces months later as an orphaned
resource still costing money — or as a CloudFormation stack that cannot be
deleted because a runtime role still pins a permissions-boundary policy.

Every gap found in the teardown audit was of exactly that shape. This test makes
the omission fail in CI at the moment it is introduced instead.

WHAT IT CHECKS
--------------
For every creation API in :data:`CREATION_APIS`, the owning service must register
the corresponding :class:`ResourceType` somewhere in its own source tree. Both
sides are found by AST, so a renamed helper or a moved call site cannot fool it.

The check is per-(service, resource type), not per-service, so a service that
registers its Lambdas but forgets its queues still fails.

EXEMPTIONS
----------
:data:`EXEMPTIONS` is an explicit allowlist keyed by ``(service, api)`` with a
written reason. It follows the ceiling convention used by
``scripts/ci/backend-domain-tests.sh``: an entry may be REMOVED once the gap is
closed, but adding one is a decision that has to be justified in review, not a
formality. The reasons fall into four legitimate categories, and anything else
should be treated as a bug rather than an exemption:

1. **CloudFormation owns it.** The call is inside a CFN custom-resource handler,
   so CloudFormation drives create AND delete.
2. **The parent's deletion cascades.** Deleting the recorded parent removes the
   child (a log group's subscription filters; a state machine's versions and
   aliases; an OpenSearch index inside a domain).
3. **Cross-account/region, deliberately deferred.** Satellite provisioning
   creates resources in other accounts through ``sts:assume_role``. The sweeper
   holds single-account credentials and cannot reach them at all, so a registry
   row would be a row it can only fail on. These need the satellite decommission
   path, tracked separately.
4. **Created and destroyed inside one invocation.** The call is paired with a delete in a
   ``finally``, so the resource does not outlive the request on any normal path. Note what this
   category does NOT claim: an invocation killed by timeout or OOM skips the ``finally`` and the
   resource leaks. Such a leak is covered by the ACCOUNT-level ``cicd/medialake-cleanup.yaml``
   backstop (which matches on the ``{prefix}-{environment}-`` name glob), not by the registry
   sweeper — the sweeper only deletes rows that exist. An entry here therefore has to name a
   prefixed physical id.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

# backend/tests/guardrails/<this file> -> parents[3] is the repo root.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
BACKEND_SRC = REPO_ROOT / "backend" / "src"
#: Pipeline node handlers. A SECOND scan root, because they are separately packaged Lambdas
#: with their own boto3 clients and the ``shared_utils`` layer available — so a node can create
#: a runtime resource exactly as a backend service can, and until this was added a node doing so
#: passed CI silently. The whole tier was invisible to the guardrail that exists to catch this.
NODES_SRC = REPO_ROOT / "extensions" / "nodes"
#: Every root scanned, longest-first so ``_root_of`` cannot match a prefix of another root.
# The agent runtimes (extensions/agents/*/<version>/src) create AWS resources only
# through the API; scanning them keeps it that way (team Testing Posture).
AGENTS_EXT_SRC = REPO_ROOT / "extensions" / "agents"
SCAN_ROOTS = (BACKEND_SRC, NODES_SRC, AGENTS_EXT_SRC)

#: boto3 method name -> the ``ResourceType`` value a producer must register.
#:
#: Keyed on the METHOD name alone because the client is usually built by a lazy
#: factory (``self._events``, ``_get_scheduler_client()``), so the receiver is not
#: statically resolvable. That is deliberately over-inclusive: a false positive is
#: one allowlist entry with a reason, whereas a false negative is an orphaned
#: resource nobody discovers.
CREATION_APIS: dict[str, str] = {
    # Compute
    "create_function": "lambda",
    "create_event_source_mapping": "event_source_mapping",
    "create_state_machine": "state_machine",
    "register_task_definition": "ecs_task_definition",
    # Messaging / eventing
    "create_queue": "sqs_queue",
    "put_rule": "eventbridge_rule",
    "create_subscriber": "eventsv2_subscriber",
    "create_schedule": "scheduler_schedule",
    # Identity
    "create_role": "iam_role",
    "create_policy": "iam_policy",
    # Observability
    "put_metric_alarm": "cloudwatch_alarm",
    "create_log_group": "log_group",
    # Storage / data
    "put_bucket_inventory_configuration": "s3_inventory_config",
    "put_bucket_lifecycle_configuration": "s3_lifecycle_rule",
    "create_secret": "secret",
    # ML / search
    "create_collection": "rekognition_collection",
    "create_index": "vector_index",
    "create_knowledge_base": "bedrock_knowledge_base",
    "create_data_source": "bedrock_data_source",
    # Model serving. Deployment-wide rows,
    # registered under the PLATFORM tenant by the model worker. An endpoint bills
    # per instance-hour, so an unregistered one is the costliest orphan possible.
    "create_model": "sagemaker_model",
    "create_endpoint_config": "sagemaker_endpoint_config",
    "create_endpoint": "sagemaker_endpoint",
    "register_scalable_target": "autoscaling_target",
    # Scaling policies are children of the scalable target: deleting the
    # registered target removes them, so the policy maps to the target's type.
    "put_scaling_policy": "autoscaling_target",
    # AgentCore: ToolRegistry's MCP server targets and credential providers.
    "create_gateway_target": "gateway_target",
    "create_api_key_credential_provider": "credential_provider",
    "create_oauth2_credential_provider": "credential_provider",
}

#: Receiver names that are never AWS clients. Needed because the check keys on the
#: METHOD name, and several domain methods collide with boto3 ones —
#: ``self._repo.create_collection`` is a DynamoDB write for the *collections*
#: domain, and ``repository.put_rule`` stores a collection RULE row, neither of
#: which is an EventBridge rule or a Rekognition collection. Exempting those
#: services would have been a lie (they create no AWS resource at all), so the
#: matcher excludes the receiver instead.
NON_AWS_RECEIVERS: frozenset[str] = frozenset(
    {
        "repo",
        "_repo",
        "repository",
        "_repository",
        "service",
        "_service",
        "svc",
        "store",
        "_store",
        "table",
        "_table",
    }
)

#: Directories whose contents cannot legally hold an AWS call at all.
#:
#: ``domain/`` is the load-bearing one: AGENTS.md backend rule 1 forbids AWS
#: imports in the domain layer, and a separate architecture test enforces it. So a
#: ``create_*`` there is by definition a domain method, not a boto3 call. Relying
#: on that existing invariant is what keeps this exclusion principled rather than
#: a convenient way to hide findings.
EXCLUDED_DIRS: frozenset[str] = frozenset({"domain"})

#: Shared reason for the cross-account satellite deferral (category 3).
_SATELLITE = (
    "Satellite provisioning runs in ANOTHER account via sts:assume_role. The "
    "sweeper holds single-account credentials and cannot delete there, so a "
    "registry row could only ever fail. Needs the satellite decommission path "
    "(config/workers/satellite_manager/decommission.py), tracked separately."
)

#: ``(service, api)`` -> why the service legitimately does not register it.
#:
#: A reason is mandatory. See the module docstring for the only three categories
#: that qualify.
EXEMPTIONS: dict[tuple[str, str], str] = {
    # --- 1. CloudFormation owns the lifecycle -----------------------------
    ("media", "create_secret"): (
        "signing_key_provisioner is a CloudFormation custom resource: _on_delete "
        "removes the key group and public key, so CloudFormation drives teardown."
    ),
    ("deprovision", "create_role"): (
        "The sweeper itself is CDK-defined; nothing inside it provisions at runtime."
    ),
    # --- 2. The recorded parent's deletion cascades ------------------------
    # (none currently — OpenSearch indexes were the last entry here, and the
    # S3 VECTOR indexes that share the create_index API are now registered, so
    # the pair is checked rather than exempted.)
    # --- 3. Cross-account satellites, deliberately deferred ---------------
    # The satellite's own pipeline-data bucket gets its lifecycle rules at creation
    # (async_job_provisioner); the bucket and its rules are decommissioned with the
    # satellite. Newly recognised as a creating call by the s3_lifecycle_rule mapping.
    ("config", "put_bucket_lifecycle_configuration"): _SATELLITE,
    ("config", "put_metric_alarm"): _SATELLITE,
    ("config", "create_secret"): _SATELLITE,
    # Name collision, not a SageMaker endpoint. connectors/api/webhook_flow.py calls
    # ``endpoints.create_endpoint`` — an HTTP POST to the config webhook-endpoint
    # registry, which owns and tears down the ingress (``delete_endpoint`` on the same
    # path). The connectors service creates no AWS resource here; the guardrail's
    # method-name map cannot tell it from boto3 ``sagemaker.create_endpoint``.
    ("connectors", "create_endpoint"): (
        "connectors/api/webhook_flow.py::endpoints.create_endpoint is an HTTP call to the "
        "config webhook-endpoint registry (which owns teardown), not boto3 "
        "sagemaker.create_endpoint; no AWS resource is created in the connectors service."
    ),
    # --- 4. Created and destroyed inside one invocation --------------------
    ("face-cluster", "create_collection"): (
        "face-cluster builds a TRANSIENT Rekognition collection per run — "
        "'{prefix}-{env}-transient-{run}', disjoint from the tenant '…-t-*' pattern — indexes "
        "the run's face crops into it, searches it, and deletes it in a `finally` that runs on "
        "the failure path too. It is never intended to outlive the invocation, so a registry "
        "row would be written and deleted within the same request. An invocation KILLED by "
        "timeout or OOM does skip the `finally`; that leak is caught by the account-level "
        "cicd/medialake-cleanup.yaml sweep, which holds rekognition:DeleteCollection and "
        "matches the '{prefix}-{env}-' glob. The node's own comment claiming 'the sweeper is "
        "the backstop' was wrong about WHICH sweeper and has been corrected. The entities "
        "sweeper's pass 2 also reaps '…-transient-*' collections older than 24 h. This "
        "exemption covers the RELEASED versions (<= 1.1.3) only: face-cluster 1.2.0 and later "
        "never call CreateCollection, they ask POST /entities/faces/transient-collections, "
        "which registers every collection (person-faces)."
    ),
}

#: Files whose creation calls are cross-account satellite provisioning. Matched by
#: path suffix. Same deferral as the ``config`` exemptions above, but these live
#: inside services that DO register their same-account resources, so exempting the
#: whole (service, api) pair would blind the check to a real same-account gap.
SATELLITE_FILES: tuple[str, ...] = (
    "connectors/infra/cross_account_connector.py",
    "pipelines/infra/satellite_pipeline_provisioner.py",
    "pipelines/infra/cross_account_secrets.py",
)

#: Inline escape hatch for a single call site. Requires a reason on the line.
PRAGMA = "# noqa: RUNTIME-REGISTER"


def _root_of(path: pathlib.Path) -> pathlib.Path:
    """The scan root this file lives under."""
    for root in SCAN_ROOTS:
        if root in path.parents:
            return root
    raise AssertionError(f"{path} is under no scan root")


def _service_of(path: pathlib.Path) -> str:
    """Owning service = the first path segment under the file's scan root.

    Under ``backend/src`` that is the domain (``pipelines``, ``entities``). Under
    ``extensions/nodes`` it is the node name (``face-cluster``), which is the right identity for
    the same reason: it is the unit that owns its own registration.
    """
    return path.relative_to(_root_of(path)).parts[0]


def _is_satellite(path: pathlib.Path) -> bool:
    """True when the file is cross-account satellite provisioning.

    Exact match on the full path relative to ``backend/src``, because
    SATELLITE_FILES already lists full relative paths. Earlier versions also
    accepted a suffix match, which widened the exemption to paths nobody listed —
    the opposite of what an allowlist is for. A guardrail that over-exempts is
    worse than no guardrail, because it reads as coverage.
    """
    if BACKEND_SRC not in path.parents:
        return False
    return path.relative_to(BACKEND_SRC).as_posix() in SATELLITE_FILES


def _source_files() -> list[pathlib.Path]:
    return [
        p
        for root in SCAN_ROOTS
        for p in root.rglob("*.py")
        # Vendored virtualenvs (the custom authorizer ships its own) and the
        # deliberately-not-copied examples tree. `tests` excludes each node's own suite —
        # a fixture calling create_queue is not a producer.
        if ".venv" not in p.parts
        and "_examples" not in p.parts
        and "__pycache__" not in p.parts
        and "tests" not in p.parts
    ]


def _method_name(node: ast.Call) -> str | None:
    """Return the called METHOD name for ``x.y(...)``, else ``None``.

    Returns ``None`` when the receiver is a known non-AWS object (see
    :data:`NON_AWS_RECEIVERS`), so a domain repository sharing a boto3 method name
    is not mistaken for a resource creation.
    """
    if not isinstance(node.func, ast.Attribute):
        return None
    receiver = node.func.value
    # `repository.put_rule(...)`
    if isinstance(receiver, ast.Name) and receiver.id.lstrip("_") in NON_AWS_RECEIVERS:
        return None
    # `self._repo.put_rule(...)`
    if isinstance(receiver, ast.Attribute) and receiver.attr.lstrip("_") in NON_AWS_RECEIVERS:
        return None
    return node.func.attr


def _collect_creations() -> dict[tuple[str, str], list[str]]:
    """``(service, resource_type)`` -> ["file:line", ...] for every creation call."""
    creations: dict[tuple[str, str], list[str]] = {}
    for path in _source_files():
        if _is_satellite(path):
            continue
        if EXCLUDED_DIRS & set(path.relative_to(_root_of(path)).parts):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - a parse error is another test's job
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        service = _service_of(path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            method = _method_name(node)
            if method not in CREATION_APIS:
                continue
            line = lines[node.lineno - 1] if node.lineno - 1 < len(lines) else ""
            if PRAGMA in line:
                continue
            key = (service, CREATION_APIS[method])
            location = f"{path.relative_to(REPO_ROOT)}:{node.lineno}"
            creations.setdefault(key, []).append(location)
    return creations


def _collect_registrations() -> set[tuple[str, str]]:
    """``(service, resource_type)`` pairs the source registers.

    A registration is any ``ResourceType.X`` attribute access inside a service
    whose module also mentions ``runtime_registry``. Matching on the enum member
    rather than on the ``register(...)`` call keeps this robust to the ``_reg``
    helper indirection every producer uses.
    """
    registrations: set[tuple[str, str]] = set()
    for path in _source_files():
        text = path.read_text(encoding="utf-8")
        if "runtime_registry" not in text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:  # pragma: no cover
            continue
        service = _service_of(path)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "ResourceType"
            ):
                registrations.add((service, node.attr.lower()))
    return registrations


CREATIONS = _collect_creations()
REGISTRATIONS = _collect_registrations()


class TestEveryRuntimeResourceIsRegistered:
    """The core invariant: created at runtime => recorded for teardown."""

    @pytest.mark.parametrize(
        ("service", "resource_type"),
        sorted(CREATIONS.keys()),
        ids=lambda v: str(v),
    )
    def test_creation_has_matching_registration(self, service: str, resource_type: str) -> None:
        # Several APIs may map to one type (register_scalable_target and
        # put_scaling_policy both create autoscaling_target state), so an
        # exemption on ANY of them applies.
        apis = [a for a, rt in CREATION_APIS.items() if rt == resource_type]
        exempt = next((EXEMPTIONS[(service, a)] for a in apis if (service, a) in EXEMPTIONS), None)
        if exempt is not None:
            pytest.skip(f"exempt: {exempt}")

        locations = CREATIONS[(service, resource_type)]
        assert (service, resource_type) in REGISTRATIONS, (
            f"{service!r} creates a {resource_type!r} at runtime but never registers "
            f"it with RuntimeResourceRegistry, so nothing will ever delete it.\n"
            f"Created at:\n  " + "\n  ".join(locations) + "\n\n"
            f"Fix by registering it (see backend/src/pipelines/workers/deploy_pipeline/"
            f"handler.py::_register_runtime_resources), or add an EXEMPTIONS entry in "
            f"{pathlib.Path(__file__).name} with a reason that fits one of the four "
            f"documented categories."
        )


class TestGuardrailIntegrity:
    """The guardrail must not silently stop checking anything."""

    def test_every_creation_api_maps_to_a_known_resource_type(self) -> None:
        """A typo'd resource type would make the check unsatisfiable."""
        from shared_utilities.runtime_registry import ResourceType

        known = {rt.value for rt in ResourceType}
        unknown = {rt for rt in CREATION_APIS.values() if rt not in known}
        assert not unknown, (
            f"CREATION_APIS maps to resource types that ResourceType does not "
            f"declare: {sorted(unknown)}. Add them to the enum (with a deleter and "
            f"a DELETION_ORDER rank) or correct the mapping — as written, the "
            f"services creating them can never satisfy this guardrail."
        )

    def test_every_exemption_has_a_reason(self) -> None:
        empty = [key for key, reason in EXEMPTIONS.items() if not reason.strip()]
        assert not empty, f"EXEMPTIONS entries without a reason: {empty}"

    def test_no_stale_exemptions(self) -> None:
        """An exemption for something now registered must be removed.

        Same discipline as the KNOWN_FAILING ceiling in the CI scripts: the list
        may shrink but must not quietly rot. A stale entry would exempt a future
        regression in the same service.
        """
        stale = [
            (service, api)
            for (service, api) in EXEMPTIONS
            if (service, CREATION_APIS.get(api, "")) in REGISTRATIONS
        ]
        assert not stale, (
            f"These services now register the resource they are exempted for; "
            f"delete the EXEMPTIONS entries: {stale}"
        )

    def test_guardrail_actually_found_creation_sites(self) -> None:
        """A refactor that breaks the AST walk must fail loudly, not pass silently."""
        assert len(CREATIONS) >= 10, (
            f"Only {len(CREATIONS)} (service, resource_type) creation pairs found. "
            "The AST walk has probably stopped matching — a guardrail that finds "
            "nothing passes for the wrong reason."
        )


class TestModelServingCreationsAreChecked:
    """An unregistered SageMaker creation fails CI.

    No service calls these APIs yet, so the real-tree check cannot exercise them.
    This drives the same collectors over a synthetic service tree instead, which
    proves the mapping is live rather than merely declared.
    """

    _CREATE = (
        "def deploy(sm, aas):\n"
        "    sm.create_model(ModelName='ml2-dev-model-a')\n"
        "    sm.create_endpoint_config(EndpointConfigName='ml2-dev-model-a')\n"
        "    sm.create_endpoint(EndpointName='ml2-dev-model-a')\n"
        "    aas.register_scalable_target(ResourceId='endpoint/ml2-dev-model-a')\n"
        "    aas.put_scaling_policy(PolicyName='ml2-dev-model-a')\n"
    )
    _REGISTER = (
        "from shared_utilities.runtime_registry import ResourceType\n"
        "TYPES = (ResourceType.SAGEMAKER_MODEL, ResourceType.SAGEMAKER_ENDPOINT_CONFIG,\n"
        "         ResourceType.SAGEMAKER_ENDPOINT, ResourceType.AUTOSCALING_TARGET)\n"
    )
    _EXPECTED = {
        ("models", "sagemaker_model"),
        ("models", "sagemaker_endpoint_config"),
        ("models", "sagemaker_endpoint"),
        ("models", "autoscaling_target"),
    }

    def _tree(self, tmp_path, monkeypatch, *, register: bool):
        import sys

        module = sys.modules[__name__]
        src = tmp_path / "backend" / "src"
        worker = src / "models" / "workers" / "deploy"
        worker.mkdir(parents=True)
        (worker / "handler.py").write_text(self._CREATE, encoding="utf-8")
        if register:
            (worker / "registry.py").write_text(self._REGISTER, encoding="utf-8")
        monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(module, "BACKEND_SRC", src)
        monkeypatch.setattr(module, "SCAN_ROOTS", (src,))
        return _collect_creations(), _collect_registrations()

    def test_unregistered_creation_is_reported(self, tmp_path, monkeypatch) -> None:
        creations, registrations = self._tree(tmp_path, monkeypatch, register=False)
        assert set(creations) >= self._EXPECTED
        assert not (self._EXPECTED & registrations)

    def test_registered_creation_satisfies_the_check(self, tmp_path, monkeypatch) -> None:
        creations, registrations = self._tree(tmp_path, monkeypatch, register=True)
        assert set(creations) >= self._EXPECTED
        assert registrations >= self._EXPECTED
