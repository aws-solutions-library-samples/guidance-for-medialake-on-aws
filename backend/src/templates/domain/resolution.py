"""Version resolution for shared resources — one pure planner for install, upgrade, uninstall.

Given what an entry release asks for and what the tenant already runs, decide per
resource whether to **create** it, **adopt** the copy that is already there, **upgrade**
that copy, **release** it, or **block** the whole install with a reason and a remedy.

The rules, in the order they are applied:

* **A resource exists once.** The identity is ``(kind, resource_ref)`` per partition
  (:mod:`domain.sharing`); a second package asking for it is a second *consumer*, never a
  second copy.
* **No churn on install.** If the installed version already satisfies the installing
  entry's declared range, it is adopted as-is — installing B must not move A's resource
  just because a newer version exists.
* **Upgrade only within every consumer's range.** When the installed version is below the
  new entry's minimum, the target must satisfy the new range *and* every other consumer's
  range. The author's pinned version is preferred when it qualifies.
* **Never downgrade.** An installed version above the new range blocks; the remedy is a
  release of the installing entry that accepts it.
* **All or nothing.** One blocked resource makes the whole resolution non-executable, so
  nothing is created.

**Compatibility is the declared range.** A consumer's ``declared_range`` is its promise
about which versions work. Each consumer of an adopted or upgraded resource is also
labelled :attr:`Compatibility.PINNED` (the final version is the exact one its release was
published against) or :attr:`Compatibility.DECLARED` (inside its range, never published
together), so a preview can say which combinations an author actually shipped.

This module is pure: callers load the installed state, the published versions and — only
for remedies — the releases of blocking entries, and pass them in.

"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from domain.errors import InstallBlockedError, InvalidManifestError
from domain.semver import Version, satisfies
from domain.sharing import IDENTITY_RETAINED_ON_REMOVAL, allows_private_instance, resource_key

__all__ = [
    "Action",
    "BlockReason",
    "Blocker",
    "Compatibility",
    "Consumer",
    "ConsumerImpact",
    "EntryRelease",
    "InstalledResource",
    "Intent",
    "Remedy",
    "RequestedResource",
    "Resolution",
    "ResolutionInput",
    "ResourceResolution",
    "ResourceScope",
    "ResourceState",
    "resolve",
]


# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------


class Intent(StrEnum):
    """Why the resolution is being asked for. Changes only the churn rule."""

    #: First install of an entry. Adopt anything that already satisfies the range.
    INSTALL = "install"
    #: Moving an installed entry to a new release. Move shared resources towards the
    #: release's pinned versions when every other consumer allows it.
    UPGRADE = "upgrade"
    #: Removing an installed entry. Every resource it consumes is released.
    UNINSTALL = "uninstall"


class Action(StrEnum):
    CREATE = "create"
    ADOPT = "adopt"
    UPGRADE = "upgrade"
    RELEASE = "release"
    BLOCKED = "blocked"


class ResourceState(StrEnum):
    """Lifecycle of one installed resource record."""

    #: A create is in flight under a lease.
    PENDING = "pending"
    LIVE = "live"
    #: An upgrade is in flight under a lease.
    UPGRADING = "upgrading"
    #: No longer managed: the tenant modified it and its last consumer left, so it was
    #: kept rather than deleted. It still holds its destination identity.
    RETAINED = "retained"
    #: Deleted or archived at its destination. Kept as a marker so a restore can bring
    #: it back as the same shared resource, and so a reinstall knows what happened.
    REMOVED = "removed"


class ResourceScope(StrEnum):
    TENANT = "tenant"
    #: Lives in the deployment-wide ``SYSTEM`` partition and is upgraded on deploy only.
    PLATFORM = "platform"


class BlockReason(StrEnum):
    #: No version satisfies the new range and every other consumer's range.
    INCOMPATIBLE_CONSUMER = "incompatible_consumer"
    #: The installed version is above the new range. Downgrades are never made.
    INSTALLED_TOO_NEW = "installed_too_new"
    #: A platform-scope resource outside the new range; only a deploy upgrades it.
    PLATFORM_MANAGED = "platform_managed"
    #: The destination identity is held by something no installation manages.
    UNMANAGED_CONFLICT = "unmanaged_conflict"
    #: Another job holds the resource's lease.
    RESOURCE_BUSY = "resource_busy"
    #: The catalog has no published version inside the requested range.
    NO_PUBLISHED_VERSION = "no_published_version"
    #: ``instance: private`` on an identity-bearing kind.
    PRIVATE_NOT_ALLOWED = "private_not_allowed"
    #: Archived at a destination that keeps the identity held while archived, so a
    #: fresh create would collide with it. Restore it there, or delete it.
    ARCHIVED_IN_DESTINATION = "archived_in_destination"


class Compatibility(StrEnum):
    #: The final version is the one this consumer's release was published against.
    PINNED = "pinned"
    #: Inside this consumer's declared range, but never published together with it.
    DECLARED = "declared"


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RequestedResource:
    """One resource reference of the entry release being installed."""

    logical_id: str
    kind: str
    resource_ref: str
    declared_range: str
    #: The version the publisher resolved this reference to when the release was built.
    pinned_version: str
    #: ``instance: private`` — this installation gets its own copy (instance kinds only).
    private: bool = False


@dataclass(frozen=True)
class Consumer:
    """One installation's use of an installed resource."""

    installation: str
    logical_id: str
    declared_range: str
    pinned_version: str


