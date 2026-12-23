"""Fake namespace resolvers for the metadata write path's tests.

The write path takes its resolver as a required argument: there is no default that answers
``direct``. These fakes stand in for the real resolver once it has found a block.
"""

from shared_utilities.namespace_governance import NamespaceNotGoverned, NamespaceNoUsableMajor
from shared_utilities.schema_client import SchemaUnavailableError


class BindingResolver:
    """A resolver whose namespace HAS a block.

    ``governed`` lists per-namespace config rows (``schema_id`` = the namespace, plus
    ``write_mode`` / ``confidence_threshold`` / ``require_compliant`` / ``major``). A listed
    namespace answers that config and a block binding at ``major``; every other namespace
    answers ``direct`` and no binding (so nothing is checked against a compiled artifact).
    """

    def __init__(self, governed=None):
        self._governed = list(governed or [])

    def resolve(self, applied_schemas, namespace):  # noqa: ARG002
        for binding in self._governed:
            if isinstance(binding, dict) and binding.get("schema_id") == namespace:
                cfg = {
                    "write_mode": binding.get("write_mode", "direct"),
                    "confidence_threshold": binding.get("confidence_threshold"),
                    "require_compliant": binding.get("require_compliant", True),
                    "schema_bindings": [{"schemaId": namespace, "major": binding.get("major", 1)}],
                }
                for key in ("versioning_enabled", "scope"):
                    if key in binding:
                        cfg[key] = binding[key]
                return cfg
        return {"write_mode": "direct"}


class AcceptingValidator:
    """A validator that checks nothing: ``compliant`` for a bound namespace, else ``unvalidated``.

    Stands in for the compiled-schema validator where a test is about the write path, not the
    block's rules. ``seen`` records each call (``bindings``, ``values``, ``sent_keys``).
    """

    def __init__(self):
        self.seen = []

    def validate(self, bindings_by_namespace, values, *, sent_keys=None):
        from domain.metadata_models import ComplianceStatus

        self.seen.append(
            {"bindings": bindings_by_namespace, "values": values, "sent_keys": sent_keys}
        )
        bound = any(bindings_by_namespace.get(ns) for ns in values)
        return (ComplianceStatus.COMPLIANT if bound else ComplianceStatus.UNVALIDATED), [], {}


class RefusingResolver:
    """A resolver that refuses the named namespaces (all of them when none are named)."""

    def __init__(self, exc_factory, *, only=None):
        self._exc_factory = exc_factory
        self._only = set(only) if only is not None else None
        self.asked: list[str] = []

    def resolve(self, applied_schemas, namespace):  # noqa: ARG002
        self.asked.append(namespace)
        if self._only is None or namespace in self._only:
            raise self._exc_factory(namespace)
        return {"write_mode": "direct"}


def no_block(only=None):
    return RefusingResolver(NamespaceNotGoverned, only=only)


def no_usable_major(only=None):
    return RefusingResolver(NamespaceNoUsableMajor, only=only)


def unavailable(only=None):
    return RefusingResolver(lambda ns: SchemaUnavailableError(f"down: {ns}"), only=only)


class ClosedBlockValidator:
    """Runs the real domain validator against a small closed block you describe.

    ``properties`` is a JSON-Schema ``properties`` map. Every namespace with a binding is
    checked against it (``unevaluatedProperties: false``), at ``version``.
    """

    def __init__(self, properties, *, version="1.0.0", required=()):
        self._schema = {
            "type": "object",
            "properties": properties,
            "unevaluatedProperties": False,
            **({"required": list(required)} if required else {}),
        }
        self._version = version

    def validate(self, bindings_by_namespace, values, *, sent_keys=None):
        from domain.schema_validator import CompiledArtifact, validate_patch

        artifacts = {
            ns: CompiledArtifact(
                schema_id=ns,
                major=1,
                resolved_version=self._version,
                content_hash="h",
                compiled_schema=self._schema,
            )
            for ns in values
            if bindings_by_namespace.get(ns)
        }
        status, errors, _ = validate_patch(artifacts, values, sent_keys=sent_keys)
        return status, errors, artifacts


class ArtifactValidator:
    """Checks nothing but returns a compiled artifact per namespace, carrying ``capabilities``.

    ``capabilities`` maps namespace -> ``x-medialake-capabilities`` (field name -> facts), so a
    test can exercise the editability floor. ``version`` is the artifact's ``resolved_version``.
    """

    def __init__(self, capabilities, *, version="1.0.0"):
        self._caps = capabilities
        self._version = version

    def validate(self, bindings_by_namespace, values, *, sent_keys=None):  # noqa: ARG002
        from domain.metadata_models import ComplianceStatus
        from domain.schema_validator import CompiledArtifact

        artifacts = {
            ns: CompiledArtifact(
                schema_id=ns,
                major=1,
                resolved_version=self._version,
                content_hash="h",
                compiled_schema={"type": "object", "x-medialake-capabilities": self._caps[ns]},
            )
            for ns in values
            if ns in self._caps
        }
        return ComplianceStatus.COMPLIANT, [], artifacts
