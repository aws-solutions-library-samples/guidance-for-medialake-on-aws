"""Cold-tier (S3 Tables / Iceberg) naming and SSM contract.

The cold tier is the last stop in the hot(DynamoDB) → warm(OpenSearch) →
cold(S3 Tables/Iceberg) → conformed(Athena views) chain. It is where a record
lives once its hot TTL has expired, and for cost facts it is the only place the
full history exists — so its naming is a contract, not a convenience.

OWNERSHIP: ONE TABLE BUCKET, ONE NAMESPACE PER DOMAIN
-----------------------------------------------------
There is a single table bucket per environment, owned by ``DataPlaneStack``
(infra rule 7: the data plane owns stateful resources), and each domain gets its
OWN namespace inside it. That mirrors how this platform already treats
OpenSearch: one shared physical cluster, per-domain logical isolation enforced by
IAM/FGAC. It is not a shared *store* — a domain's writer role is scoped to its
own namespace ARN and cannot write, alter or drop another domain's table.

A table bucket per domain was the alternative and was rejected: table buckets are
an account-level quota, the substrate carries no domain semantics, and thirty of
them would make the conformed read role's policy unmanageable without buying any
isolation that the namespace ARN does not already give.

WHY THE NAMES ARE COMPUTED HERE AND NOT INLINE
----------------------------------------------
Three separate things must agree on them: the domain stack that CREATES the
namespace and table, the archiver Lambda that MERGEs into it (via environment
variables), and the platform conformed views that READ it. A namespace typo in
any one of them is not a deploy error — it is a domain silently missing from
every cross-domain cost total. Computed once, consumed everywhere.

Athena/Glue identifiers allow ``[A-Za-z0-9_]`` only, so namespaces use
underscores while the workgroup (an Athena resource, not an identifier) uses the
platform's usual hyphenated resource naming.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

# =============================================================================
# Cold Tier (S3 Tables / Iceberg) Constants
# =============================================================================

#: S3 Tables bucket names: 3–63 chars, lowercase letters, digits and hyphens,
#: starting and ending alphanumeric.
_TABLE_BUCKET_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")

#: Athena/Glue identifiers allow ``[A-Za-z0-9_]`` only — no hyphens, no dots.
_GLUE_IDENTIFIER = re.compile(r"^[A-Za-z0-9_]+$")


def _identifier_part(field: str, value: str) -> str:
    """Validate one segment of a Glue identifier, returning it unchanged."""
    if not _GLUE_IDENTIFIER.fullmatch(value or ""):
        raise ValueError(
            f"cold-tier namespace {field}={value!r} is not a legal Glue identifier: "
            "only [A-Za-z0-9_] is allowed (hyphens and dots are not)"
        )
    return value


def _load_cold_mappings(domain: str, *, subpath: tuple[str, ...] = ("infra",)) -> ModuleType:
    """Load a domain's dependency-free ``cold_mappings`` module by file path.

    Same single-source discipline as the OpenSearch mappings loaders next door,
    and for a sharper reason: the module declares the columns the archiver Lambda
    writes AND the columns CDK creates the Iceberg table with. Reading it here
    means the two cannot drift. A copy in this file would drift, and the drift
    would surface as an Athena "column not found" hours after deploy, at
    TTL-expiry time, against the last remaining copy of the record.
    """
    path = (
        Path(__file__).resolve().parents[3]
        / "backend"
        / "src"
        / domain
        / Path(*subpath)
        / "cold_mappings.py"
    )
    spec = importlib.util.spec_from_file_location(f"{domain}_cold_mappings", path)
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError(f"Cannot load {domain} cold mappings from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_shared_utility(module_name: str) -> ModuleType:
    """Load a dependency-free module from the shared-utilities LAYER by file path.

    Same discipline and the same reason as :func:`_load_cold_mappings`, one directory
    further out: the layer is a Lambda layer at runtime rather than a dependency of
    ``infra``, so it is not importable here. Loading it by path means CDK renders the
    conformed view from the SAME definition the tests assert on, instead of a copy in
    this tree that would drift silently — and the symptom of that drift would be a view
    whose columns no longer line up with the exports it reads, which is the one failure
    mode a UNION ALL does not report.

    Only safe for modules with no third-party imports, which is why the view builder has
    none.
    """
    path = (
        Path(__file__).resolve().parents[3]
        / "layers"
        / "shared-utilities"
        / "python"
        / "shared_utilities"
        / f"{module_name}.py"
    )
    spec = importlib.util.spec_from_file_location(f"shared_{module_name}", path)
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError(f"Cannot load shared utility {module_name} from {path}")
    module = importlib.util.module_from_spec(spec)
    # Registered BEFORE exec, unlike the mappings loader above. A ``@dataclass`` in the
    # loaded module resolves its own ``__module__`` through ``sys.modules`` while the
    # decorator runs, and an unregistered module makes that lookup return None —
    # failing with an AttributeError on ``__dict__`` that names neither the module nor
    # the dataclass. The mappings modules get away without it only because they declare
    # no dataclasses.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_agents_cold = _load_cold_mappings("agents")
_pipelines_cold = _load_cold_mappings("pipelines")
#: Models keeps its cold mapping beside the archiver rather than under ``infra/``,
#: because ``backend/src/models/infra`` is TypeScript — the domain is TS with a few
#: Python workers (see ``models_search_indexer`` for the same shape).
#: The audit domain's long-term copy of every platform event.
_audit_cold = _load_cold_mappings("audit")
_models_cold = _load_cold_mappings("models", subpath=("workers", "invocations_archiver"))

#: The conformed cross-domain view builder, loaded from the layer so CDK renders the
#: view from the same definition its own tests assert on.
conformed_view = _load_shared_utility("invocation_conformed_view")


class ColdTier:
    """Naming and SSM paths for the S3 Tables cold tier."""

    #: Athena catalog that federates S3 Tables into the Glue catalog. Fixed by
    #: AWS; the per-bucket catalog is addressed as
    #: ``s3tablescatalog/{table_bucket_name}``.
    CATALOG = "s3tablescatalog"

    #: Cost facts land in the ``cost_facts`` table of each domain's namespace.
    #: Same table name in every domain so the conformed union is a template
    #: rather than a per-domain special case.
    COST_FACTS_TABLE = _agents_cold.COST_FACTS_TABLE

    #: Pipeline executions are the other tiered record; a distinct table because
    #: an execution is not a cost fact and sharing one table would force a union
    #: schema that is mostly nulls.
    EXECUTIONS_TABLE = _pipelines_cold.EXECUTIONS_TABLE

    # -- published schemas, read from each domain's own declaration -----------

    AGENT_COST_COLUMN_TYPES: dict[str, str] = _agents_cold.COST_FACTS_COLUMN_TYPES
    AGENT_COST_KEY_COLUMNS: tuple[str, ...] = _agents_cold.COST_FACTS_KEY_COLUMNS
    PIPELINE_EXECUTION_COLUMN_TYPES: dict[str, str] = _pipelines_cold.EXECUTIONS_COLUMN_TYPES
    PIPELINE_EXECUTION_KEY_COLUMNS: tuple[str, ...] = _pipelines_cold.EXECUTIONS_KEY_COLUMNS

    #: Model invocations. Unlike the two above, this export is written CONTINUOUSLY
    #: from the stream rather than at TTL expiry, so the cold row exists long before
    #: the hot one goes away — which is what makes the UI's archive fallback truthful.
    AGENT_INVOCATIONS_TABLE = _agents_cold.INVOCATIONS_TABLE
    AGENT_INVOCATIONS_COLUMN_TYPES: dict[str, str] = _agents_cold.INVOCATIONS_COLUMN_TYPES
    AGENT_INVOCATIONS_KEY_COLUMNS: tuple[str, ...] = _agents_cold.INVOCATIONS_KEY_COLUMNS
    AGENT_INVOCATIONS_PARTITION_COLUMN = _agents_cold.INVOCATIONS_PARTITION_COLUMN

    #: Every platform event, written continuously by the audit archiver.
    AUDIT_EVENTS_TABLE = _audit_cold.EVENTS_TABLE
    AUDIT_EVENTS_COLUMN_TYPES: dict[str, str] = _audit_cold.EVENTS_COLUMN_TYPES
    AUDIT_EVENTS_KEY_COLUMNS: tuple[str, ...] = _audit_cold.EVENTS_KEY_COLUMNS
    #: Deliveries before an archive-queue message is dead-lettered. The archiver is
    #: single-flight (reserved concurrency 1, as Iceberg takes one commit at a
    #: time) while the SQS poller runs several batches at once, so Lambda throttles
    #: the extra batches and every throttled receive counts as a delivery. At the
    #: default of 3 a busy period dead-lettered good events; 20 receives at the
    #: queue's 6-minute visibility timeout is about two hours of retrying.
    AUDIT_ARCHIVE_MAX_RECEIVE_COUNT = 20
    MODELS_INVOCATIONS_TABLE = _models_cold.INVOCATIONS_TABLE
    MODELS_INVOCATIONS_COLUMN_TYPES: dict[str, str] = _models_cold.INVOCATIONS_COLUMN_TYPES
    MODELS_INVOCATIONS_KEY_COLUMNS: tuple[str, ...] = _models_cold.INVOCATIONS_KEY_COLUMNS
    #: The column the retention delete compares, and the one the table is
    #: partitioned on so Iceberg prunes whole partitions rather than rewriting rows.
    MODELS_INVOCATIONS_PARTITION_COLUMN = _models_cold.INVOCATIONS_PARTITION_COLUMN

    @staticmethod
    def table_bucket_name(resource_prefix: str, environment: str) -> str:
        """Single table bucket per environment. 3–63 chars, lowercase.

        The docstring used to make that claim and enforce none of it, while its
        sibling ``namespace()`` validated its parts. Both take the same
        configuration-supplied values, so the inconsistency meant an uppercase
        letter, an underscore, or an over-long prefix produced a name S3 Tables
        rejects — surfacing as an opaque CloudFormation create error rather than a
        message naming the value.
        """
        name = f"{resource_prefix}-{environment}-cold"
        if not _TABLE_BUCKET_NAME.fullmatch(name):
            raise ValueError(
                f"cold-tier table bucket name {name!r} is not a legal S3 Tables "
                "bucket name: 3-63 characters, lowercase alphanumerics and hyphens, "
                "starting and ending alphanumeric"
            )
        return name

    @staticmethod
    def catalog_id(resource_prefix: str, environment: str) -> str:
        """Athena catalog reference for this environment's table bucket.

        S3 Tables is queried as ``s3tablescatalog/{bucket}``, not as the bare
        catalog — the bare form resolves to no bucket and every query fails with
        a confusing "database not found".
        """
        return f"{ColdTier.CATALOG}/{ColdTier.table_bucket_name(resource_prefix, environment)}"

    @staticmethod
    def namespace(
        resource_prefix: str, environment: str, domain: str, purpose: str = "cost"
    ) -> str:
        """Per-domain, per-purpose namespace, e.g. ``ml2_dev_agents_cost``.

        ``purpose`` is part of the name because a domain can tier more than one
        kind of record: the pipelines domain publishes executions
        (``ml2_dev_pipelines_exec``) and could later publish cost facts
        (``ml2_dev_pipelines_cost``). A single per-domain namespace would put both
        in one place and make the conformed cost union read execution rows it must
        then remember to filter out — a filter that, forgotten anywhere, counts
        executions as money.

        Raises:
            ValueError: If any part is not a legal Glue identifier. A hyphenated
                prefix or domain (``cost-facts``) is accepted by nothing
                downstream, but it fails at CREATE NAMESPACE time inside a custom
                resource — an opaque changeset failure rather than a name anyone
                can read. Rejected here, where the offending value is in the
                message.
        """
        return "_".join(
            _identifier_part(name, value)
            for name, value in (
                ("resource_prefix", resource_prefix),
                ("environment", environment),
                ("domain", domain),
                ("purpose", purpose),
            )
        )

    @staticmethod
    def provisioner_role_name(resource_prefix: str, environment: str) -> str:
        """Role of the shared cold-tier provisioner.

        Named rather than generated so domain stacks can derive its ARN instead of
        resolving a second SSM parameter — every deploy-time SSM read is one more
        thing that must be published before anything can resolve it.
        """
        return f"{resource_prefix}-{environment}-cold-tier-provisioner"

    @staticmethod
    def workgroup(
        resource_prefix: str, environment: str, domain: str, purpose: str = "cost"
    ) -> str:
        """Per-domain, per-purpose Athena workgroup used for that domain's cold writes.

        Per-domain rather than shared: the workgroup pins the result location and
        any data-scan limit, and a shared one would put one domain's query
        results in a bucket another domain can read. It is also the natural place
        to see which domain's tiering is spending on Athena.

        ``purpose`` is in the name for the same reason it is in ``namespace``, and for
        one harder one: a workgroup name is a PHYSICAL identifier. A domain that tiers
        two kinds of record — agents publish both cost facts and invocations — would
        otherwise synthesise two ``AWS::Athena::WorkGroup`` resources with one name,
        and the stack would fail to deploy on the second. Including the purpose also
        scopes each writer's ``athena:StartQueryExecution`` to its own workgroup, so
        the invocations archiver cannot run queries billed and logged under the cost
        workgroup, and Athena spend is attributable per export rather than per domain.
        """
        return f"{resource_prefix}-{environment}-{domain}-{purpose}-cold"

    class SSMPaths:
        """Cross-stack references for the cold tier."""

        @staticmethod
        def table_bucket_arn(resource_prefix: str, environment: str) -> str:
            return f"/{resource_prefix}/{environment}/cold-tier/table-bucket-arn"

        @staticmethod
        def table_bucket_name(resource_prefix: str, environment: str) -> str:
            return f"/{resource_prefix}/{environment}/cold-tier/table-bucket-name"

        @staticmethod
        def provisioner_service_token(resource_prefix: str, environment: str) -> str:
            """Service token for the shared cold-tier custom-resource provider.

            Domain stacks resolve this to create their Lake Formation grant and
            their Iceberg table. Published only AFTER the provider has registered
            itself as a Lake Formation administrator, so a domain that can read
            this token can also be granted.
            """
            return f"/{resource_prefix}/{environment}/cold-tier/provisioner-service-token"