@dataclass(frozen=True)
class InstalledResource:
    """What the tenant runs for one resource key."""

    kind: str
    resource_ref: str
    version: str
    state: ResourceState = ResourceState.LIVE
    scope: ResourceScope = ResourceScope.TENANT
    consumers: tuple[Consumer, ...] = ()
    #: The owning installation's key, for a private instance.
    instance: str | None = None
    #: The job holding this record's lease, if any.
    lease_job_id: str | None = None
    #: Why a ``REMOVED`` marker was removed, as a ``domain.lineage`` reason.
    removed_reason: str = ""

    @property
    def key(self) -> str:
        return resource_key(self.kind, self.resource_ref, instance=self.instance)


@dataclass(frozen=True)
class EntryRelease:
    """A published release of an entry, reduced to what a remedy needs."""

    version: str
    #: ``resource_ref -> declared_range`` for every reference in the release.
    ranges: Mapping[str, str]


@dataclass(frozen=True)
class ResolutionInput:
    #: The installation being installed, upgraded or uninstalled (``plane:entry_id``).
    installation: str
    intent: Intent
    requested: Sequence[RequestedResource]
    #: Every installed resource that the request references **or** that this
    #: installation currently consumes, keyed by :func:`domain.sharing.resource_key`.
    installed: Mapping[str, InstalledResource]
    #: ``resource_ref -> published versions`` (withdrawn versions excluded by the caller).
    published: Mapping[str, Sequence[str]]
    #: ``installation -> its published releases``. Read only to suggest remedies, so it
    #: may be empty; a blocker then simply carries no remedy.
    entry_releases: Mapping[str, Sequence[EntryRelease]] = field(default_factory=dict)
    #: Resource keys whose destination identity is held by something no installation
    #: manages (found by the preview's identity lookup), with a description of the holder.
    foreign_holders: Mapping[str, str] = field(default_factory=dict)
    #: The job asking. A lease held by this job is not a conflict — it is a retry.
    job_id: str | None = None
    #: The platform deploy is asking (the hydration installer). It is the one caller a
    #: platform-scope resource may be upgraded by — "upgraded on deploy only" — so for it
    #: such a resource follows the ordinary rules: moved forward within every other
    #: consumer's range, never downgraded. For every other caller it stays read-only.
    #:
    #: Before this existed nothing could upgrade one: the deploy's hydrate route plans
    #: through this same resolver, which refused every platform-scope resource outside
    #: the new range as ``PLATFORM_MANAGED`` — "upgraded by a platform deploy" — while
    #: being that deploy. A platform view shipped at 1.0.0 stayed at 1.0.0 forever.
    platform_deploy: bool = False


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConsumerImpact:
    installation: str
    logical_id: str
    declared_range: str
    pinned_version: str
    compatibility: Compatibility

    def to_api_response(self) -> dict[str, Any]:
        return {
            "installation": self.installation,
            "logical_id": self.logical_id,
            "declared_range": self.declared_range,
            "pinned_version": self.pinned_version,
            "compatibility": self.compatibility.value,
        }


@dataclass(frozen=True)
class Remedy:
    """What would clear a blocker: upgrade ``installation`` to ``upgrade_to``.

    ``upgrade_to`` is ``None`` when no published release of that entry would clear it.
    """

    installation: str
    upgrade_to: str | None

    def to_api_response(self) -> dict[str, Any]:
        return {"installation": self.installation, "upgrade_to": self.upgrade_to}


