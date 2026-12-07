"""Parsing for a recorded evaluation run.

``evaluation.py`` scores one query at a time from live objects. This turns a
serialised run — a file of recorded queries, per-channel result sets, router answers
and judgments — into those objects, so a scored run is reproducible, reviewable in a
diff, and needs no AWS.

WHY THE PARSING IS STRICT
=========================

Every field is validated and unknown keys are refused. That is not fastidiousness:
a spec that parses *almost* correctly is the worst possible input to a ranking
evaluation. Drop a channel because its key was misspelled and the harness reports a
confident divergence figure for a fusion that never included it; misread a judgment
and it reports a quality verdict against the wrong answer key. Both look exactly like
real results. Failing loudly on the malformed spec is the only way the numbers mean
what they say.

RANK COMES FROM ORDER, AND IS NOT A FIELD
-----------------------------------------

A recorded result set is already ordered, so a ``rank`` field would be a second
source of truth for the same fact — and the two could disagree. Rank is the list
position, always. This removes an entire class of spec error (off-by-one ranks,
duplicated ranks, ranks that skip) rather than validating against it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .evaluation import FusedComparison, replay_query
from .fusion import ChannelHit
from .profile import ChannelKind, SearchChannel

__all__ = [
    "DEFAULT_K",
    "SPEC_VERSION",
    "ParsedRun",
    "RunSpecError",
    "judgment_coverage",
    "parse_run",
    "query_from_captured_plan",
    "score_run",
]

#: Bumped only for a breaking change to the layout. A spec without it is refused
#: rather than assumed current — an old file scored under new semantics would produce
#: numbers nobody could reproduce.
SPEC_VERSION = 2

DEFAULT_K = 10

_QUERY_KEYS = frozenset(
    {
        "query",
        "channels",
        "profileWeights",
        "routerModalityWeights",
        "routerReasoning",
        "judgments",
        "queryClass",
        "judgmentScope",
        # What the deployment SERVED, recorded rather than reconstructed.
        # A reconstruction is only as good as the harness's copy of the production mapping,
        # and the copy was wrong once (it dropped channel modalities); parity against the
        # recorded order is what proves a replay faithful before any variant is scored.
        "servedWeights",
        "servedKeys",
        "weightSource",
        "routingMode",
        "rrfK",
        "fusionDepth",
        "routerModelId",
        "routerPromptVersion",
        "routerModelArtifact",
        "profileRevision",
    }
)
#: How a ranked key is matched against the judgments. ``exact`` is the default and the only
#: honest choice when judgments name rows. ``asset`` folds every key to its asset id first
#: (``segment|a1|0|5000`` → ``a1``), for judgments that grade ASSETS: a transcript phrase is
#: evidence for the asset it came from, and every row of that asset is a hit for it.
JUDGMENT_SCOPES = frozenset({"exact", "asset"})
_CHANNEL_KEYS = frozenset(
    {"channelId", "kind", "projection", "representationIds", "modalities", "hits"}
)
_SPEC_KEYS = frozenset(
    {"version", "k", "depth", "notes", "profileId", "profileRevision", "queries"}
)


class RunSpecError(ValueError):
    """A run spec that cannot be trusted to score what it claims."""


@dataclass(frozen=True)
class _Query:
    query: str
    channels: tuple[tuple[str, tuple[ChannelHit, ...]], ...]
    fusing_channels: tuple[SearchChannel, ...]
    profile_weights: dict[str, float] | None
    router_modality_weights: dict[str, float] | None
    router_reasoning: str | None
    judgments: dict[object, float] | None
    #: Free-form class label (``identifier``, ``entity``, ``free-text`` …) for per-class
    #: reporting ("nDCG@10 by query class, not only aggregate").
    query_class: str | None = None
    judgment_scope: str = "exact"
    #: The weights the deployment fused with (``fusion.channelWeights``), when recorded.
    served_weights: dict[str, float] | None = None
    #: The fused order the deployment served, pre-cap (``fusedKeys``), when recorded.
    served_keys: tuple[str, ...] | None = None
    weight_source: str | None = None
    routing_mode: str | None = None
    rrf_k: int | None = None
    fusion_depth: int | None = None
    router_model_id: str | None = None
    router_prompt_version: str | None = None
    router_model_artifact: str | None = None
    profile_revision: int | None = None


@dataclass(frozen=True)
class ParsedRun:
    """A parsed run and, once scored, its comparisons."""

    k: int
    depth: int | None
    notes: str
    queries: tuple[_Query, ...] = field(default_factory=tuple)
    profile_id: str | None = None
    profile_revision: int | None = None


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RunSpecError(message)


def _reject_unknown(where: str, present: Mapping[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(set(present) - allowed)
    _require(
        not unknown,
        f"{where} has unknown key(s) {unknown}; allowed: {sorted(allowed)}. A typo'd key "
        f"would otherwise be silently ignored and score a run missing that input.",
    )


def _weights(where: str, raw: Any) -> dict[str, float] | None:
    if raw is None:
        return None
    _require(isinstance(raw, Mapping), f"{where} must be an object of name -> number")
    out: dict[str, float] = {}
    for name, value in raw.items():
        _require(
            isinstance(value, (int, float)) and not isinstance(value, bool),
            f"{where}[{name!r}] must be a number, got {value!r}",
        )
        out[str(name)] = float(value)
    return out


def _judgments(where: str, raw: Any) -> dict[object, float] | None:
    if raw is None:
        return None
    _require(isinstance(raw, Mapping), f"{where} must be an object of key -> relevance")
    out: dict[object, float] = {}
    for key, value in raw.items():
        _require(
            isinstance(value, (int, float)) and not isinstance(value, bool),
            f"{where}[{key!r}] must be a number, got {value!r}",
        )
        _require(
            float(value) >= 0,
            f"{where}[{key!r}] is negative; relevance grades are >= 0, and 0 already "
            f"means 'judged not relevant'",
        )
        out[key] = float(value)
    return out


def _channel(where: str, raw: Any) -> tuple[SearchChannel, tuple[ChannelHit, ...]]:
    _require(isinstance(raw, Mapping), f"{where} must be an object")
    _reject_unknown(where, raw, _CHANNEL_KEYS)

    channel_id = raw.get("channelId")
    _require(
        isinstance(channel_id, str) and channel_id.strip() != "",
        f"{where}.channelId must be a non-empty string",
    )
    projection = raw.get("projection")
    _require(
        isinstance(projection, str) and projection.strip() != "",
        f"{where}.projection must be a non-empty string — modality mapping derives from "
        f"it for a lexical channel, so an absent one silently makes the channel unmappable",
    )

    kind_raw = raw.get("kind", "lexical")
    try:
        kind = ChannelKind(kind_raw)
    except ValueError as exc:
        raise RunSpecError(
            f"{where}.kind must be one of {[k.value for k in ChannelKind]}, got {kind_raw!r}"
        ) from exc

    representation_ids = raw.get("representationIds") or ()
    _require(
        isinstance(representation_ids, Sequence) and not isinstance(representation_ids, str),
        f"{where}.representationIds must be a list",
    )
    for rid in representation_ids:
        _require(isinstance(rid, str), f"{where}.representationIds entries must be strings")

    modalities = raw.get("modalities") or ()
    _require(
        isinstance(modalities, Sequence) and not isinstance(modalities, str),
        f"{where}.modalities must be a list",
    )
    for modality in modalities:
        _require(isinstance(modality, str), f"{where}.modalities entries must be strings")

    hits_raw = raw.get("hits")
    _require(
        isinstance(hits_raw, Sequence) and not isinstance(hits_raw, str),
        f"{where}.hits must be a list (it may be empty — a channel that retrieved nothing "
        f"is a real recording, and dropping it would change the fusion)",
    )

    hits: list[ChannelHit] = []
    seen: set[object] = set()
    for position, hit_raw in enumerate(hits_raw, start=1):
        # Rank is the position. See the module docstring: a `rank` field would be a
        # second source of truth for the same fact.
        if isinstance(hit_raw, Mapping):
            _reject_unknown(f"{where}.hits[{position}]", hit_raw, frozenset({"key", "score"}))
            key = hit_raw.get("key")
            score = hit_raw.get("score")
            _require(
                score is None or (isinstance(score, (int, float)) and not isinstance(score, bool)),
                f"{where}.hits[{position}].score must be a number when present",
            )
        else:
            key, score = hit_raw, None
        _require(
            key is not None and key != "",
            f"{where}.hits[{position}] has no key; a hit without a document key cannot be "
            f"fused or judged",
        )
        _require(
            key not in seen,
            f"{where}.hits[{position}] repeats key {key!r}; a channel cannot rank one "
            f"document twice, and the duplicate would be counted twice in fusion",
        )
        seen.add(key)
        hits.append(
            ChannelHit(
                key=key,
                rank=position,
                score=float(score) if score is not None else None,
                channel_id=str(channel_id),
            )
        )

    return (
        SearchChannel(
            channel_id=str(channel_id),
            projection=str(projection),
            kind=kind,
            representation_ids=tuple(representation_ids),
            modalities=tuple(modalities),
        ),
        tuple(hits),
    )


def _query(where: str, raw: Any) -> _Query:
    _require(isinstance(raw, Mapping), f"{where} must be an object")
    _reject_unknown(where, raw, _QUERY_KEYS)

    text = raw.get("query")
    _require(
        isinstance(text, str) and text.strip() != "",
        f"{where}.query must be a non-empty string",
    )

    channels_raw = raw.get("channels")
    _require(
        isinstance(channels_raw, Sequence) and not isinstance(channels_raw, str) and channels_raw,
        f"{where}.channels must be a non-empty list",
    )

    parsed = [_channel(f"{where}.channels[{i}]", c) for i, c in enumerate(channels_raw)]
    ids = [channel.channel_id for channel, _ in parsed]
    duplicates = sorted({cid for cid in ids if ids.count(cid) > 1})
    _require(
        not duplicates,
        f"{where}.channels repeats channelId(s) {duplicates}; fusion order and the weight "
        f"map are both keyed by channel id, so a repeat is ambiguous",
    )

    reasoning = raw.get("routerReasoning")
    _require(
        reasoning is None or isinstance(reasoning, str),
        f"{where}.routerReasoning must be a string when present",
    )
    query_class = raw.get("queryClass")
    _require(
        query_class is None or (isinstance(query_class, str) and query_class.strip() != ""),
        f"{where}.queryClass must be a non-empty string when present",
    )
    judgment_scope = raw.get("judgmentScope", "exact")
    _require(
        judgment_scope in JUDGMENT_SCOPES,
        f"{where}.judgmentScope must be one of {sorted(JUDGMENT_SCOPES)}",
    )

    def _opt_str(key: str) -> str | None:
        value = raw.get(key)
        _require(value is None or isinstance(value, str), f"{where}.{key} must be a string")
        return value

    def _opt_pos_int(key: str) -> int | None:
        value = raw.get(key)
        _require(
            value is None or (isinstance(value, int) and not isinstance(value, bool) and value > 0),
            f"{where}.{key} must be a positive int when present",
        )
        return value

    served_keys_raw = raw.get("servedKeys")
    _require(
        served_keys_raw is None
        or (
            isinstance(served_keys_raw, Sequence)
            and not isinstance(served_keys_raw, str)
            and all(isinstance(k, str) for k in served_keys_raw)
        ),
        f"{where}.servedKeys must be a list of strings",
    )

    return _Query(
        query=text,
        # Fusion order is the spec's channel order, preserved: `rrf` documents that
        # channel order decides tie-breaks, so reordering here would change results.
        channels=tuple((channel.channel_id, hits) for channel, hits in parsed),
        fusing_channels=tuple(channel for channel, _ in parsed),
        profile_weights=_weights(f"{where}.profileWeights", raw.get("profileWeights")),
        router_modality_weights=_weights(
            f"{where}.routerModalityWeights", raw.get("routerModalityWeights")
        ),
        router_reasoning=reasoning,
        judgments=_judgments(f"{where}.judgments", raw.get("judgments")),
        query_class=query_class,
        judgment_scope=judgment_scope,
        served_weights=_weights(f"{where}.servedWeights", raw.get("servedWeights")),
        served_keys=tuple(served_keys_raw) if served_keys_raw is not None else None,
        weight_source=_opt_str("weightSource"),
        routing_mode=_opt_str("routingMode"),
        rrf_k=_opt_pos_int("rrfK"),
        fusion_depth=_opt_pos_int("fusionDepth"),
        router_model_id=_opt_str("routerModelId"),
        router_prompt_version=_opt_str("routerPromptVersion"),
        router_model_artifact=_opt_str("routerModelArtifact"),
        profile_revision=_opt_pos_int("profileRevision"),
    )


def parse_run(spec: Mapping[str, Any]) -> ParsedRun:
    """Validate and parse a run spec. Raises :class:`RunSpecError` on anything doubtful."""
    _require(isinstance(spec, Mapping), "the run spec must be an object")
    _reject_unknown("the run spec", spec, _SPEC_KEYS)

    version = spec.get("version")
    _require(
        version == SPEC_VERSION,
        f"run spec version must be {SPEC_VERSION}, got {version!r}. An unversioned or "
        f"stale spec scored under current semantics would give numbers nobody can reproduce.",
    )

    k = spec.get("k", DEFAULT_K)
    _require(
        isinstance(k, int) and not isinstance(k, bool) and k > 0,
        f"k must be a positive int, got {k!r}",
    )
    depth = spec.get("depth")
    _require(
        depth is None or (isinstance(depth, int) and not isinstance(depth, bool) and depth > 0),
        f"depth must be a positive int when present, got {depth!r}",
    )

    queries_raw = spec.get("queries")
    _require(
        isinstance(queries_raw, Sequence) and not isinstance(queries_raw, str) and queries_raw,
        "the run spec needs a non-empty `queries` list",
    )

    queries = tuple(_query(f"queries[{i}]", q) for i, q in enumerate(queries_raw))
    texts = [q.query for q in queries]
    duplicates = sorted({t for t in texts if texts.count(t) > 1})
    _require(
        not duplicates,
        f"the run repeats quer(ies) {duplicates}; a duplicate is counted twice in every "
        f"aggregate, silently weighting it double",
    )

    revision = spec.get("profileRevision")
    _require(
        revision is None
        or (isinstance(revision, int) and not isinstance(revision, bool) and revision > 0),
        "profileRevision must be a positive int when present",
    )
    # A run is ONE configuration. A query recorded under a different revision than the run
    # declares scored a different profile, and mixing them reports a comparison of nothing.
    if revision is not None:
        mixed = sorted(
            {q.profile_revision for q in queries if q.profile_revision not in (None, revision)}
        )
        _require(
            not mixed,
            f"queries were recorded under profile revision(s) {mixed}, not the run's "
            f"{revision}; re-record the run pinned to one revision",
        )
    profile_id = spec.get("profileId")
    _require(profile_id is None or isinstance(profile_id, str), "profileId must be a string")

    return ParsedRun(
        k=k,
        depth=depth,
        notes=str(spec.get("notes", "")),
        queries=queries,
        profile_id=profile_id,
        profile_revision=revision,
    )


def score_run(run: ParsedRun) -> list[FusedComparison]:
    """Score every query in a parsed run through the production fusion path."""
    return [
        replay_query(
            q.query,
            channels=q.channels,
            fusing_channels=q.fusing_channels,
            profile_weights=q.profile_weights,
            router_modality_weights=q.router_modality_weights,
            reasoning=q.router_reasoning,
            judgments=q.judgments,
            k=run.k,
            depth=run.depth,
        )
        for q in run.queries
    ]


def _captured_hits(entry: Mapping[str, Any]) -> list[Any]:
    """Zip a capture's ``rankedKeys`` with its ``rankedScores`` when both are present.

    A capture from before scores were recorded has keys only; those replay as bare keys,
    which RRF can rank and the convex combination will refuse (it needs a score), so the
    harness reports that path as not computable rather than scoring it on nothing.
    """
    keys = list(entry.get("rankedKeys") or ())
    scores = entry.get("rankedScores")
    if not isinstance(scores, Sequence) or isinstance(scores, str) or len(scores) != len(keys):
        return keys
    return [
        {"key": key, "score": score} if score is not None else key
        for key, score in zip(keys, scores, strict=True)
    ]


def query_from_captured_plan(
    query: str,
    plan: Mapping[str, Any],
    *,
    judgments: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Turn a captured search plan into a run-spec query.

    The plan's ``channelRanks`` (present only when an operator enabled capture) carries
    each fusing channel's facts and ranked keys; ``fusion.channelWeights`` carries the
    weights that ordered the page, and ``fusion.router.modalityWeights`` the router's
    answer if it was consulted. This assembles them into the shape :func:`parse_run`
    accepts, so recording a real run is a copy rather than a transcription.

    The BASELINE weights are read from ``fusion.channelWeights`` only when the page was
    NOT router-weighted. When it was, that field reports the ROUTER's weights — it is
    documented to report what was used rather than what the profile stored — so treating
    it as the profile's static tuning would compare the router against itself and report
    every query as inert.

    Args:
        judgments: Relevance grades, if any exist yet. Omitted rather than defaulted, so
            an unjudged capture stays visibly unjudged.

    Raises:
        RunSpecError: if the plan carries no ``channelRanks``, which means capture was
            off. Failing here is the point: the alternative is a spec with no channels,
            which would be rejected later with a much less useful message.
    """
    ranks = plan.get("channelRanks")
    _require(
        isinstance(ranks, Sequence) and not isinstance(ranks, str) and bool(ranks),
        "the captured plan has no `channelRanks` — capture was not enabled for this "
        f"request. Set {'SEARCH_PLAN_CHANNEL_RANKS'}=true on the search API and re-run "
        "the query.",
    )

    fusion = plan.get("fusion") or {}
    router = fusion.get("router") or {}
    modality_weights = router.get("modalityWeights") or None
    was_routed = fusion.get("weightSource") == "router"

    out: dict[str, Any] = {
        "query": query,
        "channels": [
            {
                "channelId": entry.get("channelId"),
                "kind": entry.get("kind") or "lexical",
                "projection": entry.get("projection"),
                "representationIds": list(entry.get("representationIds") or ()),
                "modalities": list(entry.get("modalities") or ()),
                "hits": _captured_hits(entry),
            }
            for entry in ranks
        ],
    }
    if not was_routed and fusion.get("channelWeights"):
        out["profileWeights"] = dict(fusion["channelWeights"])
    # The served facts, verbatim.
    if fusion.get("channelWeights"):
        out["servedWeights"] = dict(fusion["channelWeights"])
    if plan.get("fusedKeys"):
        out["servedKeys"] = list(plan["fusedKeys"])
    for spec_key, value in (
        ("weightSource", fusion.get("weightSource")),
        ("routingMode", fusion.get("routingMode")),
        ("rrfK", fusion.get("rrfK")),
        ("fusionDepth", fusion.get("depth")),
        ("routerModelId", router.get("modelId")),
        ("routerPromptVersion", router.get("promptVersion")),
        ("routerModelArtifact", router.get("modelArtifact")),
        ("profileRevision", (plan.get("profile") or {}).get("revision")),
    ):
        if value is not None:
            out[spec_key] = value
    if modality_weights:
        out["routerModalityWeights"] = dict(modality_weights)
    if router.get("reasoning"):
        out["routerReasoning"] = router["reasoning"]
    if judgments:
        out["judgments"] = dict(judgments)
    return out


def judgment_coverage(run: ParsedRun) -> dict[str, Any]:
    """How much of the run can actually be scored for quality.

    Reported before any metric, because it is the fact that determines whether the
    rest of the report is a verdict or only a description of movement.
    """
    judged = [q for q in run.queries if q.judgments and any(v > 0 for v in q.judgments.values())]
    return {
        "queries": len(run.queries),
        "judged": len(judged),
        "unjudged": len(run.queries) - len(judged),
        "judgedQueryTexts": [q.query for q in judged],
    }
