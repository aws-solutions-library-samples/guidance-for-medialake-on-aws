"""Tests for the SFN target registry's caller-chosen registration id.

Tests are in-tree (alongside the route module), following
``pipelines/api/routes/test_toggle_pipeline.py``.

Unlike that module, ``sfn_targets`` binds its routes with decorators against an
``app`` imported from ``handler``, and reaches its repository through ``infra.*``
— bare module names that resolve only inside the Lambda bundle, where the
integrations directory is a sys.path root. At the repository root ``infra``
resolves to the CDK package instead, so the import fails.

Both are therefore stubbed in ``sys.modules`` before import, rather than
restructuring the route into a ``register_*_routes`` function (a refactor well
beyond the change under test) or relying on a per-domain sys.path that the
standard test session does not provide — the pre-existing in-tree route tests
do not pass in a plain session for exactly that reason, and a test that cannot
be collected protects nothing.

The stubs exist only to make the module importable. Every assertion below
exercises the real validator and the real request model.

Why: a shipped preset or template body names its target at authoring
time, before any environment exists, so a generated uuid4 id could never be
satisfied through the supported route.
"""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# Import shim — see the module docstring
# ---------------------------------------------------------------------------

if "handler" not in sys.modules:  # pragma: no cover - import-time scaffolding
    _stub = types.ModuleType("handler")
    _app = MagicMock()
    # The route decorators must return the decorated function unchanged, or the
    # module's functions become MagicMocks and nothing is testable.
    _app.post.side_effect = lambda *_a, **_k: lambda fn: fn
    _app.get.side_effect = lambda *_a, **_k: lambda fn: fn
    _app.delete.side_effect = lambda *_a, **_k: lambda fn: fn
    _tracer = MagicMock()
    _tracer.capture_method.side_effect = lambda fn: fn
    _stub.app = _app
    _stub.tracer = _tracer
    sys.modules["handler"] = _stub

if "infra.sfn_target_repository" not in sys.modules:  # pragma: no cover
    _infra = sys.modules.setdefault("infra", types.ModuleType("infra"))
    _repo_mod = types.ModuleType("infra.sfn_target_repository")

    class _SfnTargetConflictError(Exception): ...

    class _SfnTargetNotFoundError(Exception): ...

    _repo_mod.SfnTargetConflictError = _SfnTargetConflictError
    _repo_mod.SfnTargetNotFoundError = _SfnTargetNotFoundError
    _repo_mod.SfnTargetRepository = MagicMock
    sys.modules["infra.sfn_target_repository"] = _repo_mod
    _infra.sfn_target_repository = _repo_mod

if "infra.sfn_invoker_role" not in sys.modules:  # pragma: no cover
    _infra = sys.modules.setdefault("infra", types.ModuleType("infra"))
    _role_mod = types.ModuleType("infra.sfn_invoker_role")

    class _SfnInvokerRoleError(Exception): ...

    _role_mod.SfnInvokerRoleError = _SfnInvokerRoleError
    _role_mod.SfnInvokerRoleProvisioner = MagicMock
    sys.modules["infra.sfn_invoker_role"] = _role_mod
    _infra.sfn_invoker_role = _role_mod

# ``domain.sfn_slug`` is aliased to the REAL module rather than stubbed. It decides
# which state machine gets invoke rights, so a stub here would hollow out exactly the
# assertions that matter (see ``TestEnsureSfnTarget``). The bare ``domain`` name
# resolves to another domain's package at the repository root, hence the alias.
if "domain.sfn_slug" not in sys.modules:  # pragma: no cover
    import integrations.domain.sfn_slug as _real_slug

    _domain = sys.modules.setdefault("domain", types.ModuleType("domain"))
    sys.modules["domain.sfn_slug"] = _real_slug
    _domain.sfn_slug = _real_slug

from integrations.api.routes.sfn_targets import (  # noqa: E402
    EnsureSfnTargetRequest,
    RegisterSfnTargetRequest,
    _validate_target,
)

ACCOUNT = "123456789012"
ARN_SM = f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:my-machine"
ARN_ROLE = f"arn:aws:iam::{ACCOUNT}:role/ml2-dev-ext-sfn-invoker"


def _body(**overrides) -> RegisterSfnTargetRequest:
    payload = {
        "name": "Speech Diarization",
        "account_id": ACCOUNT,
        "state_machine_arn": ARN_SM,
        "role_arn": ARN_ROLE,
    }
    payload.update(overrides)
    return RegisterSfnTargetRequest(**payload)