@dataclass(frozen=True)
class Blocker:
    reason: BlockReason
    message: str
    #: The installations whose ranges or leases cause the block.
    blocking: tuple[str, ...] = ()
    remedies: tuple[Remedy, ...] = ()

    def to_api_response(self) -> dict[str, Any]:
        return {
            "reason": self.reason.value,
            "message": self.message,
            "blocking": list(self.blocking),
            "remedies": [r.to_api_response() for r in self.remedies],
        }


@dataclass(frozen=True)
class ResourceResolution:
    kind: str
    resource_ref: str
    resource_key: str
    action: Action
    #: ``None`` for a resource this installation consumed before and no longer requests.
    logical_id: str | None = None
    from_version: str | None = None
    to_version: str | None = None
    #: Every consumer after this resolution, labelled pinned or declared.
    impacts: tuple[ConsumerImpact, ...] = ()
    blocker: Blocker | None = None
    #: RELEASE only: no consumer remains, so the resource becomes a removal candidate.
    last_consumer: bool = False
    #: Consumers whose ranges kept an UPGRADE intent below the release's pinned version.
    held_back_by: tuple[str, ...] = ()
    #: UPGRADE only: the resource is a marker Templates itself removed, and this
    #: operation brings it back by publishing the release onto its held identity.
    revive: bool = False

    def to_api_response(self) -> dict[str, Any]:
        return {
            "logical_id": self.logical_id,
            "kind": self.kind,
            "resource_ref": self.resource_ref,
            "resource_key": self.resource_key,
            "action": self.action.value,
            "from_version": self.from_version,
            "to_version": self.to_version,
            "impacts": [i.to_api_response() for i in self.impacts],
            "blocker": self.blocker.to_api_response() if self.blocker else None,
            "last_consumer": self.last_consumer,
            "held_back_by": list(self.held_back_by),
            "revive": self.revive,
        }


@dataclass(frozen=True)
class Resolution:
    installation: str
    intent: Intent
    resources: tuple[ResourceResolution, ...]

    @property
    def blocked(self) -> tuple[ResourceResolution, ...]:
        return tuple(r for r in self.resources if r.action is Action.BLOCKED)

    @property
    def executable(self) -> bool:
        return not self.blocked

    def assert_executable(self) -> None:
        """Raise ``TEMPLATE-033`` carrying every blocker, or return."""
        if self.executable:
            return
        summary = "; ".join(
            f"{r.resource_ref}: {r.blocker.message}" for r in self.blocked if r.blocker
        )
        raise InstallBlockedError(
            f"{self.installation} cannot be {self.intent.value}ed: {summary}",
            blockers=[r.to_api_response() for r in self.blocked],
        )

    def to_api_response(self) -> dict[str, Any]:
        return {
            "installation": self.installation,
            "intent": self.intent.value,
            "executable": self.executable,
            "resources": [r.to_api_response() for r in self.resources],
            "blockers": [r.to_api_response() for r in self.blocked],
        }


# ---------------------------------------------------------------------------
# The planner
# ---------------------------------------------------------------------------


def resolve(inp: ResolutionInput) -> Resolution:
    """Resolve every requested resource, then release what is no longer requested.

    Raises:
        InvalidManifestError: (``TEMPLATE-004``) when the request names one shared
            resource under two logical ids — one installation is one consumer — or when
            an uninstall carries requested resources.
    """
    requested = list(inp.requested)
    if inp.intent is Intent.UNINSTALL and requested:
        raise InvalidManifestError("an uninstall resolution takes no requested resources")

    seen: dict[str, str] = {}
    results: list[ResourceResolution] = []
    for req in requested:
        key = _key_for(req, inp.installation)
        if key in seen:
            raise InvalidManifestError(
                f"{req.resource_ref!r} is referenced twice in one release "
                f"({seen[key]!r} and {req.logical_id!r}); reference a shared resource once"
            )
        seen[key] = req.logical_id
        results.append(_resolve_one(req, key, inp))

    results.extend(_releases(inp, requested_keys=set(seen)))
    return Resolution(installation=inp.installation, intent=inp.intent, resources=tuple(results))


