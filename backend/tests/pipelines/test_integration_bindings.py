"""Deploy-time integration bindings: resolution, checks, env, and per-node grants."""

from __future__ import annotations

import json
import uuid
from typing import Any
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False
    mock_aws = None

from tests.pipelines._deploy_env import (
    ACCOUNT_ID,
    ENVIRONMENT,
    RESOURCE_PREFIX,
    build_deploy_env,
    make_action_node,
    make_edge,
    make_pipeline,
    make_trigger_node,
)

TENANT = "tenant-a"
SECRET_ARN = (
    f"arn:aws:secretsmanager:us-east-1:{ACCOUNT_ID}:secret:"
    f"{RESOURCE_PREFIX}-{ENVIRONMENT}/{TENANT}/integration/int-1-AbCdEf"
)
OTHER_TENANT_ARN = SECRET_ARN.replace(f"/{TENANT}/", "/tenant-b/")


def _field(name: str = "europeanaIntegration", **overrides: Any) -> dict[str, Any]:
    spec = {
        "name": name,
        "type": "integration_reference",
        "required": False,
        "integration_type": "pipeline_node",
        "provider": "europeana",
        "auth_methods": ["api_key"],
        "hosts": ["api.europeana.eu"],
    }
    spec.update(overrides)
    return spec