class TestTargetIdIsOptional:
    def test_omitted_target_id_is_none(self):
        """Omitting it must stay valid — the route then generates a uuid4."""
        body = _body()
        assert body.target_id is None
        assert _validate_target(body) is None

    def test_slug_is_accepted(self):
        assert _validate_target(_body(target_id="speech-diarization")) is None

    def test_single_segment_slug_is_accepted(self):
        assert _validate_target(_body(target_id="diarization")) is None

    def test_digits_are_accepted(self):
        """The shipped presets use ids like `acme-speech-diarization`."""
        assert _validate_target(_body(target_id="acme-speech-diarization")) is None


class TestTargetIdRejectsAnythingButASlug:
    @pytest.mark.parametrize(
        "bad",
        [
            "Speech-Diarization",  # uppercase
            "speech_diarization",  # underscore
            "-speech",  # leading hyphen
            "speech-",  # trailing hyphen
            "speech--diarization",  # doubled hyphen
            "speech diarization",  # whitespace
            # `#` would forge a second key segment: the partition key is
            # TENANT#{tenant}#SFN_TARGET#{targetId}.
            "speech#diarization",
            "speech/diarization",  # would break the URL path
        ],
    )
    def test_rejected_with_a_message_naming_the_field(self, bad):
        reason = _validate_target(_body(target_id=bad))
        assert reason is not None
        assert "target_id" in reason


class TestRoleArnIsOptional:
    """Omitting it asks the platform to provision and maintain its own role.

    That is the step which removes the manual IAM work; supplying one still wins so
    an operator running a bespoke role is not forced onto the managed one.
    """

    def test_omitted_role_arn_is_valid(self):
        body = RegisterSfnTargetRequest(
            name="Speech Diarization",
            account_id=ACCOUNT,
            state_machine_arn=ARN_SM,
        )
        assert body.role_arn is None
        assert _validate_target(body) is None

    def test_supplied_role_arn_is_still_shape_checked(self):
        reason = _validate_target(_body(role_arn="not-an-arn"))
        assert reason == "role_arn is not a well-formed IAM role ARN"

    def test_supplied_role_arn_must_still_be_in_the_named_account(self):
        reason = _validate_target(_body(role_arn="arn:aws:iam::999999999999:role/r"))
        assert reason == "role_arn is not in the named account"


class TestExistingValidationStillApplies:
    """The new check must not shadow the account-binding guarantees."""

    def test_account_id_shape_still_checked(self):
        reason = _validate_target(_body(target_id="ok", account_id="12345"))
        assert reason is not None
        assert "account_id" in reason

    def test_state_machine_in_another_account_still_rejected(self):
        other = "999999999999"
        reason = _validate_target(
            _body(
                target_id="ok",
                state_machine_arn=f"arn:aws:states:us-east-1:{other}:stateMachine:m",
            )
        )
        assert reason == "state_machine_arn is not in the named account"

    def test_role_in_another_account_still_rejected(self):
        other = "999999999999"
        reason = _validate_target(_body(target_id="ok", role_arn=f"arn:aws:iam::{other}:role/r"))
        assert reason == "role_arn is not in the named account"

    def test_target_id_is_checked_before_the_arns(self):
        """A bad id and bad ARNs together must report the id.

        The id is the only field a caller can get wrong while believing the rest
        is fine, so it should not be masked by a downstream complaint.
        """
        reason = _validate_target(_body(target_id="BAD", account_id="nope"))
        assert reason is not None
        assert "target_id" in reason


# ---------------------------------------------------------------------------
# Implicit registration — POST /integrations/sfn-targets/ensure
# ---------------------------------------------------------------------------


def _machine(name: str) -> dict[str, str]:
    return {
        "state_machine_arn": f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:{name}",
        "name": name,
        "type": "STANDARD",
    }


class _Ctx:
    """Minimal request context — the two axes the route actually branches on."""

    def __init__(self, *, is_admin: bool = False, principal_type: str = "user") -> None:
        self.is_admin = is_admin
        self.principal_type = principal_type
        self.tenant_id = "default"
        self.user_id = "user-1"