def _key_for(req: RequestedResource, installation: str) -> str:
    if req.private and allows_private_instance(req.kind):
        return resource_key(req.kind, req.resource_ref, instance=installation)
    # An invalid `private` on an identity kind is reported as a blocker by
    # `_resolve_one`, against the shared key it would otherwise have collided with.
    return resource_key(req.kind, req.resource_ref)


def _resolve_one(req: RequestedResource, key: str, inp: ResolutionInput) -> ResourceResolution:
    def blocked(reason: BlockReason, message: str, **kw: Any) -> ResourceResolution:
        inst = inp.installed.get(key)
        return ResourceResolution(
            kind=req.kind,
            resource_ref=req.resource_ref,
            resource_key=key,
            logical_id=req.logical_id,
            action=Action.BLOCKED,
            from_version=inst.version if inst else None,
            blocker=Blocker(reason=reason, message=message, **kw),
        )

    if req.private and not allows_private_instance(req.kind):
        return blocked(
            BlockReason.PRIVATE_NOT_ALLOWED,
            f"{req.kind!r} resources are identity-bearing and are always shared; "
            "remove `instance: private` from the reference",
        )

    candidates = _candidates(req, inp.published.get(req.resource_ref, ()))
    if not candidates:
        return blocked(
            BlockReason.NO_PUBLISHED_VERSION,
            f"no published version of {req.resource_ref!r} satisfies {req.declared_range!r}",
        )

    if key in inp.foreign_holders:
        return blocked(
            BlockReason.UNMANAGED_CONFLICT,
            f"{inp.foreign_holders[key]} already holds this identity and is not managed by "
            "any installed template; rename or remove it, then install again",
        )

    inst = inp.installed.get(key)
    me = _self_consumer(req, inp.installation)

    if inst is None:
        target = _prefer(req.pinned_version, candidates)
        return _landing(req, key, Action.CREATE, None, target, others=(), me=me)

    if inst.state is ResourceState.REMOVED:
        if req.kind in REVIVED_BY_REPUBLISH and inst.removed_reason in TEMPLATE_REMOVAL_REASONS:
            # Templates itself retired it (an uninstall, a rollback, a supersede), so
            # installing it again is the tenant asking for it back, not overriding an
            # archive of their own. The identity is still held, so it cannot be created;
            # it is republished onto that identity as a new version instead, which is
            # how these kinds are upgraded anyway (see design: schema-reinstall-after-uninstall).
            target = _prefer(req.pinned_version, candidates)
            others = tuple(c for c in inst.consumers if c.installation != inp.installation)
            return replace(
                _landing(req, key, Action.UPGRADE, inst.version, target, others, me),
                revive=True,
            )
        if req.kind in IDENTITY_RETAINED_ON_REMOVAL:
            return blocked(
                BlockReason.ARCHIVED_IN_DESTINATION,
                _archived_message(req.kind, req.resource_ref, inst.version),
            )
        # The destination deleted it and the identity is free: install it afresh.
        target = _prefer(req.pinned_version, candidates)
        return _landing(req, key, Action.CREATE, None, target, others=(), me=me)

    if inst.state is ResourceState.RETAINED:
        return blocked(
            BlockReason.UNMANAGED_CONFLICT,
            f"{req.resource_ref!r} {inst.version} was kept after its last template was "
            "removed and is now tenant-owned; remove it, then install again",
        )

    busy_by = inst.lease_job_id if inst.lease_job_id != inp.job_id else None
    if inst.state in (ResourceState.PENDING, ResourceState.UPGRADING) and inst.lease_job_id is None:
        busy_by = "an unfinished job"
    if busy_by:
        return blocked(
            BlockReason.RESOURCE_BUSY,
            f"{req.resource_ref!r} is being changed by {busy_by}; try again when it finishes",
        )
    if inst.state is ResourceState.PENDING:
        # Our own lease on a create that did not finish: this is a retry of the create.
        return _landing(req, key, Action.CREATE, None, inst.version, others=(), me=me)

    installed = Version.parse(inst.version)
    others = tuple(c for c in inst.consumers if c.installation != inp.installation)
    in_range = satisfies(req.declared_range, inst.version)

    if inst.scope is ResourceScope.PLATFORM and not inp.platform_deploy:
        if in_range:
            return _landing(req, key, Action.ADOPT, inst.version, inst.version, others, me)
        return blocked(
            BlockReason.PLATFORM_MANAGED,
            f"{req.resource_ref!r} {inst.version} is platform-managed and outside "
            f"{req.declared_range!r}; it is upgraded by a platform deploy, not by an install",
        )
    # The deploy itself: a platform-scope resource is upgraded like any shared resource —
    # within every other consumer's range (a tenant package adopting it read-only still
    # holds it back), never downgraded.

    acceptable = tuple(
        v for v in candidates if v > installed and all(_admits(c, v) for c in others)
    )

    if in_range:
        if inp.intent is not Intent.UPGRADE:
            return _landing(req, key, Action.ADOPT, inst.version, inst.version, others, me)
        return _upgrade_intent(req, key, inst, installed, acceptable, others, me)

    if all(v < installed for v in candidates):
        return blocked(
            BlockReason.INSTALLED_TOO_NEW,
            f"{req.resource_ref!r} {inst.version} is installed and this release only accepts "
            f"{req.declared_range!r}; installed resources are never downgraded",
            blocking=tuple(sorted({c.installation for c in others})),
            remedies=(
                Remedy(
                    inp.installation,
                    _newest_release_admitting(
                        inp.entry_releases.get(inp.installation, ()), req.resource_ref, installed
                    ),
                ),
            ),
        )

    if acceptable:
        target = _prefer(req.pinned_version, acceptable)
        return _landing(req, key, Action.UPGRADE, inst.version, target, others, me)

    target, blockers = _least_blocked(candidates, others)
    return blocked(
        BlockReason.INCOMPATIBLE_CONSUMER,
        f"needs {req.resource_ref!r} {target} (installed: {inst.version}), which "
        + ", ".join(f"{c.installation} ({c.declared_range})" for c in blockers)
        + " does not accept",
        blocking=tuple(c.installation for c in blockers),
        remedies=tuple(
            Remedy(
                c.installation,
                _newest_release_admitting(
                    inp.entry_releases.get(c.installation, ()), req.resource_ref, target
                ),
            )
            for c in blockers
        ),
    )


