"""The SFN definition hash must describe the definition the deploy actually ships.

`_build_sfn_hash` produces the hash `compute_resource_diff` uses to decide whether
the state machine needs redeploying. It therefore has to call `generate()` with the
same arguments the real deploy call uses. It did not.

`node_consumes` was the consequential omission. A manifest gaining or changing a
`consumes` contract alters the compiled ASL — every node's context block carries it —
but the hash was computed over an ASL generated WITHOUT it. So the diff reported
"unchanged", the state machine kept a definition with no `consumes` /
`subject_assets`, and every node declaring a subject resolved nothing at runtime,
while the manifest and the deploy-time reachability gate both believed the contract
was live. `trigger_aliases` was already diverging in the same way.

These tests assert the argument fidelity directly with a recording stub rather than
through the moto deploy harness: the failure mode is "an argument was dropped on the
way to generate()", which is exactly what a stub can see and an end-to-end deploy
test cannot isolate.
"""

from __future__ import annotations

from typing import Any


class _RecordingGenerator:
    """Stands in for SfnDefinitionGenerator, recording how it was called.

    Returns a definition derived from the kwargs so that dropping an argument
    changes the hash — otherwise a test could pass while the argument is ignored.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def generate(
        self,
        nodes: Any,
        edges: Any,
        settings: Any,
        lambda_arns: dict[str, str] | None = None,
        trigger_aliases: dict[str, str] | None = None,
        node_consumes: dict[str, dict[str, Any]] | None = None,
        node_reuse: dict[str, dict[str, Any]] | None = None,
        node_state: dict[str, dict[str, Any]] | None = None,
        state_context: dict[str, Any] | None = None,
        node_max_retries: dict[str, int] | None = None,
        node_parameters: dict[str, list[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "nodes": nodes,
                "edges": edges,
                "settings": settings,
                "lambda_arns": lambda_arns,
                "trigger_aliases": trigger_aliases,
                "node_consumes": node_consumes,
                "node_reuse": node_reuse,
                "node_state": node_state,
                "state_context": state_context,
                "node_parameters": node_parameters,
            }
        )
        return {
            "StartAt": "n1",
            "States": {
                "n1": {
                    "consumes": (node_consumes or {}),
                    "aliases": (trigger_aliases or {}),
                    "reuse": (node_reuse or {}),
                    "state": (node_state or {}),
                    "state_context": (state_context or {}),
                    "parameters": (node_parameters or {}),
                }
            },
        }


def _hash_fn(*, trigger_aliases=None, node_consumes=None, node_reuse=None, node_parameters=None):
    from pipelines.workers.deploy_pipeline.handler import _build_sfn_hash

    gen = _RecordingGenerator()
    fn = _build_sfn_hash(
        gen,
        settings={},
        trigger_aliases=trigger_aliases,
        node_consumes=node_consumes,
        node_reuse=node_reuse,
        node_parameters=node_parameters,
    )
    return gen, fn


CONSUMES = {"image-proxy@1.3.0": {"subject": "required", "accepts": ["source/original"]}}
ALIASES = {"manual_trigger": "n_trigger"}


class TestHashArgumentFidelity:
    def test_node_consumes_reaches_generate(self) -> None:
        gen, fn = _hash_fn(node_consumes=CONSUMES)
        fn([], [], {})
        assert gen.calls[0]["node_consumes"] == CONSUMES, (
            "node_consumes was dropped on the way to generate(); the hash then "
            "describes an ASL the deploy never ships"
        )

    def test_node_reuse_reaches_generate(self) -> None:
        reuse = {
            "plan-time-windows@1.0.0": {"allow_reuse": True, "code_package_digest": "sha256:x"}
        }
        gen, fn = _hash_fn(node_reuse=reuse)
        fn([], [], {})
        assert gen.calls[0]["node_reuse"] == reuse, (
            "node_reuse was dropped on the way to generate(); the hash then reports "
            "'unchanged' while the shipped ASL lacks (or still carries) the replay block"
        )

    def test_node_parameters_reach_generate(self) -> None:
        parameters = {"collect-entities@1.0.0": [{"name": "sourcePath", "default": "analysis"}]}
        gen, fn = _hash_fn(node_parameters=parameters)
        fn([], [], {})
        assert gen.calls[0]["node_parameters"] == parameters, (
            "node_parameters was dropped on the way to generate(); the hash then reports "
            "'unchanged' while the shipped ASL gains (or loses) the parameter defaults"
        )

    def test_trigger_aliases_reach_generate(self) -> None:
        gen, fn = _hash_fn(trigger_aliases=ALIASES)
        fn([], [], {})
        assert gen.calls[0]["trigger_aliases"] == ALIASES

    def test_lambda_arns_still_reach_generate(self) -> None:
        """The argument that already worked must keep working."""
        gen, fn = _hash_fn()
        fn([], [], {"alias": "arn:aws:lambda:::function:f"})
        assert gen.calls[0]["lambda_arns"] == {"alias": "arn:aws:lambda:::function:f"}


class TestHashTracksTheContract:
    def test_a_consumes_change_changes_the_hash(self) -> None:
        """This is the deploy-correctness property: a contract change must redeploy."""
        _, without = _hash_fn(node_consumes=None)
        _, with_contract = _hash_fn(node_consumes=CONSUMES)

        assert without([], [], {}) != with_contract([], [], {}), (
            "adding a consumes contract left the definition hash unchanged, so "
            "compute_resource_diff would skip the state-machine update and the "
            "deployed ASL would keep no consumes at all"
        )

    def test_a_different_consumes_value_changes_the_hash(self) -> None:
        _, a = _hash_fn(node_consumes=CONSUMES)
        _, b = _hash_fn(
            node_consumes={
                "image-proxy@1.3.0": {"subject": "optional", "accepts": ["proxy/viewing"]}
            }
        )
        assert a([], [], {}) != b([], [], {})

    def test_the_hash_is_stable_for_identical_inputs(self) -> None:
        """Otherwise every deploy would redeploy the state machine."""
        _, first = _hash_fn(node_consumes=CONSUMES, trigger_aliases=ALIASES)
        _, second = _hash_fn(node_consumes=CONSUMES, trigger_aliases=ALIASES)
        assert first([], [], {}) == second([], [], {})

    def test_a_trigger_alias_change_changes_the_hash(self) -> None:
        _, a = _hash_fn(trigger_aliases=ALIASES)
        _, b = _hash_fn(trigger_aliases={"manual_trigger": "n_other"})
        assert a([], [], {}) != b([], [], {})


class TestDeployPassesBothArguments:
    def test_the_deploy_path_supplies_consumes_and_aliases(self) -> None:
        """Guards the call SITE, not just the function's ability to accept them.

        The bug was a call site that never passed the arguments, so a test of
        `_build_sfn_hash` alone would have stayed green.
        """
        import inspect

        from pipelines.workers.deploy_pipeline import handler as deploy

        source = inspect.getsource(deploy)
        marker = "sfn_hash_fn = _build_sfn_hash("
        assert marker in source
        call = source[source.index(marker) : source.index(marker) + 800]
        assert "node_consumes=" in call, "the deploy path builds the hash without consumes"
        assert "trigger_aliases=" in call, "the deploy path builds the hash without aliases"
        assert "node_parameters=" in call, "the deploy path builds the hash without defaults"