def _call_ensure(
    monkeypatch,
    *,
    target_id: str = "speech-diarization",
    state_machine_name: str | None = None,
    ctx: _Ctx | None = None,
    existing: dict | None = None,
    machines: list[dict] | None = None,
    repo: MagicMock | None = None,
    provisioner: MagicMock | None = None,
):
    """Drive ``ensure_sfn_target`` with the collaborators stubbed at module level.

    Returns ``(response, repo, provisioner, synced)`` where ``synced`` records every
    ``_sync_invoker_policy`` call, so a test can assert that nothing was written.
    """
    from integrations.api.routes import sfn_targets as mod

    repo = repo or MagicMock()
    repo.get_by_id.return_value = existing
    provisioner = provisioner or MagicMock()
    provisioner.ensure_role.return_value = f"arn:aws:iam::{ACCOUNT}:role/ml2-dev-ext-sfn-invoker"

    synced: list[str] = []

    monkeypatch.setattr(mod, "get_current_context", lambda: ctx or _Ctx(is_admin=True))
    monkeypatch.setattr(
        mod,
        "parse_request_body",
        lambda _app, _model: EnsureSfnTargetRequest(
            target_id=target_id, state_machine_name=state_machine_name
        ),
    )
    monkeypatch.setattr(mod, "_get_repository", lambda: repo)
    monkeypatch.setattr(mod, "_get_provisioner", lambda: provisioner)
    monkeypatch.setattr(
        mod,
        "_list_account_state_machines",
        lambda: machines if machines is not None else [_machine("speech-diarization")],
    )
    monkeypatch.setattr(mod, "_account_id", lambda: ACCOUNT)
    monkeypatch.setattr(mod, "_sync_invoker_policy", lambda tenant: synced.append(tenant))
    monkeypatch.setattr(mod, "_emit_audit", lambda *_a, **_k: None)

    return mod.ensure_sfn_target(), repo, provisioner, synced


def _body_of(response) -> dict:
    import json

    return json.loads(response.body)


class TestPlatformMachinesAreNotOfferable:
    """Media Lake's own state machines must never be selectable as targets.

    A target is defined as a machine "in the tenant's own AWS account (not managed
    by Media Lake)", and platform-managed machines are all named
    ``{resource_prefix}-{environment}-*``.

    Without the filter, ``/candidates`` would list Media Lake's own machines
    (pipeline orchestrators, ``templates-import``, ``templates-rollback``,
    ``schema-migration``, ``validation`` and ``satellite-region-manager``) next to
    real targets. Selecting one would grant a pipeline
    ``StartExecution`` on a platform state machine, invocable with arbitrary input,
    and it would look like an ordinary dropdown choice.
    """

    @staticmethod
    def _sfn_stub(names):
        client = MagicMock()
        paginator = MagicMock()
        paginator.paginate.return_value = [
            {
                "stateMachines": [
                    {
                        "stateMachineArn": f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:{n}",
                        "name": n,
                        "type": "STANDARD",
                    }
                    for n in names
                ]
            }
        ]
        client.get_paginator.return_value = paginator
        return client

    def _listed(self, monkeypatch, names, prefix="ml2-dev"):
        from integrations.api.routes import sfn_targets as mod

        monkeypatch.setenv("STACK_PREFIX", prefix)
        monkeypatch.setattr(mod, "_get_sfn_client", lambda: self._sfn_stub(names))
        return [m["name"] for m in mod._list_account_state_machines()]

    def test_the_platform_s_own_machines_are_excluded(self, monkeypatch):
        listed = self._listed(
            monkeypatch,
            [
                "acmedemo-speech-diarization",
                "ml2-dev-pipeline-00000000-0000-0000-0000-000000000001",
                "ml2-dev-templates-import",
                "ml2-dev-schema-migration",
                "ml2-dev-validation",
                "acmedemo-face-recognition",
            ],
        )
        assert listed == ["acmedemo-speech-diarization", "acmedemo-face-recognition"]

    def test_a_genuinely_external_machine_survives(self, monkeypatch):
        assert self._listed(monkeypatch, ["customer-transcode"]) == ["customer-transcode"]

    def test_a_name_that_merely_contains_the_prefix_is_kept(self, monkeypatch):
        """The filter is a PREFIX test, not a substring test.

        A customer machine called ``legacy-ml2-dev-import`` is external and must not be
        hidden because our prefix appears somewhere inside its name.
        """
        assert self._listed(monkeypatch, ["legacy-ml2-dev-import"]) == ["legacy-ml2-dev-import"]

    def test_an_unset_prefix_fails_open_rather_than_filtering_everything(self, monkeypatch):
        """A bare ``-`` prefix must not match every name.

        Registration is gated regardless, and an empty picker is a worse failure than a
        long one — it looks like the feature is broken rather than noisy.
        """
        listed = self._listed(monkeypatch, ["ml2-dev-validation", "customer-x"], prefix="")
        assert listed == ["ml2-dev-validation", "customer-x"]

    def test_ensure_cannot_materialise_what_the_picker_cannot_offer(self, monkeypatch):
        """The two routes share one listing, deliberately.

        If the filter lived in the candidates route alone, an author could still type
        the platform machine's slug and ``/ensure`` would grant invoke on it.
        """
        response, repo, provisioner, synced = _call_ensure(
            monkeypatch,
            target_id="ml2-dev-templates-import",
            machines=[],  # the filtered listing is empty
        )
        assert response.status_code == 404
        repo.create.assert_not_called()
        provisioner.ensure_role.assert_not_called()
        assert synced == []