def _upgrade_intent(
    req: RequestedResource,
    key: str,
    inst: InstalledResource,
    installed: Version,
    acceptable: tuple[Version, ...],
    others: tuple[Consumer, ...],
    me: Consumer,
) -> ResourceResolution:
    """An installed entry is moving to a new release whose range the resource satisfies.

    Move towards the release's pinned version as far as every other consumer allows, and
    report who held it back. Never past the pin: the author did not ship that combination.
    """
    pinned = _parse_or_none(req.pinned_version)
    if pinned is None or pinned <= installed:
        return _landing(req, key, Action.ADOPT, inst.version, inst.version, others, me)
    reachable = tuple(v for v in acceptable if v <= pinned)
    held_back = tuple(sorted({c.installation for c in others if not _admits(c, pinned)}))
    if not reachable:
        return _landing(
            req, key, Action.ADOPT, inst.version, inst.version, others, me, held_back=held_back
        )
    return _landing(
        req, key, Action.UPGRADE, inst.version, max(reachable), others, me, held_back=held_back
    )


def _releases(inp: ResolutionInput, *, requested_keys: set[str]) -> list[ResourceResolution]:
    """Resources this installation consumes that its (new) release no longer requests."""
    out: list[ResourceResolution] = []
    for key in sorted(inp.installed):
        inst = inp.installed[key]
        mine = [c for c in inst.consumers if c.installation == inp.installation]
        if not mine or key in requested_keys:
            continue
        remaining = tuple(c for c in inst.consumers if c.installation != inp.installation)
        out.append(
            ResourceResolution(
                kind=inst.kind,
                resource_ref=inst.resource_ref,
                resource_key=key,
                logical_id=mine[0].logical_id,
                action=Action.RELEASE,
                from_version=inst.version,
                to_version=inst.version,
                impacts=tuple(_impact(c, Version.parse(inst.version)) for c in remaining),
                last_consumer=not remaining,
            )
        )
    return out


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _candidates(req: RequestedResource, published: Iterable[str]) -> tuple[Version, ...]:
    """Published versions inside the requested range, ascending."""
    return tuple(sorted(Version.parse(v) for v in published if satisfies(req.declared_range, v)))


def _admits(consumer: Consumer, version: Version) -> bool:
    return satisfies(consumer.declared_range, str(version))


def _parse_or_none(text: str | None) -> Version | None:
    try:
        return Version.parse(text) if text else None
    except InvalidManifestError:
        return None


