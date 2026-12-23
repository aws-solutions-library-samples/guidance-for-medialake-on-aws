"""Fakes and builders shared by the collection service tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from domain.access import Caller
from domain.models import Collection, Grant, GranteeKind, GrantLevel, Owner, OwnerKind
from domain.ports import Hit
from domain.services import CollectionService

from .support import TABLE_NAME, TENANT

NOW = datetime(2026, 6, 1, tzinfo=UTC)


class FakeSearcher:
    """An index that returns ``ids`` in order, whatever the query. Stale ids are the point."""

    def __init__(self) -> None:
        self.ids: list[str] = []
        self.calls: list[tuple[int, object]] = []

    def search(self, tenant_id, query, *, size, after=None):
        self.calls.append((size, after))
        start = int(after[0]) + 1 if after else 0
        return [Hit(i, (n,)) for n, i in enumerate(self.ids[start : start + size], start)]


class FakeDepth:
    def __init__(self) -> None:
        self.value: int | None = None

    def max_path_length(self, tenant_id, collection_id):
        return self.value


class FakeScheduler:
    def __init__(self) -> None:
        self.scheduled: list[tuple[str, datetime]] = []
        self.cancelled: list[str] = []

    def schedule(self, tenant_id, collection_id, run_at):
        self.scheduled.append((collection_id, run_at))

    def cancel(self, tenant_id, collection_id):
        self.cancelled.append(collection_id)


def caller(user_id: str, *, admin: bool = False, teams: tuple[str, ...] = ()) -> Caller:
    return Caller(user_id, TENANT, admin, dict.fromkeys(teams, "member"))


OWNER = caller("u-owner")
OTHER = caller("u-other")


class FakeBlockSource:
    """Schema's compiled artifacts by namespace, newest live major first. Counts the calls."""

    def __init__(self) -> None:
        self.schemas: dict[tuple[str, int], dict] = {}
        self.calls: list[str] = []
        self.down = False
        #: ``(namespace, major)`` -> the full version of that major's artifact.
        self.versions: dict[tuple[str, int], str] = {}

    def add(self, namespace: str, major: int, schema: dict) -> None:
        self.schemas[(namespace, major)] = schema

    def block_schema(self, tenant_id, namespace):
        from domain.errors import CollectionValidationError
        from domain.ports import BlockSchema

        from shared_utilities.schema_client import SchemaUnavailableError

        self.calls.append(namespace)
        if self.down:
            raise SchemaUnavailableError("down")
        majors = [m for ns, m in self.schemas if ns == namespace]
        if not majors:
            raise CollectionValidationError(
                "no such block", error_code="TYPE_BLOCK_INVALID", field="block"
            )
        major = max(majors)
        return BlockSchema(
            namespace,
            major,
            f"hash-{namespace}-{major}",
            self.schemas[(namespace, major)],
            self.versions.get((namespace, major), f"{major}.0.0"),
        )


#: ``open`` accepts any object; ``demo`` has two majors, the newest (2) stricter than the first.
OPEN_SCHEMA = {"type": "object"}
DEMO_V1 = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "year": {"type": "integer", "minimum": 1900}},
    "additionalProperties": False,
}
DEMO_V2 = {**DEMO_V1, "required": ["title"]}


def block_source() -> FakeBlockSource:
    source = FakeBlockSource()
    source.add("open_ns", 1, OPEN_SCHEMA)
    source.add("demo_ns", 1, DEMO_V1)
    source.add("demo_ns", 2, DEMO_V2)
    return source


def seed_types(types_repo) -> None:
    """The types the service tests use besides ``default``: ``open`` and ``demo``."""
    from domain.models import CollectionType, TypeBlockRef

    for type_id, namespace in (("open", "open_ns"), ("demo", "demo_ns")):
        types_repo.seed(
            CollectionType(
                tenant_id=TENANT,
                type_id=type_id,
                name=type_id.title(),
                block=TypeBlockRef(namespace=namespace),
                created_by="u",
                updated_by="u",
            )
        )


def build_service(
    repo, searcher, depth, scheduler, *, source=None, **extra: Any
) -> CollectionService:
    import boto3
    from domain.metadata_validation import MetadataValidator
    from domain.types_service import TypeCatalog
    from infra.aux_repositories import TypeRepository

    ids = iter(f"c{n:03d}" for n in range(1, 10_000))
    types_repo = TypeRepository(
        TABLE_NAME, TENANT, dynamodb=boto3.resource("dynamodb", region_name="us-east-1")
    )
    seed_types(types_repo)
    return CollectionService(
        repo,
        tenant_id=TENANT,
        searcher=searcher,
        subtree_depth=depth,
        scheduler=scheduler,
        types=TypeCatalog(types_repo, TENANT),
        metadata_validator=MetadataValidator(source or block_source()),
        clock=lambda: NOW,
        id_factory=lambda: next(ids),
        **extra,
    )


def grant_to(repo, collection_id, user_id, level=GrantLevel.VIEWER, **extra):
    repo.set_grant(
        collection_id,
        Grant(
            grantee_kind=GranteeKind.USER,
            grantee_id=user_id,
            level=level,
            granted_by="u-owner",
            **extra,
        ),
        updated_by="u-owner",
    )


def make(service, name="Alpha", parent=None, who=OWNER, **kw):
    return service.create(who, name=name, parent_id=parent, **kw).collection


def chain_of(repo, length, root="deep"):
    """``root`` with ``length`` nested collections below it, written directly. Returns the last id."""

    def row(cid, parent, path):
        return Collection(
            tenant_id=TENANT,
            collection_id=cid,
            name=cid,
            owner=Owner(kind=OwnerKind.USER, id="u-owner"),
            parent_id=parent,
            path=path,
            created_by="u-owner",
            updated_by="u-owner",
        )

    repo.create(row(root, None, []))
    parent = root
    for n in range(length):
        repo.create(row(f"{root}-{n}", parent, [root, *[f"{root}-{k}" for k in range(n)]]))
        parent = f"{root}-{n}"
    return parent