class TestEnsureAuthorization:
    def test_a_non_admin_human_is_refused(self, monkeypatch):
        """A JWT holder reaching this directly would be registering outside a pipeline.

        That is the admin POST route's job; this one exists for the deploy worker.
        """
        response, repo, provisioner, synced = _call_ensure(
            monkeypatch, ctx=_Ctx(is_admin=False, principal_type="user")
        )
        assert response.status_code == 403
        repo.create.assert_not_called()
        provisioner.ensure_role.assert_not_called()
        assert synced == []

    def test_an_internal_service_principal_is_allowed(self, monkeypatch):
        """The deploy worker is the primary caller and is not an admin."""
        response, repo, _prov, _synced = _call_ensure(
            monkeypatch, ctx=_Ctx(is_admin=False, principal_type="service")
        )
        assert response.status_code == 201
        repo.create.assert_called_once()

    def test_an_admin_is_allowed(self, monkeypatch):
        response, _repo, _prov, _synced = _call_ensure(monkeypatch, ctx=_Ctx(is_admin=True))
        assert response.status_code == 201


class TestEnsureIsIdempotentAndNeverOverwrites:
    def test_an_existing_registration_is_returned_untouched(self, monkeypatch):
        """The property that protects an explicitly registered target.

        ``acme-speech-diarization`` points at a machine named
        ``acmedemo-speech-diarization`` — the id does not slug from the name. If
        ensure re-derived it, an admin's deliberate registration would be silently
        re-pointed on the next deploy.
        """
        existing = {
            "target_id": "acme-speech-diarization",
            "name": "acmedemo-speech-diarization",
            "state_machine_arn": f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:acmedemo-speech-diarization",
            "role_arn": f"arn:aws:iam::{ACCOUNT}:role/bespoke",
            "status": "active",
            "registration_mode": "explicit",
        }
        response, repo, provisioner, synced = _call_ensure(
            monkeypatch,
            target_id="acme-speech-diarization",
            existing=existing,
            machines=[_machine("acme-speech-diarization")],
        )
        assert response.status_code == 200
        payload = _body_of(response)["data"]
        assert payload["created"] is False
        assert payload["roleArn"].endswith("/bespoke")
        repo.create.assert_not_called()
        provisioner.ensure_role.assert_not_called()
        # Nothing written means no policy churn on every redeploy either.
        assert synced == []

    def test_a_revoked_registration_is_not_reactivated(self, monkeypatch):
        """Revocation must outlast a redeploy, or the admin lever is decorative."""
        existing = {
            "target_id": "speech-diarization",
            "name": "speech-diarization",
            "status": "inactive",
            "registration_mode": "implicit",
        }
        response, repo, _prov, synced = _call_ensure(monkeypatch, existing=existing)
        assert response.status_code == 200
        assert _body_of(response)["data"]["status"] == "inactive"
        repo.create.assert_not_called()
        assert synced == []

    def test_losing_a_creation_race_is_not_an_error(self, monkeypatch):
        """Two concurrent deploys derive the same row; the loser reports success."""
        from infra.sfn_target_repository import SfnTargetConflictError

        repo = MagicMock()
        repo.get_by_id.side_effect = [None, {"target_id": "speech-diarization", "status": "active"}]
        repo.create.side_effect = SfnTargetConflictError("speech-diarization")

        response, _repo, _prov, synced = _call_ensure(monkeypatch, repo=repo)
        assert response.status_code == 200
        assert _body_of(response)["data"]["created"] is False
        # The winner synced the policy; the loser must not re-derive it.
        assert synced == []


