"""Vector routing entity (L1) — pure Python, no AWS imports.

The alias **above** OpenSearch. One record per logical capability, mapping a
selector a caller can express to one or more physical targets it need not know
about.

This layer is deliberately not implemented *as* an OpenSearch alias. A target may
be an ``opensearch_alias``, a concrete ``opensearch_index``, or an
``s3_vector_index`` — and S3 Vectors has no alias concept at all, so any routing
indirection living inside OpenSearch could only ever cover half the fleet. This one
covers both, uniformly.

What that buys, none of which the previous single-``physical_index_name`` model
could express:

* **Zero-downtime rebuild** — two targets, write to the new one, read both, drop
  the old.
* **Cross-index fan-out** — one capability spanning several physical geometries.
* **Backend swap** — an edit to ``targets``, with no caller change.
* **Per-tenant isolation** — repoint reads at a filtered alias later, as a data
  change.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, field_validator, model_validator

from shared_utilities.models import InternalModel

__all__ = [
    "QueryStrategy",
    "RouteStatus",
    "RouteTarget",
    "TargetKind",
    "TargetRole",
    "VectorRoute",
    "VectorRouteError",
    "resolve_route",
    "validate_route_against_indexes",
]


class VectorRouteError(ValueError):
    """Raised when a route is internally inconsistent or cannot be resolved."""


class RouteAmbiguousError(VectorRouteError):
    """Raised when a selector matches several equally eligible routes.

    Surfaces as a **409**, not a tie-break. The behaviour this replaces sorted on
    ``(not is_default, not is_system, created_at)`` and took the first — which
    resolves a registry mistake by *write order*, so nobody learns the registry is
    ambiguous until vectors are already in the wrong graph.
    """


class RouteNotFoundError(VectorRouteError):
    """Raised when a selector matches no active route.

    Surfaces as a **404** with the selector echoed back. Never a fallback to a
    broader selector: a silently substituted index returns plausible, wrong
    neighbours.
    """


class TargetKind(StrEnum):
    """What a route target addresses.

    The reason this layer sits above OpenSearch rather than inside it.
    """

    #: The normal case — OpenSearch's own read/write alias pair.
    OPENSEARCH_ALIAS = "opensearch_alias"
    #: A concrete index, bypassing the alias — migration, forensics, or an index
    #: that predates the convention.
    OPENSEARCH_INDEX = "opensearch_index"
    #: An S3 Vectors index, which has no alias concept.
    S3_VECTOR_INDEX = "s3_vector_index"


class TargetRole(StrEnum):
    """What a target may be used for."""

    READ_WRITE = "read_write"
    READ_ONLY = "read_only"
    WRITE_ONLY = "write_only"


class QueryStrategy(StrEnum):
    """How a read spanning several targets is combined."""

    #: Exactly one target answers.
    SINGLE = "single"
    #: Reciprocal rank fusion across targets.
    FAN_OUT_RRF = "fan_out_rrf"
    #: Highest score per document across targets.
    #:
    #: The correct choice when every target shares one vector space (Marengo's
    #: visual/audio/transcription families do): cosine scores are then directly
    #: comparable across indexes, so this is EXACTLY equivalent to a single-index
    #: query rather than an approximation. RRF would be strictly worse there — it
    #: discards the comparable scores it exists to work around.
    FAN_OUT_MAX = "fan_out_max"


class RouteStatus(StrEnum):
    """Whether a route participates in resolution."""

    ACTIVE = "active"
    DISABLED = "disabled"


class RouteTarget(InternalModel):
    """One physical destination behind a logical route."""

    index_id: str
    target_kind: str
    read_target: str = ""
    write_target: str = ""
    role: str = TargetRole.READ_WRITE.value
    #: Score weighting for fan-out. Ignored when ``query_strategy`` is ``single``.
    weight: float = 1.0

    @field_validator("index_id")
    @classmethod
    def _require_index_id(cls, value: str) -> str:
        text = str(value or "").strip()
        if not text:
            raise ValueError("a route target must name an index_id")
        return text

    @field_validator("target_kind")
    @classmethod
    def _known_kind(cls, value: str) -> str:
        if value not in {k.value for k in TargetKind}:
            raise ValueError(
                f"unknown target_kind {value!r}; expected {sorted(k.value for k in TargetKind)}"
            )
        return value

    @field_validator("role")
    @classmethod
    def _known_role(cls, value: str) -> str:
        if value not in {r.value for r in TargetRole}:
            raise ValueError(
                f"unknown target role {value!r}; expected {sorted(r.value for r in TargetRole)}"
            )
        return value

    @model_validator(mode="after")
    def _addresses_match_role(self) -> RouteTarget:
        """A target must carry the address its role promises.

        A ``read_write`` target with a blank ``write_target`` looks usable and
        fails at the first write; catching it at declaration is the difference
        between a config error and a half-written batch.
        """
        if (
            self.role in (TargetRole.READ_WRITE.value, TargetRole.READ_ONLY.value)
            and not self.read_target
        ):
            raise ValueError(f"target {self.index_id!r} has role {self.role!r} but no read_target")
        if (
            self.role in (TargetRole.READ_WRITE.value, TargetRole.WRITE_ONLY.value)
            and not self.write_target
        ):
            raise ValueError(f"target {self.index_id!r} has role {self.role!r} but no write_target")
        return self

    @property
    def is_readable(self) -> bool:
        return self.role in (TargetRole.READ_WRITE.value, TargetRole.READ_ONLY.value)

    @property
    def is_writable(self) -> bool:
        return self.role in (TargetRole.READ_WRITE.value, TargetRole.WRITE_ONLY.value)


class VectorRoute(InternalModel):
    """A logical capability mapped onto physical targets."""

    route_id: str
    #: The logical handle callers use — and, now that physical names are generic,
    #: the only semantic surface in the whole plane.
    alias: str
    name: str = ""

    # --- selector: how a caller finds this route without knowing its name ---
    modality: str
    representation: str
    granularity: str
    dimension: int = Field(..., ge=1)
    #: WHICH MODEL'S SPACE the vectors live in (`marengo-3.0`, `marengo-3.5`, …).
    #:
    #: Width alone cannot tell two spaces apart: Marengo 3.0 and Marengo 3.5 are
    #: both 512-d cosine and are NOT comparable — a 3.5 query vector against a 3.0
    #: index ranks confidently and wrongly. So the space is the fifth selector
    #: component, and at most one route may answer each 5-tuple. `None` means
    #: "not declared", which keeps every route written before this field existed
    #: resolvable exactly as it was.
    embedding_space: str | None = None
    #: At most one default per 3-part selector, so an UNDERSPECIFIED resolve still
    #: has one answer.
    is_default: bool = False

    targets: list[RouteTarget] = Field(default_factory=list)
    #: EXPLICIT, never derived from ``role``.
    #:
    #: Deriving "the target whose role permits writes" is correct exactly until two
    #: targets do, at which point writes split silently across two graphs and
    #: neither is complete. ``None`` is legal and meaningful: a read-only route is
    #: a query view.
    write_index_id: str | None = None
    query_strategy: str = QueryStrategy.SINGLE.value

    status: str = RouteStatus.ACTIVE.value
    is_system: bool = False

    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str | None = None
    version: int = 1

    @field_validator("route_id", "alias", "modality", "representation", "granularity")
    @classmethod
    def _require_non_blank(cls, value: str) -> str:
        text = str(value or "").strip()
        if not text:
            raise ValueError("must not be blank")
        return text

    @field_validator("query_strategy")
    @classmethod
    def _known_strategy(cls, value: str) -> str:
        if value not in {s.value for s in QueryStrategy}:
            raise ValueError(
                f"unknown query_strategy {value!r}; expected "
                f"{sorted(s.value for s in QueryStrategy)}"
            )
        return value

    @model_validator(mode="after")
    def _write_target_is_writable(self) -> VectorRoute:
        """``write_index_id`` must name a target that can actually be written.

        Invariant 2. Without this a route can name a write target that is
        ``read_only`` or absent entirely, and the write fails at the last possible
        moment with an error about an index rather than about the route.
        """
        if self.write_index_id is None:
            return self

        writable = {t.index_id for t in self.targets if t.is_writable}
        if self.write_index_id not in writable:
            named = {t.index_id for t in self.targets}
            reason = (
                "is not one of its targets"
                if self.write_index_id not in named
                else "names a read_only target"
            )
            raise ValueError(
                f"route {self.alias!r} declares write_index_id "
                f"{self.write_index_id!r}, which {reason} "
                f"(targets: {sorted(named) or 'none'})"
            )
        return self

    @model_validator(mode="after")
    def _single_strategy_has_one_readable_target(self) -> VectorRoute:
        """A ``single`` route with several readable targets is a silent fan-out.

        Invariant 5's structural half: the caller asked for one answer, and reading
        two indexes without fusing them returns whichever the client happened to
        merge first.
        """
        if self.query_strategy != QueryStrategy.SINGLE.value:
            return self
        readable = [t for t in self.targets if t.is_readable]
        if len(readable) > 1:
            raise ValueError(
                f"route {self.alias!r} uses query_strategy 'single' but has "
                f"{len(readable)} readable targets; choose a fan_out_* strategy or "
                "demote the extras to write_only"
            )
        return self

    @property
    def selector(self) -> tuple[str, str, str, int]:
        """The 4-part selector this route answers."""
        return (self.modality, self.representation, self.granularity, self.dimension)

    @property
    def space_selector(self) -> tuple[str, str, str, int, str | None]:
        """The 5-part selector — the one at most one route may answer."""
        return (
            self.modality,
            self.representation,
            self.granularity,
            self.dimension,
            self.embedding_space,
        )

    @property
    def coarse_selector(self) -> tuple[str, str, str]:
        """The 3-part selector, for the at-most-one-default invariant."""
        return (self.modality, self.representation, self.granularity)

    @property
    def is_active(self) -> bool:
        return self.status == RouteStatus.ACTIVE.value

    @property
    def read_targets(self) -> list[RouteTarget]:
        """Targets a query should hit, in read-preference order."""
        return [t for t in self.targets if t.is_readable]

    @property
    def write_target(self) -> RouteTarget | None:
        """The single target writes go to, or ``None`` for a read-only view."""
        if self.write_index_id is None:
            return None
        return next((t for t in self.targets if t.index_id == self.write_index_id), None)


def validate_route_against_indexes(
    route: VectorRoute,
    indexes: dict[str, object],
) -> None:
    """Check a route's referential integrity against the index registry.

    Invariants 1 and 5 — the two that cannot be checked from the route alone.
    Called by the seeder and by the API before a route is written, so a typo'd
    ``index_id`` fails at declaration rather than after some vectors have already
    landed.

    Args:
        route: The route to check.
        indexes: ``{index_id: VectorIndex}`` for the tenant. Typed loosely to keep
            this module free of an import cycle with ``vector_index``.

    Raises:
        VectorRouteError: A target names an unknown index, or a ``single`` route's
            target geometry disagrees with the route's declared dimension.
    """
    for target in route.targets:
        index = indexes.get(target.index_id)
        if index is None:
            raise VectorRouteError(
                f"route {route.alias!r} targets unknown index {target.index_id!r}; a route "
                "resolving to a nonexistent index fails at the first write"
            )
        dimension = getattr(getattr(index, "geometry", None), "dimension", None)
        if dimension is not None and dimension != route.dimension:
            raise VectorRouteError(
                f"route {route.alias!r} declares dimension {route.dimension} but target "
                f"{target.index_id!r} has dimension {dimension}; one query vector cannot "
                "address both"
            )


def resolve_route(
    routes: list[VectorRoute],
    *,
    modality: str,
    representation: str | None = None,
    granularity: str | None = None,
    dimension: int | None = None,
    embedding_space: str | None = None,
) -> VectorRoute:
    """Resolve a selector to exactly one route.

    Selector components must be supplied left to right — modality, then
    representation, then granularity, then dimension. A gap (modality + dimension
    with no representation) is rejected rather than served: the composite sort key
    this mirrors cannot express it, and faking it with a filter turns a cheap
    lookup into a partition scan.

    Args:
        routes: Candidate routes, normally one tenant's.
        modality: Required.
        representation: Optional, but required if ``granularity`` is given.
        granularity: Optional, but required if ``dimension`` is given.
        dimension: Optional; when supplied, resolution is exact and needs no
            default.
        embedding_space: Optional; narrows to routes declaring this model space.
            Unlike the other four it is not a sort-key component, so it may be
            supplied at any specificity — it filters the candidates the key found.

    Returns:
        The single matching route.

    Raises:
        VectorRouteError: The selector has a gap.
        RouteNotFoundError: Nothing matched.
        RouteAmbiguousError: Several matched with no single default.
    """
    if granularity is not None and representation is None:
        raise VectorRouteError(
            "granularity was supplied without representation; selector components must be "
            "given left to right (modality, representation, granularity, dimension)"
        )
    if dimension is not None and granularity is None:
        raise VectorRouteError(
            "dimension was supplied without granularity; selector components must be "
            "given left to right (modality, representation, granularity, dimension)"
        )

    requested = {
        "modality": modality,
        "representation": representation,
        "granularity": granularity,
        "dimension": dimension,
        "embedding_space": embedding_space,
    }
    supplied = {k: v for k, v in requested.items() if v is not None}

    candidates = [
        route
        for route in routes
        if route.is_active
        and all(getattr(route, field) == value for field, value in supplied.items())
    ]

    if not candidates:
        raise RouteNotFoundError(
            f"no active vector route matches {supplied}. Nothing is substituted for a "
            "near miss: a different index would return plausible, wrong neighbours."
        )
    if len(candidates) == 1:
        return candidates[0]

    defaults = [route for route in candidates if route.is_default]
    if len(defaults) == 1:
        return defaults[0]

    detail = ", ".join(
        f"{r.alias} (dim={r.dimension}, space={r.embedding_space}, default={r.is_default})"
        for r in candidates
    )
    raise RouteAmbiguousError(
        f"selector {supplied} matches {len(candidates)} active routes with "
        f"{len(defaults)} defaults: {detail}. Supply `dimension` or `embeddingSpace` to disambiguate, or fix "
        "the registry — picking one by write order would put vectors in the wrong graph."
    )
