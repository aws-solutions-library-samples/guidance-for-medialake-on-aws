"""A stack refuses to deploy against a domain layer built from other source.

Handler code ships with its service stack; the ``domain/`` and ``infra/`` packages it
imports ship in a domain layer that ``LayerBuildStack`` builds. A service stack
deployed alone after a domain change took the old layer from SSM and failed at import
(<dev-account>). ``lookup_domain_layer`` now adds a CloudFormation Rule comparing the
layer's published source digest (SSM) with this synth's, so CloudFormation rejects the
changeset before touching a resource. A Rule over an ``AWS::SSM::Parameter::Value``
parameter was probed live: a mismatch fails ``CreateStack`` and ``UpdateStack`` with
"Parameter validation failed: assertion error: ...".
"""

from __future__ import annotations

from pathlib import Path

import aws_cdk as cdk
from aws_cdk import assertions

from constants import LambdaLayers
from constructs import Construct
from constructs.compute.domain_layer_build import DomainLayerBuildConstruct
from constructs.compute.domain_layer_digest import domain_layer_source_digest
from constructs.compute.python_lambda import PythonLambdaConstruct


def _tree(root: Path) -> Path:
    for rel, text in {
        "backend/src/alpha/domain/model.py": "A = 1\n",
        "backend/src/alpha/infra/repo.py": "R = 1\n",
        "backend/src/alpha/api/routes.py": "handler code, not in the layer\n",
        "backend/src/beta/domain/model.py": "B = 1\n",
        "layers/pyproject.toml": "[tool.uv.workspace]\n",
        "layers/uv.lock": "version = 1\n",
        "layers/domain-alpha/pyproject.toml": "[project]\nname='domain-alpha'\n",
    }.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _digest(root: Path) -> str:
    domain_layer_source_digest.cache_clear()
    return domain_layer_source_digest("alpha", root)


class TestSourceDigest:
    def test_changes_with_what_the_layer_packages(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        before = _digest(root)
        (root / "backend/src/alpha/domain/model.py").write_text("A = 2\n")
        assert _digest(root) != before

    def test_changes_with_the_dependency_lock(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        before = _digest(root)
        (root / "layers/uv.lock").write_text("version = 2\n")
        assert _digest(root) != before

    def test_ignores_handler_code_other_domains_and_bytecode(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        before = _digest(root)
        (root / "backend/src/alpha/api/routes.py").write_text("changed\n")
        (root / "backend/src/beta/domain/model.py").write_text("B = 2\n")
        cache = root / "backend/src/alpha/domain/__pycache__"
        cache.mkdir()
        (cache / "model.cpython-313.pyc").write_bytes(b"\x00")
        assert _digest(root) == before

    def test_a_new_file_changes_it(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        before = _digest(root)
        (root / "backend/src/alpha/infra/extra.py").write_text("")
        assert _digest(root) != before


def _consumer(context: dict | None = None) -> assertions.Template:
    app = cdk.App(context=context or {})
    stack = cdk.Stack(app, "Consumer")
    # Two lookups in one stack, from different scopes, as two functions would make.
    for scope_id in ("FnA", "FnB"):
        scope = Construct(stack, scope_id)
        PythonLambdaConstruct.lookup_domain_layer(scope, "pipelines", "m2", "dev")
    return assertions.Template.from_stack(stack)


class TestFreshnessRule:
    def test_one_rule_per_layer_per_stack_comparing_ssm_with_this_synth(self) -> None:
        template = _consumer().to_json()
        rules = {k: v for k, v in template["Rules"].items() if k.endswith("IsCurrent")}
        assert list(rules) == ["DomainpipelinesIsCurrent"]
        (assertion,) = rules["DomainpipelinesIsCurrent"]["Assertions"]
        ref, expected = assertion["Assert"]["Fn::Equals"]
        domain_layer_source_digest.cache_clear()
        assert expected == domain_layer_source_digest("pipelines")
        param = template["Parameters"][ref["Ref"]]
        assert param["Type"] == "AWS::SSM::Parameter::Value<String>"
        assert param["Default"] == LambdaLayers.SSMPaths.layer_source_digest(
            resource_prefix="m2",
            layer_name="domain-pipelines",
            python_version="3.13",
            architecture="arm64",
            environment="dev",
        )
        assert "m2-dev-LayerBuildStack" in assertion["AssertDescription"]

    def test_the_context_flag_skips_it(self) -> None:
        template = _consumer({"allowStaleDomainLayers": "true"}).to_json()
        assert not [k for k in template.get("Rules", {}) if k.endswith("IsCurrent")]

    def test_the_layer_build_is_given_the_digest_the_rule_expects(self) -> None:
        domain_layer_source_digest.cache_clear()
        assert DomainLayerBuildConstruct.source_digest_for(
            "domain-pipelines"
        ) == domain_layer_source_digest("pipelines")