class TestEnsureResolution:
    def test_creates_from_a_machine_in_this_account(self, monkeypatch):
        response, repo, provisioner, synced = _call_ensure(
            monkeypatch, machines=[_machine("speech-diarization"), _machine("other")]
        )
        assert response.status_code == 201
        written = repo.create.call_args[0][0]
        assert written["target_id"] == "speech-diarization"
        assert written["name"] == "speech-diarization"
        assert written["state_machine_arn"].endswith(":stateMachine:speech-diarization")
        assert written["registration_mode"] == "implicit"
        assert written["status"] == "active"
        provisioner.ensure_role.assert_called_once()
        assert synced == ["default"]

    def test_matches_a_machine_whose_name_needed_slugging(self, monkeypatch):
        response, repo, _prov, _synced = _call_ensure(
            monkeypatch, machines=[_machine("Speech Diarization")]
        )
        assert response.status_code == 201
        assert repo.create.call_args[0][0]["name"] == "Speech Diarization"

    def test_a_machine_absent_from_this_account_is_404_not_a_guess(self, monkeypatch):
        """Cross-account is unchanged: it cannot be reached implicitly at all."""
        response, repo, provisioner, synced = _call_ensure(
            monkeypatch, machines=[_machine("something-else")]
        )
        assert response.status_code == 404
        assert _body_of(response)["error"]["code"] == "SFN_TARGET_NOT_FOUND"
        repo.create.assert_not_called()
        provisioner.ensure_role.assert_not_called()
        assert synced == []

    def test_ambiguous_names_are_refused_rather_than_resolved(self, monkeypatch):
        """The security-relevant case: never grant invoke on an unintended machine."""
        response, repo, provisioner, synced = _call_ensure(
            monkeypatch,
            machines=[_machine("Speech_Diarization"), _machine("Speech-Diarization")],
        )
        assert response.status_code == 409
        assert _body_of(response)["error"]["code"] == "SFN_TARGET_AMBIGUOUS"
        repo.create.assert_not_called()
        provisioner.ensure_role.assert_not_called()
        assert synced == []

    def test_a_name_cross_check_that_disagrees_is_refused(self, monkeypatch):
        """Guards against a slug collision appearing after the author chose."""
        response, repo, _prov, synced = _call_ensure(
            monkeypatch,
            state_machine_name="Some Other Machine",
            machines=[_machine("speech-diarization")],
        )
        assert response.status_code == 409
        assert _body_of(response)["error"]["code"] == "SFN_TARGET_NAME_MISMATCH"
        repo.create.assert_not_called()
        assert synced == []

    def test_a_matching_name_cross_check_passes(self, monkeypatch):
        response, _repo, _prov, _synced = _call_ensure(
            monkeypatch,
            state_machine_name="speech-diarization",
            machines=[_machine("speech-diarization")],
        )
        assert response.status_code == 201

    def test_a_non_slug_target_id_is_rejected_before_any_aws_call(self, monkeypatch):
        response, repo, provisioner, synced = _call_ensure(monkeypatch, target_id="Bad_Id")
        assert response.status_code == 400
        repo.get_by_id.assert_not_called()
        provisioner.ensure_role.assert_not_called()
        assert synced == []

    def test_the_policy_is_synced_only_after_the_row_exists(self, monkeypatch):
        """Order matters: the policy is DERIVED from the registry, not patched.

        Syncing first would produce a policy that omits the target being registered.
        """
        order: list[str] = []
        repo = MagicMock()
        repo.get_by_id.return_value = None
        repo.create.side_effect = lambda _t: order.append("create")

        from integrations.api.routes import sfn_targets as mod

        monkeypatch.setattr(mod, "get_current_context", lambda: _Ctx(is_admin=True))
        monkeypatch.setattr(
            mod,
            "parse_request_body",
            lambda _a, _m: EnsureSfnTargetRequest(
                target_id="speech-diarization", state_machine_name=None
            ),
        )
        monkeypatch.setattr(mod, "_get_repository", lambda: repo)
        monkeypatch.setattr(mod, "_get_provisioner", MagicMock())
        monkeypatch.setattr(
            mod, "_list_account_state_machines", lambda: [_machine("speech-diarization")]
        )
        monkeypatch.setattr(mod, "_account_id", lambda: ACCOUNT)
        monkeypatch.setattr(mod, "_sync_invoker_policy", lambda _t: order.append("sync"))
        monkeypatch.setattr(mod, "_emit_audit", lambda *_a, **_k: None)

        mod.ensure_sfn_target()
        assert order == ["create", "sync"]