def _prefer(pinned: str | None, options: Sequence[Version]) -> Version:
    """The pinned version when it is one of ``options``, else the highest option."""
    pin = _parse_or_none(pinned)
    return pin if pin is not None and pin in options else max(options)


def _least_blocked(
    candidates: Sequence[Version], others: Sequence[Consumer]
) -> tuple[Version, tuple[Consumer, ...]]:
    """The candidate that the fewest other consumers refuse (highest on a tie).

    Choosing the target this way makes the reported blockers the smallest set whose
    upgrade would unblock the install, rather than every consumer that refuses the
    newest version.
    """
    best: tuple[int, Version] | None = None
    for v in sorted(candidates, reverse=True):  # highest first, so a tie keeps the highest
        refusing = sum(1 for c in others if not _admits(c, v))
        if best is None or refusing < best[0]:
            best = (refusing, v)
    assert best is not None  # candidates is non-empty by the caller's guard
    target = best[1]
    return target, tuple(
        sorted((c for c in others if not _admits(c, target)), key=lambda c: c.installation)
    )


def _newest_release_admitting(
    releases: Iterable[EntryRelease], resource_ref: str, version: Version
) -> str | None:
    """The newest release of an entry that would accept ``version`` of ``resource_ref``.

    A release that no longer references the resource at all also clears the block — it
    stops being a consumer.
    """
    ok = [
        Version.parse(r.version)
        for r in releases
        if resource_ref not in r.ranges or satisfies(r.ranges[resource_ref], str(version))
    ]
    return str(max(ok)) if ok else None


def _self_consumer(req: RequestedResource, installation: str) -> Consumer:
    return Consumer(
        installation=installation,
        logical_id=req.logical_id,
        declared_range=req.declared_range,
        pinned_version=req.pinned_version,
    )


def _impact(c: Consumer, final: Version) -> ConsumerImpact:
    pinned = _parse_or_none(c.pinned_version)
    return ConsumerImpact(
        installation=c.installation,
        logical_id=c.logical_id,
        declared_range=c.declared_range,
        pinned_version=c.pinned_version,
        compatibility=Compatibility.PINNED if pinned == final else Compatibility.DECLARED,
    )


#: Removal reasons that mean Templates removed the resource itself, not the tenant at the
#: destination. The values of ``domain.lineage.REMOVED_BY_ROLLBACK`` / ``REMOVED_BY_SUPERSEDE``
#: and ``infra.installation_effects.REMOVED_BY_UNINSTALL``, spelled out here because the
#: domain cannot import infra; a test holds them equal.
TEMPLATE_REMOVAL_REASONS = frozenset({"uninstalled", "rolled_back", "superseded"})

#: Identity-retaining kinds whose removal Templates can undo on reinstall, publishing the
#: release onto the identity the destination still holds:
#:
#: * **schema** — a block whose majors are all deprecated accepts a new major, and publishing
#:   it governs the namespace again;
#: * **prompt** — the archived prompt is restored first (the destination's ``revive_path``),
#:   then the release is published as its next version through the ordinary update path.
#:
#: Only Templates' own removals are undone (``TEMPLATE_REMOVAL_REASONS``): a prompt or schema
#: the tenant archived stays archived until the tenant restores it.
REVIVED_BY_REPUBLISH = frozenset({"schema", "prompt"})


def _archived_message(kind: str, resource_ref: str, version: str) -> str:
    """Why an identity-retaining resource cannot be installed, naming real remedies only."""
    if kind == "prompt":
        return (
            f"{resource_ref!r} {version} is archived in the Prompts service, which still holds "
            "its name; restore it there, then install again"
        )
    return (
        f"{resource_ref!r} {version} was archived in its destination by someone in this "
        "tenant, and the destination still holds its name; it cannot be installed again "
        "over that archive"
    )


def _landing(
    req: RequestedResource,
    key: str,
    action: Action,
    from_version: str | None,
    to_version: Version | str,
    others: Sequence[Consumer],
    me: Consumer,
    *,
    held_back: tuple[str, ...] = (),
) -> ResourceResolution:
    final = to_version if isinstance(to_version, Version) else Version.parse(to_version)
    return ResourceResolution(
        kind=req.kind,
        resource_ref=req.resource_ref,
        resource_key=key,
        logical_id=req.logical_id,
        action=action,
        from_version=from_version,
        to_version=str(final),
        impacts=tuple(_impact(c, final) for c in (*others, me)),
        held_back_by=held_back,
    )