def _defn(*fields: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    definition = {"runtime": "python3.13", "execution_pattern": "lambda", "fields": list(fields)}
    definition.update(overrides)
    return definition


def _node(instance_id: str = "n_1", alias: str = "portrait", config: dict | None = None) -> Any:
    node = make_action_node(instance_id, alias=alias, node_type="resolve-person-portrait")
    return node.model_copy(update={"configuration": dict(config or {})})


def _resolved(**overrides: Any) -> Any:
    from infra.integrations_gateway import ResolvedIntegration

    values = {
        "integration_id": "int-1",
        "secret_arn": SECRET_ARN,
        "status": "active",
        "auth_method": "api_key",
        "provider": "europeana",
    }
    values.update(overrides)
    return ResolvedIntegration(**values)


def _gateway(**overrides: Any) -> MagicMock:
    gateway = MagicMock()
    gateway.resolve.return_value = _resolved(**overrides)
    return gateway


def _resolve(nodes: list[Any], definitions: dict[str, Any], gateway: Any) -> Any:
    from pipelines.workers.deploy_pipeline.integration_bindings import resolve_bindings

    return resolve_bindings(
        nodes,
        definitions,
        TENANT,
        resource_prefix=RESOURCE_PREFIX,
        environment=ENVIRONMENT,
        gateway=gateway,
    )


def _code(exc_info: Any) -> str:
    return exc_info.value.code


DEFS = {"resolve-person-portrait": _defn(_field())}


class TestResolution:
    def test_no_integration_fields_needs_no_gateway(self) -> None:
        bindings = _resolve([_node()], {"resolve-person-portrait": _defn()}, None)
        assert not bindings
        assert bindings.env_for("n_1") == {}

    def test_unbound_optional_field_is_skipped(self) -> None:
        gateway = _gateway()
        assert not _resolve([_node()], DEFS, gateway)
        gateway.resolve.assert_not_called()

    def test_bound_field_becomes_the_nodes_env_var(self) -> None:
        bindings = _resolve([_node(config={"europeanaIntegration": "int-1"})], DEFS, _gateway())
        env = bindings.env_for("n_1")
        document = json.loads(env["ML_NODE_INTEGRATIONS"])
        assert document == {
            "europeanaIntegration": {
                "integrationId": "int-1",
                "secretArn": SECRET_ARN,
                "authMethod": "api_key",
                "provider": "europeana",
                "hosts": ["api.europeana.eu"],
            }
        }
        assert bindings.env_for("some-other-node") == {}

    def test_tagged_dict_value_is_accepted(self) -> None:
        gateway = _gateway()
        _resolve(
            [_node(config={"europeanaIntegration": {"integrationId": "int-1"}})], DEFS, gateway
        )
        gateway.resolve.assert_called_once_with(TENANT, "int-1")

    def test_shared_integration_is_resolved_once(self) -> None:
        gateway = _gateway()
        nodes = [
            _node("n_1", "a", {"europeanaIntegration": "int-1"}),
            _node("n_2", "b", {"europeanaIntegration": "int-1"}),
        ]
        bindings = _resolve(nodes, DEFS, gateway)
        assert gateway.resolve.call_count == 1
        assert set(bindings.by_instance) == {"n_1", "n_2"}
        assert bindings.secret_arns == [SECRET_ARN]


class TestRefusals:
    def test_required_field_unbound(self) -> None:
        from pipelines.workers.deploy_pipeline.handler import DeployError

        defs = {"resolve-person-portrait": _defn(_field(required=True))}
        with pytest.raises(DeployError) as info:
            _resolve([_node()], defs, _gateway())
        assert _code(info) == "INTEGRATION_NOT_CONFIGURED"

    def test_variable_reference_cannot_be_granted(self) -> None:
        from pipelines.workers.deploy_pipeline.handler import DeployError

        with pytest.raises(DeployError) as info:
            _resolve([_node(config={"europeanaIntegration": "{{vars.key}}"})], DEFS, _gateway())
        assert _code(info) == "INTEGRATION_REFERENCE_INVALID"

    def test_field_without_hosts(self) -> None:
        from pipelines.workers.deploy_pipeline.handler import DeployError

        defs = {"resolve-person-portrait": _defn(_field(hosts=[]))}
        with pytest.raises(DeployError) as info:
            _resolve([_node(config={"europeanaIntegration": "int-1"})], defs, _gateway())
        assert _code(info) == "INTEGRATION_REFERENCE_INVALID"

    def test_local_only_field_binds_without_hosts(self) -> None:
        """A signing secret is consumed inside the node and sent nowhere, so it has no
        hosts by nature; ``local_only`` says so and the binding is accepted. The
        resulting binding still carries no hosts, so the middleware can never attach
        it to a request."""
        defs = {
            "resolve-person-portrait": _defn(
                _field("signing", hosts=[], local_only=True, auth_methods=["opaque"], provider="")
            )
        }
        resolved = _resolve(
            [_node(config={"signing": "int-1"})], defs, _gateway(auth_method="opaque", provider="")
        )
        (binding,) = resolved.by_instance["n_1"]
        assert binding.field == "signing"
        assert binding.hosts == ()

    def test_a_nodejs_lambda_node_can_bind_an_integration(self) -> None:
        # The JS middleware has a credential store (credentials.ts) since the
        # node-credentials port.
        defs = {"resolve-person-portrait": _defn(_field(), runtime="nodejs24.x")}
        resolved = _resolve([_node(config={"europeanaIntegration": "int-1"})], defs, _gateway())
        (binding,) = resolved.by_instance["n_1"]
        assert binding.field == "europeanaIntegration"

    @pytest.mark.parametrize(
        ("overrides", "code"),
        [
            ({"runtime": "java21"}, "INTEGRATION_UNSUPPORTED_RUNTIME"),
            ({"runtime": "provided.al2023"}, "INTEGRATION_UNSUPPORTED_RUNTIME"),
            ({"execution_pattern": "ecs_fargate"}, "INTEGRATION_UNSUPPORTED_RUNTIME"),
        ],
    )
    def test_runtimes_the_middleware_cannot_serve(self, overrides, code) -> None:
        from pipelines.workers.deploy_pipeline.handler import DeployError

        defs = {"resolve-person-portrait": _defn(_field(), **overrides)}
        with pytest.raises(DeployError) as info:
            _resolve([_node(config={"europeanaIntegration": "int-1"})], defs, _gateway())
        assert _code(info) == code

    @pytest.mark.parametrize(
        ("resolved", "code"),
        [
            ({"secret_arn": OTHER_TENANT_ARN}, "INTEGRATION_TENANT_MISMATCH"),
            ({"provider": "dpla"}, "INTEGRATION_PROVIDER_MISMATCH"),
            ({"auth_method": "oauth2_client_credentials"}, "INTEGRATION_AUTH_METHOD_UNSUPPORTED"),
            ({"auth_method": "basic_auth"}, "INTEGRATION_AUTH_METHOD_UNSUPPORTED"),
        ],
    )
    def test_resolved_integration_checks(self, resolved, code) -> None:
        from pipelines.workers.deploy_pipeline.handler import DeployError

        with pytest.raises(DeployError) as info:
            _resolve([_node(config={"europeanaIntegration": "int-1"})], DEFS, _gateway(**resolved))
        assert _code(info) == code

    def test_client_credentials_oauth_binds_when_the_field_accepts_it(self) -> None:
        defs = {
            "resolve-person-portrait": _defn(
                _field(auth_methods=["api_key", "oauth2_client_credentials"])
            )
        }
        bindings = _resolve(
            [_node(config={"europeanaIntegration": "int-1"})],
            defs,
            _gateway(auth_method="oauth2_client_credentials"),
        )
        assert bindings.by_instance["n_1"][0].auth_method == "oauth2_client_credentials"

    def test_authorization_code_oauth_never_binds_to_a_node(self) -> None:
        from pipelines.workers.deploy_pipeline.handler import DeployError

        defs = {
            "resolve-person-portrait": _defn(_field(auth_methods=["oauth2_authorization_code"]))
        }
        with pytest.raises(DeployError) as info:
            _resolve(
                [_node(config={"europeanaIntegration": "int-1"})],
                defs,
                _gateway(auth_method="oauth2_authorization_code"),
            )
        assert _code(info) == "INTEGRATION_AUTH_METHOD_UNSUPPORTED"

    def test_integration_without_a_provider_is_accepted(self) -> None:
        bindings = _resolve(
            [_node(config={"europeanaIntegration": "int-1"})], DEFS, _gateway(provider="")
        )
        assert bindings.by_instance["n_1"][0].provider == "europeana"

    def test_gateway_failure_keeps_its_code(self) -> None:
        from infra.integrations_gateway import IntegrationResolutionError

        from pipelines.workers.deploy_pipeline.handler import DeployError

        gateway = MagicMock()
        gateway.resolve.side_effect = IntegrationResolutionError("INTEGRATION_NOT_ACTIVE", "int-1")
        with pytest.raises(DeployError) as info:
            _resolve([_node(config={"europeanaIntegration": "int-1"})], DEFS, gateway)
        assert _code(info) == "INTEGRATION_NOT_ACTIVE"

    def test_too_many_bindings_on_one_node(self) -> None:
        from pipelines.workers.deploy_pipeline.handler import DeployError

        fields = [_field(f"f{i}") for i in range(9)]
        config = {f"f{i}": "int-1" for i in range(9)}
        with pytest.raises(DeployError) as info:
            _resolve(
                [_node(config=config)], {"resolve-person-portrait": _defn(*fields)}, _gateway()
            )
        assert _code(info) == "INTEGRATION_POLICY_TOO_LARGE"

    def test_secret_placeholders_are_refused(self) -> None:
        from pipelines.workers.deploy_pipeline.handler import DeployError
        from pipelines.workers.deploy_pipeline.integration_bindings import (
            refuse_secret_placeholders,
        )

        with pytest.raises(DeployError) as info:
            refuse_secret_placeholders([_node(config={"token": "{{secrets.api/key}}"})])
        assert _code(info) == "SECRET_PLACEHOLDER_UNSUPPORTED"
        refuse_secret_placeholders([_node(config={"prompt": "{{vars.x}}"})])  # fine


class TestPolicy:
    def _policy(self, bindings: Any) -> dict[str, Any] | None:
        from pipelines.workers.deploy_pipeline.integration_bindings import build_policy

        return build_policy(
            bindings,
            tenant_id=TENANT,
            function_arn_for=lambda alias: (
                f"arn:aws:lambda:us-east-1:{ACCOUNT_ID}:function:fn-{alias}"
            ),
        )

    def test_nothing_bound_means_no_policy(self) -> None:
        assert self._policy(_resolve([_node()], DEFS, _gateway())) is None

    def test_one_statement_per_node_conditioned_on_its_function_and_tenant(self) -> None:
        other_arn = SECRET_ARN.replace("int-1", "int-2")
        gateway = MagicMock()
        gateway.resolve.side_effect = lambda _t, iid: _resolved(
            integration_id=iid, secret_arn=SECRET_ARN if iid == "int-1" else other_arn
        )
        nodes = [
            _node("n_1", "portrait_a", {"europeanaIntegration": "int-1"}),
            _node("n_2", "portrait_b", {"europeanaIntegration": "int-2"}),
        ]
        policy = self._policy(_resolve(nodes, DEFS, gateway))
        assert policy is not None
        statements = policy["Statement"]
        assert len(statements) == 2
        by_function = {
            s["Condition"]["ArnEquals"]["lambda:SourceFunctionArn"]: s for s in statements
        }
        a = by_function[f"arn:aws:lambda:us-east-1:{ACCOUNT_ID}:function:fn-portrait_a"]
        b = by_function[f"arn:aws:lambda:us-east-1:{ACCOUNT_ID}:function:fn-portrait_b"]
        # Each node can read only its own secret.
        assert a["Resource"] == [SECRET_ARN]
        assert b["Resource"] == [other_arn]
        for statement in statements:
            assert statement["Action"] == "secretsmanager:GetSecretValue"
            assert statement["Condition"]["StringEquals"] == {
                "secretsmanager:ResourceTag/tenant_id": TENANT
            }
        assert len({s["Sid"] for s in statements}) == 2


class TestProvisioner:
    def _provisioner(self, iam: Any) -> Any:
        from infra.provisioner import PipelineProvisioner

        return PipelineProvisioner(
            region="us-east-1",
            account_id=ACCOUNT_ID,
            iam_client=iam,
            sfn_client=MagicMock(),
            lambda_client=MagicMock(),
            sqs_client=MagicMock(),
            events_client=MagicMock(),
            s3_client=MagicMock(),
            logs_client=MagicMock(),
            resource_prefix=RESOURCE_PREFIX,
            environment=ENVIRONMENT,
        )

    def test_policy_is_put_after_the_role_is_tagged_with_the_tenant(self) -> None:
        iam = MagicMock()
        provisioner = self._provisioner(iam)
        policy = {"Version": "2012-10-17", "Statement": [{"Sid": "X"}]}
        provisioner.apply_integration_secrets_policy("pipe-1", tenant_id=TENANT, policy=policy)
        names = [c[0] for c in iam.method_calls]
        assert names == ["tag_role", "put_role_policy"]
        assert iam.tag_role.call_args.kwargs["Tags"] == [
            {"Key": "IntegrationTenantId", "Value": TENANT}
        ]
        put = iam.put_role_policy.call_args.kwargs
        assert put["PolicyName"] == "PipelineIntegrationSecrets"
        assert json.loads(put["PolicyDocument"]) == policy

    def test_no_policy_deletes_it_and_tolerates_absence(self) -> None:
        iam = MagicMock()
        iam.delete_role_policy.side_effect = ClientError(
            {"Error": {"Code": "NoSuchEntity", "Message": "x"}}, "DeleteRolePolicy"
        )
        self._provisioner(iam).apply_integration_secrets_policy(
            "pipe-1", tenant_id=TENANT, policy=None
        )
        iam.put_role_policy.assert_not_called()
        iam.delete_role_policy.assert_called_once()

    def test_node_function_arn_is_unqualified(self) -> None:
        provisioner = self._provisioner(MagicMock())
        arn = provisioner.node_function_arn("pipe-1", "portrait")
        assert arn.startswith(f"arn:aws:lambda:us-east-1:{ACCOUNT_ID}:function:")
        assert arn.endswith("portrait")
        assert arn.count(":") == 6


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestDeployEndToEnd:
    """A real deploy (moto) of a pipeline with one keyed node and one plain node."""

    PIPELINE = "pipe-keys-001"

    def _seed(self, env: Any, config: dict[str, Any]) -> str:
        token = uuid.uuid4().hex
        keyed = make_action_node(
            "n_keyed", alias="portrait", node_type="resolve-person-portrait"
        ).model_copy(update={"configuration": config})
        plain = make_action_node("n_plain", alias="send_email", node_type="send-email")
        pipeline = make_pipeline(
            self.PIPELINE,
            TENANT,
            status="initializing",
            version_token=token,
            nodes=[make_trigger_node("n_trigger"), keyed, plain],
            edges=[make_edge("e1", "n_trigger", "n_keyed"), make_edge("e2", "n_keyed", "n_plain")],
        )
        env.repo.create(TENANT, pipeline)
        return token

    def _deploy(self, env: Any, token: str, gateway: Any) -> dict[str, Any]:
        from pipelines.workers.deploy_pipeline.handler import deploy_pipeline

        with patch("infra.integrations_gateway.get_integrations_gateway", return_value=gateway):
            return deploy_pipeline(
                {
                    "action": "deploy",
                    "pipeline_id": self.PIPELINE,
                    "tenant_id": TENANT,
                    "version_token": token,
                    "user_id": "user-1",
                },
                repo=env.repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                events_client=env.events_client,
                node_definitions=env.node_definitions,
            )

    def _env(self) -> Any:
        env = build_deploy_env(["resolve-person-portrait", "send-email"])
        env.node_definitions["resolve-person-portrait"]["fields"] = [_field()]
        return env

    def test_keyed_node_gets_its_binding_and_grant_and_nothing_else_does(self) -> None:
        with mock_aws():
            env = self._env()
            token = self._seed(env, {"europeanaIntegration": "int-1"})
            result = self._deploy(env, token, _gateway())
            assert result["status"] == "deployed"

            pipeline = env.repo.get(TENANT, self.PIPELINE)
            lam = boto3.client("lambda", region_name="us-east-1")
            keyed_env = lam.get_function_configuration(
                FunctionName=pipeline.lambda_arns["portrait"]
            )["Environment"]["Variables"]
            plain_env = lam.get_function_configuration(
                FunctionName=pipeline.lambda_arns["send_email"]
            )["Environment"]["Variables"]
            assert (
                json.loads(keyed_env["ML_NODE_INTEGRATIONS"])["europeanaIntegration"]["secretArn"]
                == SECRET_ARN
            )
            assert "ML_NODE_INTEGRATIONS" not in plain_env

            iam = boto3.client("iam", region_name="us-east-1")
            role_name = pipeline.resource_manifest["iam_role_arn"].rsplit("/", 1)[-1]
            policy = iam.get_role_policy(
                RoleName=role_name, PolicyName="PipelineIntegrationSecrets"
            )["PolicyDocument"]
            (statement,) = policy["Statement"]
            assert statement["Resource"] == [SECRET_ARN]
            source = statement["Condition"]["ArnEquals"]["lambda:SourceFunctionArn"]
            assert source.endswith(":function:" + pipeline.lambda_arns["portrait"].split(":")[6])
            tags = {t["Key"]: t["Value"] for t in iam.list_role_tags(RoleName=role_name)["Tags"]}
            assert tags["IntegrationTenantId"] == TENANT

    def test_unbound_required_field_fails_the_deploy_before_anything_exists(self) -> None:
        from pipelines.workers.deploy_pipeline.handler import DeployError

        with mock_aws():
            env = self._env()
            env.node_definitions["resolve-person-portrait"]["fields"] = [_field(required=True)]
            token = self._seed(env, {})
            with pytest.raises(DeployError) as info:
                self._deploy(env, token, _gateway())
            assert info.value.code == "INTEGRATION_NOT_CONFIGURED"
            pipeline = env.repo.get(TENANT, self.PIPELINE)
            assert pipeline.status.value == "failed"
            assert not boto3.client("lambda", region_name="us-east-1").list_functions()["Functions"]


class TestDeclaredInParameters:
    """Since R4 a node declares its integration keys in ``parameters``, not ``fields``.

    The deploy reads the key's hosts off the catalog item. A reader that looked only at
    ``fields`` would find nothing on a migrated manifest, grant nothing, and every keyed
    source would run unauthenticated — silently, because an unbound optional key is not
    an error.
    """

    def test_a_parameter_declaration_is_found(self) -> None:
        from pipelines.workers.deploy_pipeline.handler import _integration_field_dicts

        declared = [
            {"name": "slot", "type": "text"},
            _field(),
        ]
        (found,) = _integration_field_dicts(declared)
        assert found["name"] == "europeanaIntegration"
        assert found["hosts"] == ["api.europeana.eu"]

    def test_a_declaration_inside_a_group_is_found(self) -> None:
        from pipelines.workers.deploy_pipeline.handler import _integration_field_dicts

        declared = [{"name": "sources", "type": "group", "children": [_field("dplaIntegration")]}]
        assert [f["name"] for f in _integration_field_dicts(declared)] == ["dplaIntegration"]

    def test_the_migrated_manifests_still_declare_their_hosts(self) -> None:
        """The two keyed nodes, read exactly as the deploy reads a catalog item."""
        import pathlib

        from pipelines.workers.deploy_pipeline.handler import _integration_field_dicts

        nodes = pathlib.Path(__file__).resolve().parents[3] / "extensions/nodes"
        expected = {
            "resolve-person-portrait/1.0.0": {
                "congressIntegration": ["api.congress.gov"],
                "smithsonianIntegration": ["api.si.edu"],
                "europeanaIntegration": ["api.europeana.eu"],
                "dplaIntegration": ["api.dp.la"],
                "flickrIntegration": ["www.flickr.com"],
            },
            "tmdb-lookup/1.0.0": {"integration": ["api.themoviedb.org"]},
        }
        for version, hosts in expected.items():
            manifest = json.loads((nodes / version / "node-manifest.json").read_text())
            assert "fields" not in manifest, version
            found = {
                f["name"]: f["hosts"] for f in _integration_field_dicts(manifest["parameters"])
            }
            assert found == hosts, version


class TestTheParameterContractCarriesTheBindingKeys:
    """``hosts`` / ``auth_methods`` / ``help_url`` are part of the strict parameter
    model — the manifest gate (G1) refuses unknown keys, so without them a keyed node
    could not declare where its key may go."""

    def test_an_integration_reference_may_declare_them(self) -> None:
        from tests._support.node_manifests import _parameters_module

        mod = _parameters_module()
        p = mod.Parameter.model_validate(
            {
                "name": "dplaIntegration",
                "type": "integration_reference",
                "label": "DPLA",
                "hosts": ["api.dp.la"],
                "auth_methods": ["api_key"],
                "help_url": "https://pro.dp.la/developers/api-codex",
            }
        )
        assert p.hosts == ["api.dp.la"]

    def test_local_only_means_no_hosts(self) -> None:
        from tests._support.node_manifests import _parameters_module

        mod = _parameters_module()
        p = mod.Parameter.model_validate(
            {
                "name": "signing",
                "type": "integration_reference",
                "label": "Signing secret",
                "auth_methods": ["opaque"],
                "local_only": True,
            }
        )
        assert p.local_only is True and not p.hosts
        with pytest.raises(ValueError, match="declares no hosts"):
            mod.Parameter.model_validate(
                {
                    "name": "signing",
                    "type": "integration_reference",
                    "label": "Signing secret",
                    "local_only": True,
                    "hosts": ["example.com"],
                }
            )

    def test_no_other_type_may(self) -> None:
        from tests._support.node_manifests import _parameters_module

        mod = _parameters_module()
        with pytest.raises(ValueError, match="integration_reference only"):
            mod.Parameter.model_validate(
                {"name": "slot", "type": "text", "label": "Slot", "hosts": ["api.dp.la"]}
            )


# ---------------------------------------------------------------------------
# Node-type classification and optional host permission
# ---------------------------------------------------------------------------


def _http_node(config: dict | None = None) -> Any:
    node = make_action_node("n_http", alias="call", node_type="http-request")
    return node.model_copy(update={"configuration": {"auth": "int-1", **(config or {})}})


def _http_defn() -> dict[str, Any]:
    return _defn(
        _field(
            "auth",
            provider="",
            hosts=[],
            credential_scope="node_type",
            auth_methods=["api_key", "opaque", "basic_auth"],
        )
    )


ENV_VAR = "ML_NODE_INTEGRATIONS"


class TestNodeTypeScopedCredentials:
    def test_a_classified_integration_with_no_hosts_goes_anywhere(self) -> None:
        result = _resolve(
            [_http_node()],
            {"http-request": _http_defn()},
            _gateway(provider="", node_types=("http-request",)),
        )
        env = json.loads(result.env_for("n_http")[ENV_VAR])
        assert env["auth"]["anyHost"] is True and env["auth"]["hosts"] == []

    def test_the_integrations_hosts_bind_it(self) -> None:
        result = _resolve(
            [_http_node()],
            {"http-request": _http_defn()},
            _gateway(provider="", node_types=("http-request",), allowed_hosts=("*.example.com",)),
        )
        env = json.loads(result.env_for("n_http")[ENV_VAR])
        assert env["auth"]["hosts"] == ["*.example.com"] and "anyHost" not in env["auth"]

    def test_an_unclassified_integration_is_refused(self) -> None:
        from pipelines.workers.deploy_pipeline._provision_lambdas_parallel import DeployError

        with pytest.raises(DeployError) as err:
            _resolve([_http_node()], {"http-request": _http_defn()}, _gateway(provider=""))
        assert _code(err) == "INTEGRATION_NOT_FOR_NODE_TYPE"
        assert "Add 'http-request' to the integration's node types" in str(err.value)

    def test_classification_also_restricts_a_host_bound_field(self) -> None:
        from pipelines.workers.deploy_pipeline._provision_lambdas_parallel import DeployError

        with pytest.raises(DeployError) as err:
            _resolve(
                [_node(config={"europeanaIntegration": "int-1"})],
                {"resolve-person-portrait": _defn(_field())},
                _gateway(node_types=("http-request",)),
            )
        assert _code(err) == "INTEGRATION_NOT_FOR_NODE_TYPE"

    def test_a_host_bound_field_narrows_to_the_integrations_hosts(self) -> None:
        defn = _defn(_field(hosts=["api.europeana.eu", "www.europeana.eu"]))
        result = _resolve(
            [_node(config={"europeanaIntegration": "int-1"})],
            {"resolve-person-portrait": defn},
            _gateway(allowed_hosts=("api.europeana.eu",)),
        )
        env = json.loads(result.env_for("n_1")[ENV_VAR])
        assert env["europeanaIntegration"]["hosts"] == ["api.europeana.eu"]

    def test_disjoint_hosts_are_refused(self) -> None:
        from pipelines.workers.deploy_pipeline._provision_lambdas_parallel import DeployError

        with pytest.raises(DeployError) as err:
            _resolve(
                [_node(config={"europeanaIntegration": "int-1"})],
                {"resolve-person-portrait": _defn(_field())},
                _gateway(allowed_hosts=("api.other.org",)),
            )
        assert _code(err) == "INTEGRATION_HOSTS_DISJOINT"

    def test_an_existing_binding_is_byte_identical(self) -> None:
        result = _resolve(
            [_node(config={"europeanaIntegration": "int-1"})],
            {"resolve-person-portrait": _defn(_field())},
            _gateway(),
        )
        env = json.loads(result.env_for("n_1")[ENV_VAR])
        assert set(env["europeanaIntegration"]) == {
            "integrationId",
            "secretArn",
            "authMethod",
            "provider",
            "hosts",
        }

    @pytest.mark.parametrize(
        ("host", "pattern", "ok"),
        [
            ("api.example.com", "api.example.com", True),
            ("api.example.com", "*.example.com", True),
            ("a.b.example.com", "*.example.com", True),
            ("example.com", "*.example.com", False),
            ("evil-example.com", "*.example.com", False),
            ("api.example.com.evil.net", "api.example.com", False),
        ],
    )
    def test_host_patterns(self, host: str, pattern: str, ok: bool) -> None:
        from pipelines.workers.deploy_pipeline.integration_bindings import host_allowed

        assert host_allowed(host, pattern) is ok