class TestEnsureRequestModel:
    def test_target_id_is_required(self):
        with pytest.raises(Exception):  # noqa: B017 — pydantic ValidationError
            EnsureSfnTargetRequest()

    def test_state_machine_name_is_optional(self):
        assert EnsureSfnTargetRequest(target_id="a-b").state_machine_name is None

    def test_the_wire_key_is_snake_case(self):
        """The contract the pipelines gateway has to match.

        ``parse_request_body`` calls ``model_validate`` on the raw body and performs no
        case conversion, so this route family takes snake_case IN even though
        ``json_response`` camelCases everything OUT. Asserting it here because the
        mismatch cost a real bug: the gateway first sent ``targetId``, which binds to
        nothing and produces a 400 for a missing ``target_id`` — visible only on a live
        deploy, and looking like an authorization problem.
        """
        assert EnsureSfnTargetRequest.model_validate({"target_id": "a-b"}).target_id == "a-b"
        with pytest.raises(Exception):  # noqa: B017 — pydantic ValidationError
            EnsureSfnTargetRequest.model_validate({"targetId": "a-b"})

    def test_the_register_route_uses_the_same_convention(self):
        """Both bodies on this route family must agree, or one of them is a trap."""
        assert "target_id" in RegisterSfnTargetRequest.model_fields
        assert "targetId" not in RegisterSfnTargetRequest.model_fields


# ---------------------------------------------------------------------------
# _sync_invoker_policy — derived from the WHOLE registry, not one tenant's slice
# ---------------------------------------------------------------------------


class TestInvokerPolicyIsDerivedFromEveryTenant:
    """The invoker role is per-DEPLOYMENT; its policy must be derived per-deployment.

    ``sync_targets`` REPLACES the inline policy with what it is given. Deriving that
    input from ``list_by_tenant`` therefore made every registry mutation rewrite the
    shared role's policy to the mutating tenant's targets alone: tenant B's first
    registration deleted tenant A's statements, and tenant A revoking its last
    target deleted the policy outright — tenant B's running pipelines lose
    ``states:StartExecution`` mid-flight, with nothing in either tenant's audit
    trail to explain it.
    """

    def _sync(self, monkeypatch, targets: list[dict]) -> list[list[str]]:
        from integrations.api.routes import sfn_targets as mod

        repo = MagicMock()
        repo.list_all.return_value = targets
        provisioner = MagicMock()
        monkeypatch.setattr(mod, "_get_repository", lambda: repo)
        monkeypatch.setattr(mod, "_get_provisioner", lambda: provisioner)

        mod._sync_invoker_policy("tenant-a")
        return [list(call.args[0]) for call in provisioner.sync_targets.call_args_list]

    def test_another_tenants_active_target_survives_this_tenants_mutation(self, monkeypatch):
        arn_a = f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:tenant-a-machine"
        arn_b = f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:tenant-b-machine"
        synced = self._sync(
            monkeypatch,
            [
                {"tenant_id": "tenant-a", "state_machine_arn": arn_a, "status": "active"},
                {"tenant_id": "tenant-b", "state_machine_arn": arn_b, "status": "active"},
            ],
        )
        assert synced == [[arn_a, arn_b]]

    def test_inactive_targets_are_withheld_whoever_owns_them(self, monkeypatch):
        arn_b = f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:tenant-b-machine"
        synced = self._sync(
            monkeypatch,
            [
                {
                    "tenant_id": "tenant-a",
                    "state_machine_arn": f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:revoked",
                    "status": "inactive",
                },
                {"tenant_id": "tenant-b", "state_machine_arn": arn_b, "status": "active"},
            ],
        )
        assert synced == [[arn_b]]

    def test_the_read_is_the_cross_tenant_one(self, monkeypatch):
        """Pin the collaborator, not just the outcome.

        ``list_by_tenant`` returning the right rows for the mutating tenant would
        make the tests above pass in a single-tenant fixture while the deployed
        behaviour still destroyed the other tenants' statements.
        """
        from integrations.api.routes import sfn_targets as mod

        repo = MagicMock()
        repo.list_all.return_value = []
        monkeypatch.setattr(mod, "_get_repository", lambda: repo)
        monkeypatch.setattr(mod, "_get_provisioner", lambda: MagicMock())

        mod._sync_invoker_policy("tenant-a")
        repo.list_all.assert_called_once_with()
        repo.list_by_tenant.assert_not_called()
