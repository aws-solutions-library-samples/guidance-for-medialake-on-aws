"""CloudFormation Custom Resource that seeds the system default Search Profile.

Without a published profile, ``POST /search`` returns ``503 PROFILE_UNAVAILABLE``
— deliberately, because with no profile there are no field bindings and guessing a
default field is the unvalidated behaviour the binding model exists to remove. So a
freshly deployed environment needs one profile to exist before search is usable at
all.

Why a dedicated Lambda rather than ``AwsCustomResource`` SDK calls: the
collection-type seeds in ``ConfigServiceStack`` are ``on_create`` ONLY, so a fix
to a seed never re-executes on an already-deployed environment, and nothing
verifies the write succeeded. ``seed_initial_user_tenant`` was moved off
``AwsCustomResource`` for exactly that reason; this follows it.

**ONE profile, ONE binding projection.** Both used to be doubled — an asset profile
over ``asset-search`` and a segment profile over ``segment-search`` — because a
profile binds logical fields to ONE projection's physical fields, and ``label``
meant a transcript line in one index and nothing at all in the other. The two
indexes are now the single ``content-search`` projection discriminated by
``document_kind``, so the two profiles collapse into one whose ``targets`` declare
both kinds. Scores are then comparable by construction rather than by fusion, which
is the whole point of the unification.

Behaviour:
- Runs on Create AND Update, so an existing environment heals on the next deploy.
- Every write is CONDITIONAL. Bindings refresh while seed-owned; the profile
  refreshes while unedited; the default pointer refreshes while it still names a
  seeded profile. The seed establishes a floor, it does not own operator edits.
- Seeds into BOTH stores: Config's authoring table (the authoritative record) and
  Search's read model (so search works immediately without waiting for the
  event round-trip on a cold environment).
- RETIRES the two legacy profiles and their two legacy binding projections, so the
  field catalog reports one projection rather than three. Also conditional: a
  legacy row an operator has edited is left in place.
- The active field set is deliberately MINIMAL — only fields verified to exist in
  the content-search projection mapping. Seeding a field the projection never
  bound would publish a profile whose facet renders against nothing, which is
  the exact failure this whole feature removes.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

dynamodb = boto3.resource("dynamodb")

#: The one seeded profile, spanning both kinds.
#:
#: A new id rather than a rename of ``system-asset-keyword``: the old id names an
#: asset-only surface, and a profile id is what a saved user preference stores
#: (``me`` search state) and what the default pointer names. Reusing it would leave
#: rows pointing at something whose meaning silently changed.
PROFILE_ID = "system-content-search"

#: The two profiles this one replaces, retired below.
LEGACY_ASSET_PROFILE_ID = "system-asset-keyword"
LEGACY_SEGMENT_PROFILE_ID = "sp-system-segment-search"

#: One projection per KIND, so one binding row per projection.
#:
#: A single unified row cannot serve the split: the query path resolves bindings for the
#: projection it is about to search, so a row named ``content-search`` is a row nothing
#: looks up — and an absent binding projection reports every field as unbound, which
#: publishes a correct profile as ``blocked`` with ``projectionBindingMissing`` per field.
#: That exact failure happened once already, when Config still named ``asset-search``
#: after the unified projection replaced it.
PROJECTIONS: tuple[str, ...] = ("asset", "segment", "entity")

#: The projection a vector hit joins back to.
#:
#: ASSET, not segment. A clip vector carries an ``asset_id`` and a time span but no
#: ``segment_id``; ``segment`` holds schema-namespace markers keyed by
#: ``segment_id``, so there is no document there for "the 0–5.8s clip of this video".
#: Verified live: an embedded video had 9 vectors and 0 segment documents.
ASSET_PROJECTION = "asset"

#: The encoder the seeded semantic channels are built against.
#:
#: Stated on the channel, not assumed by the query path. A query embedded by a
#: different model than the index produces cosine scores that are numbers without
#: being distances — it ranks confidently and wrongly with no error anywhere — so
#: the model that built the index has to travel with the channel that reads it.
#: These match the `expected_models` on vector declarations 1, 5 and 6.
_EMBEDDING_MODEL_ID = "twelvelabs.marengo-embed-3-0-v1:0"
_EMBEDDING_MODEL_VERSION = "3.0"
_EMBEDDING_DIMENSIONS = 512

#: The vector indexes the seeded semantic channels read, as
#: ``(channel_id, route_alias, modality, representation)``.
#:
#: ``modality`` and ``representation`` are the vector index registry's OWN values for these
#: routes — copied here, not invented. They are what the search path's
#: ``domain.modality_mapping.channel_modalities`` resolves a router modality from: ``modality``
#: is what the source media IS, ``representation`` is which aspect of it was embedded, and only
#: the pair identifies a vector space. ``video`` + ``text`` is a TRANSCRIPT of a video; ``text``
#: + ``text`` is a text document's own content. Same representation, different router modality.
#:
#: **They are copied because this handler cannot import the registry.** It runs as a Lambda
#: with no domain layer, and the declarations live in
#: ``backend/src/indexes/infra/vector_mappings.py`` — a different deployment unit, in a stack
#: this one must not depend on (index and search are sibling domains; a cross-domain stack
#: dependency is forbidden). The copy is therefore held honest by a test that reads BOTH
#: sources: ``infra/tests/test_seeded_vector_channel_taxonomy.py``. That is the same pattern
#: ``ROUTER_MODALITIES`` already uses across the CDK / layer / container split.
#:
#: The consequence of leaving these blank, which is what shipped before: every vector lane
#: reported ``channelModalityUnknown``, fused at the NEUTRAL weight, and the router's answer
#: ordered only the two lexical channels. Semantic search still worked and was still ranked —
#: just never by the router — so nothing looked broken anywhere.
_SEMANTIC_CHANNEL_DECLARATIONS: tuple[tuple[str, str, str, str], ...] = (
    ("video-visual", "video-visual-segment", "video", "visual"),
    ("video-audio", "video-audio-segment", "video", "audio"),
    ("video-text", "video-text-segment", "video", "text"),
    # Still images and audio-only assets. Their embedding pipelines write these two indexes
    # (``Asset-Embeddings-Image`` / ``-Audio``), but with no channel here semantic search
    # never read them, so only videos could ever be returned.
    ("image-visual", "image-visual-asset", "image", "visual"),
    ("audio-audio", "audio-segment", "audio", "audio"),
)


def _channels() -> list[dict]:
    """The seeded profile's lexical channels, one per projection.

    Derived from ``_KEYWORD_FIELDS`` by the same ``_projection_of`` routing the binding
    rows use, so a field cannot be listed in one place and bound in another. A projection
    with no seeded keyword field gets NO channel — an empty channel would declare an index
    the profile retrieves nothing from, which shows up as a queried index that can never
    contribute.
    """
    grouped: dict[str, list[dict]] = {}
    for field in _KEYWORD_FIELDS:
        grouped.setdefault(_projection_of(field["field_id"]), []).append(field)
    return [
        {
            "channel_id": projection,
            "projection": projection,
            "kind": "lexical",
            "keyword_fields": grouped[projection],
            "namespaces": [],
            "retrieve_depth": 100,
            # The entity lane's own grammar: an entity matches by NAME, and
            # the reader's words are about the media, so only some of them are a name. Under
            # the profile's implicit AND "ellery interview" matches no entity; implicit OR
            # ranks entities by how many words matched. Every other lane keeps the profile's.
            **({"syntax": _ENTITY_CHANNEL_SYNTAX} if projection == "entity" else {}),
        }
        for projection in PROJECTIONS
        if projection in grouped
    ]


def _vector_channels() -> list[dict]:
    """The seeded profile's SEMANTIC channels — one per Marengo family and source kind.

    Three channels rather than one, because a channel is per-index and Marengo
    returns three families per video into three indexes: visual clips, audio
    clips, and transcription clips. Declaring all three is what makes "semantic
    search" mean "find this moment however it was expressed" instead of silently
    searching only what was said. Two more channels read the image and audio-only
    indexes, so still images and audio files are found too, not just videos.

    **Composition lives here, not in a composite route.** The plan defers a
    ``fan_out_*`` route to a later step, and it is not needed for this: the profile
    already composes channels, and the search path merges them on MAX score. That
    merge is EXACT rather than approximate — Marengo is one joint 512-d cosine
    space, so a visual score and a transcript score are directly comparable, which
    is the same property that makes three indexes cost nothing against one. (It is
    also why reciprocal-rank fusion would be strictly worse here: it discards the
    comparable scores it exists to work around.)

    Each channel pins its **route alias**, never an index id. Minting a revision
    and repointing the route is the sanctioned way to change an index's geometry,
    and a channel holding an index id would keep querying the retired one while
    every other reader followed the cutover.

    ``model_id`` / ``model_version`` / ``dimensions`` are stated because the query
    must be embedded by the SAME model the index was built with. A query embedded
    by another encoder produces cosine scores that are numbers without being
    distances: it ranks confidently and wrongly, with no error anywhere. Recording
    the model on the channel is what lets the query path pick the right encoder
    rather than assume one.

    ``projection`` names the ASSET projection, and that is a correction worth
    recording. A clip vector looks like it should join to ``segment``, and an
    earlier version of this said so — but it does not. ``segment`` holds
    schema-namespace MARKERS (transcript segments, chapters), keyed by
    ``tenant:asset:namespace:version:segment_id``, while a Marengo clip is keyed by
    its time span (``#seg:{start_ms}-{end_ms}``) and carries no ``segment_id`` at
    all. Verified on a live deployment: the embedded video had 9 vectors and
    ``segments: 0`` in the projection, so joining clips to ``segment`` would
    have matched nothing — presenting exactly as "semantic search returns no
    results" while the vectors sat there correctly.

    So a clip's join key is its ``asset_id``, and the renderable document is the
    asset's. N matching clips of one asset therefore collapse to ONE row, scored by
    its best clip, with that clip's time span carried as the evidence for why it
    matched. Surfacing each clip as its own row needs clips projected as first-class
    documents, which is a separate indexer, not a channel change.
    """
    return [
        {
            "channel_id": channel_id,
            "projection": ASSET_PROJECTION,
            "kind": "vector",
            # A vector channel has no keyword fields by construction — its inputs
            # are a pinned index and a query embedding, not bound text.
            "keyword_fields": [],
            "namespaces": [],
            "retrieve_depth": 50,
            "route_alias": alias,
            "index_id": None,
            "embedding_set_id": None,
            "model_id": _EMBEDDING_MODEL_ID,
            "model_version": _EMBEDDING_MODEL_VERSION,
            "dimensions": _EMBEDDING_DIMENSIONS,
            # The registry's own taxonomy for the pinned index, carried onto the channel
            # so the search path can resolve a ROUTER modality from it. Previously
            # ``["video"]`` and ``[]``: the modality was the asset type rather than the
            # index's, and the representation — the field that actually distinguishes
            # these three lanes from each other — was empty, so all three were
            # indistinguishable to the weighting and none could be weighted at all.
            "modalities": [modality],
            "representation_ids": [representation],
        }
        for channel_id, alias, modality, representation in _SEMANTIC_CHANNEL_DECLARATIONS
    ]


def _bindings_sk(projection: str) -> str:
    return f"BINDINGPROJECTION#{projection}#000001"


#: The unified row this replaces, retired below so it cannot shadow the split rows.
LEGACY_BINDING_SKS = ("BINDINGPROJECTION#content-search#000001",)


def _projection_of(field_id: str) -> str:
    """Which projection a seeded binding belongs to.

    Read off the id rather than a hand-kept list: both id schemes here already encode
    their kind — the minted ``fld-system-{scope}-…`` ids and the index-native
    ``{kind}.{field}`` ids. Getting this wrong is silent, so it is derived.
    """
    if field_id.startswith(("segment.", "fld-system-segment-")):
        return "segment"
    if field_id.startswith(("entity.", "fld-system-entity-")):
        return "entity"
    return "asset"


#: Minimal, verified-present bindings.
#:
#: Field ids are the REAL minted schema ids (``fld-{schema-stem}-{name}``) from
#: the system catalog — verified against sch-system-asset-base. Earlier drafts used
#: invented dotted names like `system.title`, which are exactly what the
#: binding-validation gate rejects: a dotted id is never a minted id, and a profile
#: bound to one is disconnected from Schema even when search appears to work
#: (because the profile and its bindings agree with each other).
#:
#: The title is the asset's own name, a core field rather than schema metadata, so
#: it is the intrinsic `asset.title`. Description and tags are the asset's
#: `descriptive.base` metadata, which the asset indexer denormalizes to the top
#: level; their ids name the system base schema fields that declare them.
#:
#: `title`/`tags` are text+keyword in the projection: free text on the analyzed
#: field, facet/sort on the `.keyword` sub-field. `asset_type`/`status`/`format`
#: are BARE keywords with no sub-field, so a derived `<field>.keyword` would match
#: nothing — which is why every physical target is spelled out rather than derived.
_FLD = "fld-system-asset-base"
#: Declared by the system video/audio schemas. Hoisted above `_FACETS`, which
#: exposes the technical lane and would otherwise NameError at import.
_VID = "fld-system-asset-video"
_AUD = "fld-system-asset-audio"

# The projection's physical fields, verified against CONTENT_SEARCH_MAPPING:
#   title        text + .keyword   -> keyword search, facet, sort
#   tags         text + .keyword   -> keyword search, facet, filter, suggest
#   description  text              -> keyword search
#   asset_type   bare keyword      -> facet, filter, suggest   (NO .keyword sub-field)
#   status       bare keyword      -> facet, filter
#   format       bare keyword      -> facet, filter
#   created_at   date              -> sort, range facet
# `metadata.technical.*` USED to be absent for the same reason — the block was
# `dynamic: false` with no properties. It now carries the 28 declared leaves the
# asset indexer projects, so the technical fields below are both bound and exposed.
# Every other `metadata.*` lane stays absent: image/EXIF is representation-grain
# rather than asset-grain, and the document fields have no producer.

#: The binding projection the seeded profile validates against, written here so a
#: cold environment has a coverage baseline before Index Management emits its
#: first ProjectionRevisionActivated event.
#:
#: `logical_name` carries the human label so the UI shows "Asset Type" rather than
#: a raw id. Schema-authored fields keep their minted `fld-…` id; the intrinsic
#: asset columns are index-native rather than schema-authored, so they carry an
#: `asset.` prefix marking them as intrinsic.
_BINDINGS = [
    {
        "field_id": "asset.title",
        "mapping_type": "text",
        "sort_mapping_type": "keyword",
        "logical_name": "Title",
        "operations": {
            "keyword": "title",
            "facet": "title.keyword",
            "sort": "title.keyword",
            "filter": "title.keyword",
        },
    },
    {
        "field_id": f"{_FLD}-tags",
        "mapping_type": "text",
        "sort_mapping_type": "keyword",
        "logical_name": "Tags",
        "operations": {
            "keyword": "tags",
            "facet": "tags.keyword",
            "filter": "tags.keyword",
            "suggest": "tags.keyword",
        },
    },
    {
        "field_id": f"{_FLD}-description",
        "mapping_type": "text",
        "logical_name": "Description",
        "operations": {"keyword": "description"},
    },
    {
        "field_id": "asset.assetType",
        "mapping_type": "keyword",
        "logical_name": "Asset Type",
        # Bare keyword: the physical target is the field itself. A derived
        # `asset_type.keyword` would silently match nothing.
        "operations": {"facet": "asset_type", "filter": "asset_type", "suggest": "asset_type"},
    },
    {
        "field_id": "asset.status",
        "mapping_type": "keyword",
        "logical_name": "Status",
        "operations": {"facet": "status", "filter": "status"},
    },
    {
        # A live-source asset whose media is still being recorded carries `live`; every
        # other asset carries nothing (all assets are assumed complete), so the facet has
        # one bucket and filtering on it finds what is live.
        "field_id": "asset.live",
        "mapping_type": "keyword",
        "logical_name": "Live",
        "operations": {"facet": "live_state", "filter": "live_state"},
    },
    # The asset's source renditions: flat fields the indexer rolls up
    # from the active renditions' technical shapes, because the facet UI binds flat
    # fields. Bit rate also sorts, which gives it the range control's bounds.
    {
        "field_id": "asset.renditionFormat",
        "mapping_type": "keyword",
        "logical_name": "Rendition format",
        "operations": {"facet": "rendition_formats", "filter": "rendition_formats"},
    },
    {
        "field_id": "asset.renditionCodec",
        "mapping_type": "keyword",
        "logical_name": "Rendition codec",
        "operations": {"facet": "rendition_codecs", "filter": "rendition_codecs"},
    },
    {
        "field_id": "asset.renditionResolution",
        "mapping_type": "keyword",
        "logical_name": "Rendition resolution",
        "operations": {"facet": "rendition_resolutions", "filter": "rendition_resolutions"},
    },
    {
        "field_id": "asset.renditionFrameRate",
        "mapping_type": "keyword",
        "logical_name": "Rendition frame rate",
        "operations": {"facet": "rendition_frame_rates", "filter": "rendition_frame_rates"},
    },
    {
        "field_id": "asset.renditionChannels",
        "mapping_type": "long",
        "logical_name": "Rendition channels",
        "operations": {"facet": "rendition_channels", "filter": "rendition_channels"},
    },
    {
        "field_id": "asset.renditionBitRate",
        "mapping_type": "long",
        "logical_name": "Rendition bit rate",
        "operations": {
            "facet": "rendition_bit_rates",
            "filter": "rendition_bit_rates",
            "sort": "rendition_bit_rates",
        },
    },
    {
        # `True` on an asset with an audio channel declared as dialogue, else absent, so
        # the facet has one bucket (the Live facet's rule).
        "field_id": "asset.dialogueAudio",
        "mapping_type": "boolean",
        "logical_name": "Dialogue audio",
        "operations": {"facet": "audio_dialogue", "filter": "audio_dialogue"},
    },
    {
        "field_id": "asset.format",
        "mapping_type": "keyword",
        "logical_name": "Format",
        "operations": {"facet": "format", "filter": "format"},
    },
    {
        "field_id": "asset.createdAt",
        "mapping_type": "date",
        "logical_name": "Created",
        "operations": {"facet": "created_at", "filter": "created_at", "sort": "created_at"},
    },
    # Storage tier: online / nearline / offline, derived by the
    # asset indexer from the asset's coldest current Location. The field is in the
    # asset mapping since it was the projection's revision 6; binding it is what lets a reader
    # find "everything still online" or "what is offline" without opening each asset.
    {
        "field_id": "asset.storageTier",
        "mapping_type": "keyword",
        "logical_name": "Storage tier",
        "operations": {"facet": "storage_tier", "filter": "storage_tier"},
    },
]

# ---------------------------------------------------------------------------
# Technical bindings — the declared media fields, now that `metadata.technical.*`
# is projected and mapped.
#
# These are the fields the picker previously offered as unbindable: gate 3 of
# `validate_binding` requires the physical target to exist in the mapping, and
# `metadata` was an empty block, so there was nothing to point at.
#
# Every physical path is spelled out from the PRODUCER
# (`extensions/nodes/video-media-info`) and the live payload, never derived. The
# names differ from the schema's on purpose — the schema declares `duration` while
# MediaInfo emits `duration_seconds`, and `codec` is MediaInfo's `format` — which is
# exactly why F.0 stores the physical field verbatim instead of deriving it.
#
# Track lists flatten, so `metadata.technical.video.width` is multi-valued over the
# tracks. Correct for filter and facet: an asset with two video tracks has two widths.
#
# DELIBERATELY NOT BOUND, because nothing writes them:
#   image  width/height/colorSpace/orientation/dpi/cameraMake/cameraModel — these
#          come from EXIF, which is a `grain=representation` embedded schema stored
#          on the asset's `EMB` partition (`{rep}#{n}#EXIF` rows): a different plane with its own
#          projection, not the asset `metadata` block.
#   document pageCount/author/wordCount/documentType — no producer exists at all.
#   base   externalId/language/contentDate — declared, but nothing writes them.
# Binding any of them would recreate the empty promise this catalog exists to
# remove: a control that renders against nothing.
# ---------------------------------------------------------------------------

_TECH_GENERAL = "metadata.technical.general"
_TECH_VIDEO = "metadata.technical.video"
_TECH_AUDIO = "metadata.technical.audio"

_TECHNICAL_BINDINGS = [
    # -- video -------------------------------------------------------------
    {
        "field_id": f"{_VID}-duration",
        "mapping_type": "float",
        # Qualified: the audio binding also exposes a duration facet, and two
        # groups both headed "Duration" are indistinguishable in the panel and
        # in the active-filter chips.
        "logical_name": "Video Duration",
        "operations": {
            "filter": f"{_TECH_VIDEO}.duration_seconds",
            "sort": f"{_TECH_VIDEO}.duration_seconds",
            "facet": f"{_TECH_VIDEO}.duration_seconds",
        },
    },
    {
        "field_id": f"{_VID}-codec",
        "mapping_type": "keyword",
        "logical_name": "Video Codec",
        # MediaInfo calls it `format`; the schema calls it `codec`.
        "operations": {"facet": f"{_TECH_VIDEO}.format", "filter": f"{_TECH_VIDEO}.format"},
    },
    {
        "field_id": f"{_VID}-frameRate",
        "mapping_type": "float",
        "logical_name": "Frame Rate",
        "operations": {"facet": f"{_TECH_VIDEO}.frame_rate", "filter": f"{_TECH_VIDEO}.frame_rate"},
    },
    {
        "field_id": f"{_VID}-width",
        "mapping_type": "long",
        "logical_name": "Width",
        "operations": {"facet": f"{_TECH_VIDEO}.width", "filter": f"{_TECH_VIDEO}.width"},
    },
    {
        "field_id": f"{_VID}-height",
        "mapping_type": "long",
        "logical_name": "Height",
        "operations": {"facet": f"{_TECH_VIDEO}.height", "filter": f"{_TECH_VIDEO}.height"},
    },
    {
        "field_id": f"{_VID}-aspectRatio",
        "mapping_type": "keyword",
        "logical_name": "Aspect Ratio",
        "operations": {
            "facet": f"{_TECH_VIDEO}.display_aspect_ratio",
            "filter": f"{_TECH_VIDEO}.display_aspect_ratio",
        },
    },
    {
        "field_id": f"{_VID}-bitrate",
        "mapping_type": "long",
        "logical_name": "Video Bitrate",
        "operations": {
            "sort": f"{_TECH_VIDEO}.bit_rate",
            "filter": f"{_TECH_VIDEO}.bit_rate",
            # `bit_rate` is a `long`, so the range control's `stats` agg is
            # valid. Without a FACET target the field is unreachable: the
            # builder's filterable set IS the profile's facet list.
            "facet": f"{_TECH_VIDEO}.bit_rate",
        },
    },
    {
        "field_id": f"{_VID}-scanType",
        "mapping_type": "keyword",
        "logical_name": "Scan Type",
        "operations": {"facet": f"{_TECH_VIDEO}.scan_type", "filter": f"{_TECH_VIDEO}.scan_type"},
    },
    {
        "field_id": f"{_VID}-hdrFormat",
        "mapping_type": "keyword",
        "logical_name": "HDR Format",
        "operations": {"facet": f"{_TECH_VIDEO}.hdr_format", "filter": f"{_TECH_VIDEO}.hdr_format"},
    },
    # -- audio -------------------------------------------------------------
    {
        "field_id": f"{_AUD}-duration",
        "mapping_type": "float",
        # Qualified to disambiguate from the video duration facet — see above.
        "logical_name": "Audio Duration",
        # An audio-only asset has no video track, so its duration comes from
        # `general` — which is also where a container-level duration lives.
        "operations": {
            "filter": f"{_TECH_GENERAL}.duration_seconds",
            "sort": f"{_TECH_GENERAL}.duration_seconds",
            "facet": f"{_TECH_GENERAL}.duration_seconds",
        },
    },
    {
        "field_id": f"{_AUD}-codec",
        "mapping_type": "keyword",
        "logical_name": "Audio Codec",
        "operations": {"facet": f"{_TECH_AUDIO}.format", "filter": f"{_TECH_AUDIO}.format"},
    },
    {
        "field_id": f"{_AUD}-sampleRate",
        "mapping_type": "long",
        "logical_name": "Sample Rate",
        "operations": {
            "facet": f"{_TECH_AUDIO}.sampling_rate",
            "filter": f"{_TECH_AUDIO}.sampling_rate",
        },
    },
    {
        "field_id": f"{_AUD}-channels",
        "mapping_type": "long",
        "logical_name": "Channels",
        "operations": {"facet": f"{_TECH_AUDIO}.channels", "filter": f"{_TECH_AUDIO}.channels"},
    },
    {
        "field_id": f"{_AUD}-bitrate",
        "mapping_type": "long",
        "logical_name": "Audio Bitrate",
        "operations": {
            "sort": f"{_TECH_AUDIO}.bit_rate",
            "filter": f"{_TECH_AUDIO}.bit_rate",
            # `bit_rate` is a `long`, so the range control's `stats` agg is
            # valid. Without a FACET target the field is unreachable: the
            # builder's filterable set IS the profile's facet list.
            "facet": f"{_TECH_AUDIO}.bit_rate",
        },
    },
]

# ---------------------------------------------------------------------------
# Segment bindings — the timeline half of the SAME projection.
#
# These used to belong to a separate `segment-search` binding set with its own
# profile. They are now bindings of `content-search` alongside the asset fields:
# one projection, one binding set, so `_merge_bindings` below can union them and a
# single profile can facet on an asset field and a segment field in one request.
#
# The four display columns (label, notes, confidence, speaker) sit at the top level of
# every segment document; every other lane field lives at its block-bound path
# `metadata.{namespace}.{field}`, mapped at runtime by `apply_block_mapping` from the
# published block — which is why `language` and `sentiment` are bound
# there and not to a hand-written column.
#
# Physical targets verified against the unified mapping, and the traps in it:
#   label   text + .keyword -> keyword search on `label`, facet/sort on `label.keyword`
#   notes   text ONLY       -> keyword search only; a `notes.keyword` facet would
#                              match nothing, so it is deliberately NOT bound
#   speaker BARE keyword    -> facet/filter only. Schema marks it searchable, but it
#                              carries a provider label (`speaker_0`); free text over
#                              a bare keyword is near-useless, and a profile may
#                              narrow a declared ceiling even though it can never
#                              exceed it.
#   status  BARE keyword    -> the OWNING asset's lifecycle state, under the same name
#                              the asset plane uses. It was `asset_status` while the
#                              planes were separate indexes; unifying them made that
#                              actively dangerous, because the mandatory lifecycle
#                              exclusion is a `must_not` on `status` and under
#                              `dynamic: false` a `must_not` on an absent field
#                              excludes NOTHING. Every moment of a trashed asset would
#                              have stayed searchable. Now both kinds carry `status`,
#                              which is also what lets the two `asset.status` bindings
#                              merge instead of colliding.
# ---------------------------------------------------------------------------

_SEG_TRANSCRIPT = "fld-system-segment-transcript"
_SEG_TURN = "fld-system-segment-speaker-turn"

_SEGMENT_BINDINGS = [
    {
        "field_id": f"{_SEG_TRANSCRIPT}-label",
        "mapping_type": "text",
        "sort_mapping_type": "keyword",
        "logical_name": "Transcript",
        "operations": {
            "keyword": "label",
            "facet": "label.keyword",
            "sort": "label.keyword",
        },
    },
    {
        "field_id": f"{_SEG_TRANSCRIPT}-notes",
        "mapping_type": "text",
        "logical_name": "Notes",
        # `notes` has no `.keyword` sub-field — keyword search only.
        "operations": {"keyword": "notes"},
    },
    {
        "field_id": f"{_SEG_TRANSCRIPT}-speaker",
        "mapping_type": "keyword",
        "logical_name": "Speaker",
        "operations": {"facet": "speaker", "filter": "speaker"},
    },
    {
        "field_id": f"{_SEG_TRANSCRIPT}-language",
        "mapping_type": "keyword",
        "logical_name": "Language",
        # A lane field, not a display column: it lives where the indexer writes the lane
        # payload and the block mapping maps it.
        "operations": {
            "facet": "metadata.audio.transcript.language",
            "filter": "metadata.audio.transcript.language",
        },
    },
    {
        "field_id": f"{_SEG_TRANSCRIPT}-confidence",
        "mapping_type": "float",
        "logical_name": "Confidence",
        # A FACET target as well as filter/sort: `build_aggregations` resolves a
        # range control through Operation.FACET, so a filter-only binding makes the
        # exposed range control degrade on every query.
        "operations": {"filter": "confidence", "sort": "confidence", "facet": "confidence"},
    },
    {
        "field_id": f"{_SEG_TURN}-sentiment",
        "mapping_type": "keyword",
        "logical_name": "Sentiment",
        # A lane field at its block-bound path.
        "operations": {
            "facet": "metadata.audio.speaker-turns.sentiment",
            "filter": "metadata.audio.speaker-turns.sentiment",
        },
    },
    # Platform-owned columns with no Schema entry, named like the asset plane's
    # `asset.assetType`: the binding is the authority for them.
    {
        "field_id": "content.documentKind",
        "mapping_type": "keyword",
        "logical_name": "Result Type",
        # `content.` rather than `segment.`, because this field discriminates EVERY
        # kind in the projection — `asset` as much as `observation`/`chunk`, and
        # `entity` when entities join. A `segment.` prefix would have to be renamed
        # then, and a renamed field id orphans every profile that referenced it.
        "operations": {"facet": "document_kind", "filter": "document_kind"},
    },
    {
        "field_id": "segment.namespace",
        "mapping_type": "keyword",
        "logical_name": "Lane",
        "operations": {"facet": "namespace", "filter": "namespace"},
    },
    {
        "field_id": "segment.startMs",
        "mapping_type": "long",
        "logical_name": "Start",
        # Time ordering is what makes a result set a timeline rather than a list.
        "operations": {"filter": "start_ms", "sort": "start_ms"},
    },
    {
        "field_id": "segment.assetTitle",
        "mapping_type": "text",
        "sort_mapping_type": "keyword",
        "logical_name": "Asset Title",
        # The owning asset's title, denormalised onto every moment. Bound for keyword
        # search so a moment can be found by its asset's name — which is what keeps a
        # blended query from ranking an asset above its own matching moments purely
        # because the asset carries the words and the moment does not.
        "operations": {
            "keyword": "asset_title",
            "facet": "asset_title.keyword",
            "sort": "asset_title.keyword",
        },
    },
    {
        "field_id": "asset.assetType",
        "mapping_type": "keyword",
        "logical_name": "Asset Type",
        "operations": {"facet": "asset_type", "filter": "asset_type"},
    },
    {
        "field_id": "asset.status",
        "mapping_type": "keyword",
        "logical_name": "Status",
        "operations": {"facet": "status", "filter": "status"},
    },
]

#: The scoring spine, bindable in its own right.
#:
#: `search_text` is the `copy_to` target of every searchable text field, so it is the
#: ONE field with one set of collection statistics — which is what makes a phrase
#: query comparable across kinds, since `combined_fields` has no phrase support at all.
#:
#: Bound as a first-class field so a profile MAY use it for terms too: BM25F over
#: weighted fields and a match over the spine are the weighted and unweighted forms of
#: one model, not rivals. It is deliberately NOT in the seeded profile's
#: `keyword_fields`, because listing it beside `title` in one `combined_fields` clause
#: would count every title term twice — once through `title^3` and once through the
#: copy inside the spine.
#:
#: No facet/sort/filter targets, and no `.keyword` sub-field exists to give it: an
#: exact term over a concatenation of a filename and a transcript is meaningless.
_SPINE_BINDINGS = [
    {
        "field_id": "content.collectionId",
        "mapping_type": "keyword",
        "logical_name": "Collection",
        # Every kind carries `collection_ids` (the owning domain's local copy of the
        # Collections item events). Filter only: it backs the `collectionId` request
        # filter, not a facet, a sort or a keyword field.
        "operations": {"filter": "collection_ids"},
    },
    {
        "field_id": "content.searchText",
        "mapping_type": "text",
        "logical_name": "All Text",
        "operations": {"keyword": "search_text"},
    },
]


def _merge_bindings(*groups: list[dict]) -> list[dict]:
    """Union binding groups by ``field_id``, refusing any real disagreement.

    Two groups legitimately describe the same logical field: ``asset.assetType`` is
    faceted on both planes and additionally feeds suggestions on the asset plane, so
    the merged binding needs the UNION of the operations rather than whichever group
    happened to come last. Concatenating the lists instead would emit two bindings
    with one id, and ``BindingProjection`` resolves by id — so which one won would
    depend on iteration order, silently dropping the `suggest` target.

    A genuine conflict — the same operation pointing at two different physical fields
    — RAISES, which fails the deploy. That is the point: it is exactly what
    ``asset.status`` was before the planes agreed on the field name (``status`` vs
    ``asset_status``), and a silent winner there would have meant the lifecycle facet
    filtering one kind and not the other.
    """
    merged: dict[str, dict] = {}
    order: list[str] = []
    for group in groups:
        for binding in group:
            field_id = binding["field_id"]
            existing = merged.get(field_id)
            if existing is None:
                merged[field_id] = {**binding, "operations": dict(binding["operations"])}
                order.append(field_id)
                continue
            for operation, physical in binding["operations"].items():
                previous = existing["operations"].get(operation)
                if previous is not None and previous != physical:
                    raise ValueError(
                        f"binding {field_id!r} maps {operation!r} to both {previous!r} "
                        f"and {physical!r}; one projection cannot mean both"
                    )
                existing["operations"][operation] = physical
            for key in ("mapping_type", "sort_mapping_type", "logical_name"):
                if key not in binding:
                    continue
                if key not in existing:
                    existing[key] = binding[key]
                elif existing[key] != binding[key]:
                    raise ValueError(
                        f"binding {field_id!r} declares {key} as {existing[key]!r} "
                        f"and {binding[key]!r}"
                    )
    return [merged[field_id] for field_id in order]


#: The one binding set for the one projection.
#: Entity lens (plan E.1/E.2). Two groups on two planes.
#:
#: `entity.*` routes to `entity` (see `_projection_of`) and is what the ENTITY rail
#: searches, facets and filters on. `asset.entities*` / `asset.entityTypes*` are bound on
#: EVERY media projection (see `_MEDIA_WIDE_FIELDS`) over the denormalised `entity_*`
#: fields — which is what lets an entity filter narrow assets AND moments on every lane.
_ENTITY_BINDINGS = [
    {
        "field_id": "entity.name",
        "mapping_type": "text",
        "logical_name": "Entity Name",
        "operations": {"keyword": "name", "suggest": "name.keyword"},
    },
    {
        "field_id": "entity.aliases",
        "mapping_type": "text",
        "logical_name": "Aliases",
        "operations": {"keyword": "aliases"},
    },
    {
        "field_id": "entity.type",
        "mapping_type": "keyword",
        "logical_name": "Entity Type",
        "operations": {
            "facet": "entity_type_id",
            "filter": "entity_type_id",
            "suggest": "entity_type_id",
        },
    },
    {
        # A named `#` token SELECTS an entity on its own rail rather than name-matching it,
        # so `#person:e-1` shows e-1 even when the free text would not have ranked it.
        "field_id": "entity.id",
        "mapping_type": "keyword",
        "logical_name": "Entity",
        "operations": {"filter": "entity_id", "facet": "entity_id"},
    },
    {
        "field_id": "entity.status",
        "mapping_type": "keyword",
        "logical_name": "Entity Status",
        "operations": {"facet": "status", "filter": "status"},
    },
    {
        # Live or final, for an interview analysed from a live source.
        # Absent on every other entity, so the facet's buckets are only the
        # interviews that carry it, and a reader's positive selection leaves entities
        # without the field out only when the reader picks a value.
        "field_id": "entity.analysisStatus",
        "mapping_type": "keyword",
        "logical_name": "Analysis Status",
        "operations": {"facet": "analysis_status", "filter": "analysis_status"},
    },
    # The asset's entity links, on EVERY media projection: both the
    # asset and the segment indexer write the same four fields from one resolver, so an
    # entity filter narrows moments as it narrows assets. Two depths, chosen by the
    # profile's `entities.linkDepth`: `related` (direct plus one outgoing hop over any
    # relationship type — what makes a topic hung off an interview findable on media) and
    # `direct` (the asset's own links only).
    {
        "field_id": "asset.entities",
        "mapping_type": "keyword",
        "logical_name": "Entities",
        "operations": {"facet": "entity_ids", "filter": "entity_ids", "suggest": "entity_ids"},
    },
    {
        "field_id": "asset.entityTypes",
        "mapping_type": "keyword",
        "logical_name": "Entity Types",
        "operations": {"facet": "entity_types", "filter": "entity_types"},
    },
    {
        "field_id": "asset.entitiesDirect",
        "mapping_type": "keyword",
        "logical_name": "Entities (direct)",
        "operations": {"filter": "entity_ids_direct", "facet": "entity_ids_direct"},
    },
    {
        "field_id": "asset.entityTypesDirect",
        "mapping_type": "keyword",
        "logical_name": "Entity Types (direct)",
        "operations": {"filter": "entity_types_direct", "facet": "entity_types_direct"},
    },
    # The linked entities' NAMES and aliases, so a plain query for
    # a person's name finds the media linked to them — including when the transcript never
    # spells it that way. One field id per projection (`asset.*` on the asset channel,
    # `segment.*` on the segment channel) because a keyword field belongs to one channel. The
    # `related` pair is the one-hop set, weighted lower in the profile.
    {
        "field_id": "asset.entityNames",
        "mapping_type": "text",
        "logical_name": "Entity Names",
        "operations": {"keyword": "entity_names"},
    },
    {
        "field_id": "asset.entityNamesRelated",
        "mapping_type": "text",
        "logical_name": "Related Entity Names",
        "operations": {"keyword": "entity_names_related"},
    },
    {
        "field_id": "segment.entityNames",
        "mapping_type": "text",
        "logical_name": "Entity Names",
        "operations": {"keyword": "entity_names"},
    },
    {
        "field_id": "segment.entityNamesRelated",
        "mapping_type": "text",
        "logical_name": "Related Entity Names",
        "operations": {"keyword": "entity_names_related"},
    },
]

#: How an asset was made — facets OF its original representation's provenance stamp
#: (``provenance.*`` on the asset document, filled by ``index_assets`` from the stamp;
#: a projection, never a second record). Lets "assets fal made", "assets FLUX made" or
#: "generated media" be an ordinary facet filter on every lane.
_PROVENANCE_BINDINGS = [
    {
        "field_id": "asset.generatedByModel",
        "mapping_type": "keyword",
        "logical_name": "Generated by model",
        # The name as it was when the asset was saved; a rename never rewrites it.
        "operations": {"facet": "provenance.model_names", "filter": "provenance.model_names"},
    },
    {
        "field_id": "asset.generatedByProvider",
        "mapping_type": "keyword",
        "logical_name": "Generated by provider",
        "operations": {"facet": "provenance.provider_ids", "filter": "provenance.provider_ids"},
    },
    {
        "field_id": "asset.origin",
        "mapping_type": "keyword",
        "logical_name": "Origin",
        # model = saved from a generation; connector = ingested; pipeline/agent/user.
        "operations": {"facet": "provenance.origin", "filter": "provenance.origin"},
    },
]

_CONTENT_BINDINGS = _merge_bindings(
    _BINDINGS,
    _TECHNICAL_BINDINGS,
    _SEGMENT_BINDINGS,
    _SPINE_BINDINGS,
    _ENTITY_BINDINGS,
    _PROVENANCE_BINDINGS,
)

# ---------------------------------------------------------------------------
# The profile's exposed surface
# ---------------------------------------------------------------------------

#: The weighted term fields, compiled into ONE ``combined_fields`` clause.
#:
#: Every weight is ≥ 1.0 and every field is analyzed ``text`` — both are hard
#: requirements of ``combined_fields``, verified against the live cluster rather than
#: taken from the docs (a weight below 1.0 answers ``400 weight must be greater or
#: equal to 1``, a keyword field answers ``400 … does not support [combined_fields]``).
#: A publish gate blocks the first; the second is Epic E2.
#:
#: The list spans BOTH kinds on purpose: one clause over one index with one IDF is
#: what makes an asset's score and a moment's score comparable, so a per-kind field
#: split here would reintroduce the incomparability the projection merge removed.
_KEYWORD_FIELDS = [
    {"field_id": "asset.title", "boost": "3.0", "highlight": False, "required": True},
    {"field_id": f"{_FLD}-tags", "boost": "2.0", "highlight": False, "required": False},
    {"field_id": f"{_FLD}-description", "boost": "1.0", "highlight": False, "required": False},
    # The transcript line is what a moment IS, so it carries asset-title-like weight.
    {"field_id": f"{_SEG_TRANSCRIPT}-label", "boost": "2.0", "highlight": True, "required": False},
    {"field_id": f"{_SEG_TRANSCRIPT}-notes", "boost": "1.0", "highlight": True, "required": False},
    {"field_id": "segment.assetTitle", "boost": "1.0", "highlight": False, "required": False},
    # A person's name finds the media linked to them. Direct links
    # weigh like tags on assets; the one-hop related set is lower precision, so it takes the
    # floor (`combined_fields` rejects a weight below 1.0). On moments the name describes the
    # whole asset, not the moment, so both weigh like the asset title.
    {"field_id": "asset.entityNames", "boost": "2.0", "highlight": False, "required": False},
    {"field_id": "asset.entityNamesRelated", "boost": "1.0", "highlight": False, "required": False},
    {"field_id": "segment.entityNames", "boost": "1.0", "highlight": False, "required": False},
    {
        "field_id": "segment.entityNamesRelated",
        "boost": "1.0",
        "highlight": False,
        "required": False,
    },
    # Entity rail (plan E.2): `_projection_of` routes these to `entity`, which is
    # what makes the entity channel exist at all.
    {"field_id": "entity.name", "boost": "3.0", "highlight": True, "required": False},
    {"field_id": "entity.aliases", "boost": "2.0", "highlight": False, "required": False},
]

_FACETS = [
    # Result type first: in a blended list it is the control a user reaches for most,
    # and its terms agg is also where the per-kind counts come from.
    {"field_id": "content.documentKind", "control": "multiselect", "required": False},
    {"field_id": f"{_FLD}-tags", "control": "multiselect", "required": False},
    {"field_id": "asset.assetType", "control": "multiselect", "required": False},
    # Entity lens: "who is in these results" on the asset rail, and type on the entity rail.
    {"field_id": "asset.entities", "control": "multiselect", "required": False},
    # Declared as a facet so a `#type` token can FILTER the asset rail: filters may only
    # name fields the profile exposes, and this is the field `#person` compiles to there.
    {"field_id": "asset.entityTypes", "control": "multiselect", "required": False},
    {"field_id": "entity.type", "control": "multiselect", "required": False},
    # Declared so a named `#type:id` token can SELECT on the entity rail: filters may only
    # name fields the profile exposes as facets, and this is the field the selection uses.
    {"field_id": "entity.id", "control": "multiselect", "required": False},
    # Live or final interviews on the entity rail. Exposed as a facet because the query
    # builder only applies selections on fields the profile exposes.
    {"field_id": "entity.analysisStatus", "control": "multiselect", "required": False},
    {"field_id": "asset.status", "control": "multiselect", "required": False},
    {"field_id": "asset.live", "control": "multiselect", "required": False},
    {"field_id": "asset.renditionFormat", "control": "multiselect", "required": False},
    {"field_id": "asset.renditionCodec", "control": "multiselect", "required": False},
    {"field_id": "asset.renditionResolution", "control": "multiselect", "required": False},
    {"field_id": "asset.renditionFrameRate", "control": "multiselect", "required": False},
    {"field_id": "asset.renditionChannels", "control": "range", "required": False},
    {"field_id": "asset.renditionBitRate", "control": "range", "required": False},
    {"field_id": "asset.dialogueAudio", "control": "multiselect", "required": False},
    {"field_id": "asset.format", "control": "multiselect", "required": False},
    {"field_id": "asset.storageTier", "control": "multiselect", "required": False},
    # How an asset was made (generated media: provider and model).
    {"field_id": "asset.generatedByProvider", "control": "multiselect", "required": False},
    {"field_id": "asset.generatedByModel", "control": "multiselect", "required": False},
    {"field_id": "asset.origin", "control": "multiselect", "required": False},
    # The timeline lane.
    {"field_id": "segment.namespace", "control": "multiselect", "required": False},
    {"field_id": f"{_SEG_TRANSCRIPT}-speaker", "control": "multiselect", "required": False},
    {"field_id": f"{_SEG_TRANSCRIPT}-language", "control": "multiselect", "required": False},
    {"field_id": f"{_SEG_TRANSCRIPT}-confidence", "control": "range", "required": False},
    {"field_id": f"{_SEG_TURN}-sentiment", "control": "multiselect", "required": False},
    # The technical lane. Binding a field is NOT enough to make it usable: the
    # query builder's filterable set is exactly this list, so a bound-but-unexposed
    # field silently answered every query with the unfiltered result set. Seeding
    # the bindings without seeding these entries left all 14 media fields
    # unreachable through the search route.
    #
    # `control` follows the mapping type, not preference: `keyword` leaves take
    # `multiselect` (a terms agg), numerics take `range` (a `stats` agg). A
    # multiselect over a `float` duration would bucket raw values and be useless.
    *(
        {"field_id": field_id, "control": control, "required": False}
        for field_id, control in (
            (f"{_VID}-duration", "range"),
            (f"{_VID}-codec", "multiselect"),
            (f"{_VID}-frameRate", "range"),
            (f"{_VID}-width", "range"),
            (f"{_VID}-height", "range"),
            (f"{_VID}-aspectRatio", "multiselect"),
            (f"{_VID}-bitrate", "range"),
            (f"{_VID}-scanType", "multiselect"),
            (f"{_VID}-hdrFormat", "multiselect"),
            (f"{_AUD}-duration", "range"),
            (f"{_AUD}-codec", "multiselect"),
            (f"{_AUD}-sampleRate", "range"),
            (f"{_AUD}-channels", "range"),
            (f"{_AUD}-bitrate", "range"),
        )
    ),
]

_SORTS = [
    {"field_id": "asset.title", "default_order": "asc", "required": False},
    {"field_id": "asset.createdAt", "default_order": "desc", "required": False},
    # Timeline order, which is what makes a set of moments readable as a sequence.
    {"field_id": "segment.startMs", "default_order": "asc", "required": False},
    {"field_id": f"{_SEG_TRANSCRIPT}-confidence", "default_order": "desc", "required": False},
    # Only the fields whose binding carries a SORT target — a sort without one
    # resolves to nothing and the option would be advertised then ignored.
    *(
        {"field_id": field_id, "default_order": "desc", "required": False}
        for field_id in (
            f"{_VID}-duration",
            f"{_VID}-bitrate",
            f"{_AUD}-duration",
            f"{_AUD}-bitrate",
        )
    ),
]

_SUGGEST_FIELD_IDS = [f"{_FLD}-tags", "asset.assetType"]

#: Generic inline commands, proving the slash-menu surface is wired end-to-end.
#: Nothing here is domain-specific: it is field ids plus presentation, and the
#: editor is chosen from each field's schema TYPE.
_INLINE_COMMANDS = [
    {
        "commandId": "result-type",
        "kind": "searchFilter",
        "label": "Result type",
        "description": "Show only assets, or only moments",
        "aliases": ["kind", "type", "grain"],
        "icon": "layers",
        "priority": 5,
        "fieldIds": ["content.documentKind"],
    },
    {
        "commandId": "asset-type",
        "kind": "searchFilter",
        "label": "Asset type",
        "description": "Filter by media type",
        "aliases": ["media"],
        "icon": "film",
        "priority": 10,
        "fieldIds": ["asset.assetType"],
    },
    {
        "commandId": "tags",
        "kind": "searchFilter",
        "label": "Tags",
        "description": "Filter by tag",
        "aliases": ["tag", "label"],
        "icon": "tag",
        "priority": 20,
        "fieldIds": [f"{_FLD}-tags"],
    },
]

#: The moment-merge span, restated because this Lambda has no access to the domain layer.
#:
#: It MUST equal ``DEFAULT_MAX_MOMENT_SPAN_SECONDS`` in ``search/domain/profile.py``, and
#: ``test_seeded_content_bindings`` asserts that against the real module — a copy that
#: drifted would seed a span the publish gate accepts and the operator never chose.
_MAX_MOMENT_SPAN_SECONDS = 30.0

#: Adjacency merging, restated for the same reason and pinned by the same test.
#:
#: These are what make a per-segment semantic result usable. A clip encoder emits
#: fixed-width windows, so consecutive clips of one continuous relevant passage ABUT —
#: and plain overlap merging refuses to join abutting intervals, because for transcript
#: segments that chains through a whole programme. The epsilon is the gate that makes it
#: safe: abutting clips join only while they agree on relevance.
_MOMENT_ADJACENCY_SCORE_EPSILON = 0.05
_MOMENT_ADJACENCY_GAP_SECONDS = 0.25

#: One row per matching MOMENT, not per asset.
#:
#: Seeded explicitly rather than left to the reader default, for the reason the block
#: below gives about every merge setting: an omitted value re-tunes every seeded tenant
#: the day the default changes. It is also the setting most likely to be reconsidered, so
#: it should be visible in the GET representation rather than implied.
_SEMANTIC_GRANULARITY = "segment"

#: Clips one asset may contribute per channel, bounded BEFORE fusion.
#:
#: Not the same knob as the diversity cap: that one limits the rows a user SEES and runs
#: after fusion, this one limits what fusion is asked to consider, so a heavily-clipped
#: video cannot spend the whole fusion budget and starve the lexical lanes.
_MAX_CLIPS_PER_ASSET = 15

#: Fusion defaults, restated for the same reason and under the same obligation.
#:
#: These MUST equal ``DEFAULT_RRF_K`` and ``DEFAULT_FUSION_DEPTH`` in
#: ``search/domain/profile.py``; ``test_seeded_content_bindings`` asserts it against the
#: real module. A drifted copy is worse here than in most places: it seeds a value the
#: publish gate happily accepts, so the profile looks tuned and nothing reports that the
#: number came from a stale duplicate rather than from an operator.
_RRF_K = 60
_FUSION_DEPTH = 300
_MAX_ROWS_PER_ASSET = 3

#: Rerank defaults, restated under the same obligation and asserted by the same test.
#:
#: The seed ships rerank OFF, which is the whole point of putting the setting on the profile:
#: turning it on is an edit an operator makes and can undo, not a deploy. Seeding it ON would
#: put a per-query model call — with its latency and its bill — on every tenant that has never
#: asked for one, and the fused order is already a good answer.
_RERANK_DEPTH = 100
_RERANK_TIMEOUT_MS = 2000

_SYNTAX = {
    "implicitOperator": "and",
    "commaOperator": "or",
    "allowQuotedPhrases": True,
    "allowExplicitOperators": True,
    "allowedExplicitOperators": ["and", "or"],
    "allowNegation": False,
    "allowParentheses": False,
    "minimumShouldMatch": None,
    "maxTerms": 20,
    "maxOrGroups": 8,
    "prefixLastTerm": False,
}

#: The entity channel's override: the profile's grammar with implicit OR, and the last word
#: matched as a prefix too, so a name is found while it is being typed. See `_channels`.
_ENTITY_CHANNEL_SYNTAX = {**_SYNTAX, "implicitOperator": "or", "prefixLastTerm": True}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _profile_item(tenant_id: str) -> dict:
    return {
        "PK": f"TENANT#{tenant_id}",
        "SK": f"SEARCHPROFILE#{PROFILE_ID}",
        "GSI1PK": f"TENANT#{tenant_id}#SEARCHPROFILE",
        "GSI1SK": f"STATUS#published#{PROFILE_ID}",
        "entity_type": "SEARCH_PROFILE",
        "tenant_id": tenant_id,
        "profile_id": PROFILE_ID,
        "revision": 1,
        "status": "published",
        "name": "Search",
        "description": "Keyword search across your assets and the moments inside them",
        "icon": "search",
        # Both selectable AND the tenant fallback: a tenant with no
        # admin-authored profile gets a working, explicitly-named surface rather
        # than an invisible implicit one.
        "allow_user_selection": True,
        "selection_permission": None,
        "allow_user_default": True,
        # BOTH kinds. This is the profile's declared universe, compiled into a
        # `document_kind` terms filter — which is how "the profile governs it" and
        # "the query decides what surfaces" coexist: the profile sets the universe,
        # relevance orders it.
        "targets": ["assets", "segments", "entities"],
        # Entity lens (plan E.2): on, inferring the lens from the query, every tenant type
        # offered as a `#` scope. The channel that serves it is derived from
        # `_KEYWORD_FIELDS` above, so this block cannot claim a rail the profile lacks.
        # Stored in the SAME shape `EntitySettings.as_dict()` writes (camelCase inside the
        # block), because both repositories read it back through one reader.
        # Entity FILTER behaviour. Scope is its own block below, and
        # entity availability is derived from the entity channel, so there is no flag.
        # Entity FILTERING on media, enforced by the server: a selected
        # entity narrows every media lane (`and`), through the asset's direct links plus one
        # hop over any relationship type (`related`) — the depth that makes a topic hung off
        # an interview findable on media.
        "entities": {
            "scopeTypes": [],
            "assetCombination": "and",
            "linkDepth": "related",
        },
        # `all`: a plain query searches assets AND entities (a person's name finds the
        # person and their media). `#` opens Entities, `@` (an asset filter) opens Assets,
        # and the reader may change it from the scope pill.
        "scope": {
            "defaultScope": "all",
            "userSelectable": True,
        },
        # Stated rather than left to the readers' defaults. Both repositories default a
        # missing attribute to merging-on at 30 s, so omitting these would behave
        # identically today — and would silently re-tune every seeded tenant the day the
        # default changes. It also makes the policy visible in the GET representation, so
        # an operator can see what to turn off.
        "merge_moments": True,
        # A string, because DynamoDB rejects Python floats; both readers cast it back.
        "max_moment_span_seconds": str(_MAX_MOMENT_SPAN_SECONDS),
        "moment_adjacency_score_epsilon": str(_MOMENT_ADJACENCY_SCORE_EPSILON),
        "moment_adjacency_gap_seconds": str(_MOMENT_ADJACENCY_GAP_SECONDS),
        "semantic_granularity": _SEMANTIC_GRANULARITY,
        # A number, not a string: DynamoDB takes ints natively.
        "max_clips_per_asset": _MAX_CLIPS_PER_ASSET,
        # No `search_mode`: it is DERIVED from the channels. The seed now
        # declares lexical AND vector channels, so it derives to `hybrid` — and the
        # Semantic toggle is offered, because there is a vector read path for it to
        # switch on.
        "show_semantic_toggle": True,
        "syntax": _SYNTAX,
        # One lexical channel per projection, with each keyword field routed to the
        # channel whose index actually holds it. A single flat list could not say which
        # index a field belonged to, and a clause compiled against the wrong one either
        # matches nothing or fails the request outright.
        #
        # Plus one VECTOR channel per Marengo family (visual / audio / transcript),
        # each pinning its route alias. Together these are what make the profile's
        # mode `hybrid`; withhold them and it derives back to `keyword` with the
        # toggle hidden, which is the correct behaviour for a deployment that has
        # not embedded anything.
        "channels": _channels() + _vector_channels(),
        "scope_filters": [],
        # Stated rather than left to the readers' defaults, for the same reason the merge
        # policy is: both repositories default a missing block to RRF at k=60 and depth
        # 300, so omitting it behaves identically today and would silently re-tune every
        # seeded tenant the day a default changes. Writing it also makes fusion visible in
        # the GET representation, so an operator can see what there is to tune.
        #
        # No `channel_weights`: absence means every channel weighs 1.0, and seeding an
        # explicit 1.0 per channel would present untuned values as deliberate ones.
        "fusion": {
            "strategy": "rrf",
            "rrf_k": _RRF_K,
            "normalization": "theoretical_min_max",
            "combination": "arithmetic",
            "channel_weights": {},
            "depth": _FUSION_DEPTH,
        },
        # DISABLED, with its parameters stated. Written rather than omitted so an operator
        # opening the profile sees the stage exists and what it would run at — an absent
        # block reads as a feature the build does not have.
        #
        # No `model_ref`: there is no model the platform can assume a tenant has entitled,
        # and seeding a guess would either fail the publish gate on every deploy or point at
        # something nobody chose. Setting it is the operator's edit, in the same Save that
        # flips `enabled`.
        "rerank": {
            "enabled": False,
            "model_ref": None,
            "depth": _RERANK_DEPTH,
            "timeout_ms": _RERANK_TIMEOUT_MS,
        },
        # Same reasoning as the merge policy and fusion: stated so it is visible in the GET
        # representation and cannot shift under the seeded tenant the day a default changes.
        "max_rows_per_asset": _MAX_ROWS_PER_ASSET,
        "facets": _FACETS,
        "sorts": _SORTS,
        "inline_commands": _INLINE_COMMANDS,
        "ranking_rules": [],
        "suggest_field_ids": _SUGGEST_FIELD_IDS,
        "degradations": [],
        "is_tenant_default": True,
        "updated_at": _now(),
    }


#: Logical fields bound on EVERY media projection, not just the one their id prefix names.
#: The entity-link fields are written identically onto asset and segment documents by one
#: resolver; binding them on one projection only would leave the other
#: lane compiling `match_none` for every entity filter.
_MEDIA_PROJECTIONS = frozenset({"asset", "segment"})
_MEDIA_WIDE_FIELDS = frozenset(
    {
        "asset.entities",
        "asset.entityTypes",
        "asset.entitiesDirect",
        "asset.entityTypesDirect",
        # Asset facts every segment document also carries (`asset_type`, `status` and the
        # version's `provenance.*` projection). `_SEGMENT_BINDINGS` declared the first two,
        # but `_projection_of` routes every `asset.*` id to the asset channel, so the segment row
        # never received them — and an Asset Type filter dropped every moment from a blended
        # search ("selection cannot be evaluated here, so this lane contributes nothing").
        "asset.assetType",
        "asset.status",
        "asset.origin",
        "asset.generatedByProvider",
        "asset.generatedByModel",
    }
)


def _bindings_item(tenant_id: str, projection: str) -> dict:
    """One projection's binding row.

    Media-wide fields (``_MEDIA_WIDE_FIELDS``) go to both media projections.

    ``content.*`` bindings (the discriminator and the scoring spine) go to EVERY
    projection, because every projection maps them — they are what makes a fused row
    self-describing and a phrase query possible, so a projection missing them is not
    searchable in the way the profile claims.
    """
    bindings = [
        binding
        for binding in _CONTENT_BINDINGS
        if _projection_of(binding["field_id"]) == projection
        or binding["field_id"].startswith("content.")
        or (binding["field_id"] in _MEDIA_WIDE_FIELDS and projection in _MEDIA_PROJECTIONS)
    ]
    return {
        "PK": f"TENANT#{tenant_id}",
        "SK": _bindings_sk(projection),
        "entity_type": "BINDING_PROJECTION",
        "tenant_id": tenant_id,
        "projection": projection,
        "revision": 1,
        "manifest_hash": f"seed:{projection}-000001",
        "bindings": bindings,
        "updated_at": _now(),
    }


def _default_pointer_item(tenant_id: str) -> dict:
    return {
        "PK": f"TENANT#{tenant_id}",
        "SK": "SEARCHPROFILE#DEFAULT",
        "entity_type": "SEARCH_PROFILE_DEFAULT",
        "tenant_id": tenant_id,
        "profile_id": PROFILE_ID,
        "updated_at": _now(),
    }


def _put_if_seed_owned(table, item: dict) -> str:
    """Write a PLATFORM-DERIVED row, refreshing the seed's own copy.

    Binding projections are derived from the projection MAPPING, not authored by an
    operator, so a stale seeded copy is not a preference to preserve — it is the
    thing that blocks binding. `_put_if_absent` made a re-run a no-op on an existing
    row, which is why bumping SeedRevision left the asset projection with its
    original 6 bindings and every declared media field still unbindable.

    Still conditional, though: the row is refreshed ONLY while it is the seed's own,
    identified by the ``seed:`` manifest-hash prefix. A revision written by a real
    ProjectionRevisionActivated run carries a content hash instead and is never
    touched — refreshing platform data must not clobber an activation.
    """
    from botocore.exceptions import ClientError

    try:
        table.put_item(
            Item=item,
            ConditionExpression=(
                "attribute_not_exists(SK) OR begins_with(manifest_hash, :seed_prefix)"
            ),
            ExpressionAttributeValues={":seed_prefix": "seed:"},
        )
        return "seeded"
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            # An activation owns this revision. Leave it alone.
            return "operator_owned"
        raise


#: Physical document fields the seed once bound and no indexer writes any more. A carried
#: binding still pointing at one is retargeted to the seed's current binding for that field
#: id (see `_carry_seed_bindings_forward`).
_RETIRED_PHYSICAL_FIELDS = frozenset({"linked_entity_ids", "linked_entity_types"})


def _carry_seed_bindings_forward(table, tenant_id: str, projection: str) -> str:
    """Append a revision that adds system bindings the latest ACTIVATED revision lacks.

    The read path serves the HIGHEST revision (``latest_binding_projection``), and every
    block publish appends one built from the revision before it. So once a projection
    has activations, refreshing the seed's own revision 1 changes nothing that is read:
    a system binding added to the seed after the first activation was never searchable
    (found on a test deployment — the provenance facets were seeded and the filter was still
    dropped as ``fieldNotExposedByProfile``).

    Additive and append-only: the new revision is the latest one plus the missing seed
    bindings; an activated binding with the same field id always wins; no revision is
    ever rewritten (the put is conditional on the new SK not existing, so a concurrent
    activation that took the number makes this a no-op that the next deploy retries).
    """
    from botocore.exceptions import ClientError

    resp = table.query(
        KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
        ExpressionAttributeValues={
            ":pk": f"TENANT#{tenant_id}",
            ":sk": f"BINDINGPROJECTION#{projection}#",
        },
        ScanIndexForward=False,
        Limit=1,
    )
    items = resp.get("Items") or []
    if not items:
        return "no_revision"
    latest = items[0]
    if str(latest.get("manifest_hash") or "").startswith("seed:"):
        return "seed_is_latest"
    existing = list(latest.get("bindings") or [])
    seeded = {b["field_id"]: b for b in _bindings_item(tenant_id, projection)["bindings"]}
    present = {b.get("field_id") for b in existing if isinstance(b, dict)}
    missing = [b for fid, b in seeded.items() if fid not in present]
    # A seeded binding whose PHYSICAL target was RETIRED is as unsearchable as a missing one:
    # it still resolves, to a field nothing writes any more. The entity-link fields moved from
    # `linked_entity_*` to `entity_*`, and an environment carrying the old
    # target answered every entity filter with nothing. Replaced in place, by field id, ONLY
    # when the binding points at a field the seed itself retired — an activation that rebinds
    # a system field somewhere else on purpose is not the seed's to overrule.
    retargeted = 0
    carried: list[dict] = []
    for b in existing:
        fid = b.get("field_id") if isinstance(b, dict) else None
        fresh = seeded.get(fid)
        targets = set((b.get("operations") or {}).values()) if isinstance(b, dict) else set()
        if fresh is not None and targets & _RETIRED_PHYSICAL_FIELDS:
            carried.append(fresh)
            retargeted += 1
        else:
            carried.append(b)
    if not missing and not retargeted:
        return "current"
    existing = carried
    revision = int(latest["revision"]) + 1
    try:
        table.put_item(
            Item={
                "PK": f"TENANT#{tenant_id}",
                "SK": f"BINDINGPROJECTION#{projection}#{revision:06d}",
                "entity_type": "BINDING_PROJECTION",
                "tenant_id": tenant_id,
                "projection": projection,
                "revision": revision,
                # Not ``seed:``: this revision is not the seed's to refresh or retire.
                "manifest_hash": f"seed-carry:{projection}-{revision:06d}",
                "bindings": existing + missing,
                "updated_at": _now(),
            },
            ConditionExpression="attribute_not_exists(SK)",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return "raced"
        raise
    return f"carried_{len(missing)}_retargeted_{retargeted}"


def _put_if_unedited(table, item: dict) -> str:
    """Write a SEEDED PROFILE, refreshing it only while no operator has edited it.

    Profiles are author-owned, so the blanket rule is put-if-absent. But the seeded
    profile starts out platform-authored, and seeding a binding is only half the
    job: the query builder's filterable set IS the profile's facet list, so 14
    bound-but-unexposed media fields answered every filtered query with the
    unfiltered result set. The profile has to carry the new facets too.

    ``revision`` is the ownership marker. Every edit writes
    ``revision=existing.revision + 1`` (config `update_search_profile`), so
    ``revision == 1`` means untouched-since-seed. Once an administrator edits the
    profile the condition fails and the seed stops writing — their curated facet
    list is never reverted by a redeploy.
    """
    from botocore.exceptions import ClientError

    try:
        table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(SK) OR revision = :seed_revision",
            ExpressionAttributeValues={":seed_revision": 1},
        )
        return "seeded"
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return "operator_edited"
        raise


def _put_pointer_if_seed_owned(table, item: dict) -> str:
    """Repoint ``SEARCHPROFILE#DEFAULT`` while it still names a SEEDED profile.

    Put-if-absent is wrong here, and it is wrong in a way that would have been
    invisible: every already-deployed environment has a pointer row naming
    ``system-asset-keyword``, so the unified profile would be published and correct
    while every search kept resolving the retired asset-only one — and then, once the
    retirement below removed it, resolving nothing at all.

    The condition is ownership, not blind overwrite: the pointer is refreshed only
    while it names one of the ids the platform itself seeded. The moment an
    administrator points it at their own profile, the seed stops touching it.
    """
    from botocore.exceptions import ClientError

    try:
        table.put_item(
            Item=item,
            ConditionExpression=(
                "attribute_not_exists(SK) OR "
                "profile_id IN (:legacy_asset, :legacy_segment, :unified)"
            ),
            ExpressionAttributeValues={
                ":legacy_asset": LEGACY_ASSET_PROFILE_ID,
                ":legacy_segment": LEGACY_SEGMENT_PROFILE_ID,
                ":unified": PROFILE_ID,
            },
        )
        return "seeded"
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return "operator_owned"
        raise


def _delete_if_unedited(table, tenant_id: str, sort_key: str) -> str:
    """Retire a seeded PROFILE that has not been edited.

    Retirement is part of the acceptance criterion, not tidying: while the two legacy
    profiles exist, the field catalog reports three projections and the profile picker
    offers two surfaces that read indexes nothing writes any more. Both would look
    like working choices and return nothing.

    Conditional on ``revision = 1`` for the same reason the write is: an administrator
    who edited the old profile expressed an intent, and deleting their work to
    complete a migration is not the platform's call. A non-existent row also fails
    this condition, which is the desired no-op.
    """
    from botocore.exceptions import ClientError

    try:
        table.delete_item(
            Key={"PK": f"TENANT#{tenant_id}", "SK": sort_key},
            ConditionExpression="revision = :seed_revision",
            ExpressionAttributeValues={":seed_revision": 1},
        )
        return "retired"
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return "absent_or_edited"
        raise


def _delete_if_seed_owned(table, tenant_id: str, sort_key: str) -> str:
    """Retire a seeded BINDING PROJECTION, mirroring :func:`_put_if_seed_owned`.

    A revision written by a real ProjectionRevisionActivated run carries a content
    hash rather than the ``seed:`` prefix, and deleting one would destroy Index
    Management's own record of what is queryable.
    """
    from botocore.exceptions import ClientError

    try:
        table.delete_item(
            Key={"PK": f"TENANT#{tenant_id}", "SK": sort_key},
            ConditionExpression="begins_with(manifest_hash, :seed_prefix)",
            ExpressionAttributeValues={":seed_prefix": "seed:"},
        )
        return "retired"
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return "absent_or_activated"
        raise


def _seed_store(table, tenant_id: str, prefix: str) -> dict[str, str]:
    """Seed one store: bindings, profile, pointer, then retire the legacy rows.

    Order matters. Bindings first, because a profile published before its bindings
    exist validates as blocked and stays unusable until the next publish. The pointer
    after the profile, so it never names a row that does not exist yet. Retirement
    LAST, so a failure part-way through leaves the old surface working rather than an
    environment with nothing to resolve.
    """
    results: dict[str, str] = {}
    for projection in PROJECTIONS:
        results[f"{prefix}bindings_{projection}"] = _put_if_seed_owned(
            table, _bindings_item(tenant_id, projection)
        )
        results[f"{prefix}carry_{projection}"] = _carry_seed_bindings_forward(
            table, tenant_id, projection
        )
    results[f"{prefix}profile"] = _put_if_unedited(table, _profile_item(tenant_id))
    results[f"{prefix}default"] = _put_pointer_if_seed_owned(
        table, _default_pointer_item(tenant_id)
    )
    results[f"{prefix}retire_asset_profile"] = _delete_if_unedited(
        table, tenant_id, f"SEARCHPROFILE#{LEGACY_ASSET_PROFILE_ID}"
    )
    results[f"{prefix}retire_segment_profile"] = _delete_if_unedited(
        table, tenant_id, f"SEARCHPROFILE#{LEGACY_SEGMENT_PROFILE_ID}"
    )
    for sort_key in LEGACY_BINDING_SKS:
        projection = sort_key.split("#")[1]
        results[f"{prefix}retire_{projection}"] = _delete_if_seed_owned(table, tenant_id, sort_key)
    return results


def seed(tenant_id: str) -> dict[str, str]:
    """Seed the default profile into both stores. Idempotent."""
    results: dict[str, str] = {}

    search_table_name = os.environ.get("SEARCH_CONFIG_TABLE_NAME", "")
    config_table_name = os.environ.get("CONFIG_TABLE_NAME", "")

    if search_table_name:
        results.update(_seed_store(dynamodb.Table(search_table_name), tenant_id, "search_"))

    if config_table_name:
        # Bindings go into the config table too: Config runs the publish gate,
        # which validates a profile's fields against the activated bindings, and a
        # cross-domain read of Search's table is forbidden. Without this row the
        # coverage report shows "revision 0 — N unbound" and every publish
        # degrades, even though the bindings exist on the Search side.
        results.update(_seed_store(dynamodb.Table(config_table_name), tenant_id, "config_"))

    if not results:
        # Neither env var was set (or both were misspelled), so `seed()` wrote nothing,
        # returned `{}`, and the handler reported SUCCESS. The deploy then looked
        # complete while `POST /search` answered 503 PROFILE_UNAVAILABLE — the exact
        # outcome this custom resource exists to prevent, arriving as a silent no-op.
        # Fail loudly instead: a red resource names the missing variable, while a green
        # one that seeded nothing sends whoever debugs it into the search service.
        raise RuntimeError(
            "No seed target configured: set SEARCH_CONFIG_TABLE_NAME and/or "
            "CONFIG_TABLE_NAME. Seeding nothing would leave POST /search at "
            "503 PROFILE_UNAVAILABLE while the deploy reported success."
        )

    return results


def handler(event, context):  # noqa: ARG001 — CFN contract
    """Custom Resource entry point (Create/Update seed, Delete no-op)."""
    import json
    import urllib.request

    request_type = event.get("RequestType", "Create")
    props = event.get("ResourceProperties", {}) or {}
    tenant_id = props.get("TenantId", "default")
    status = "SUCCESS"
    data: dict[str, str] = {}
    reason = ""

    try:
        if request_type in ("Create", "Update"):
            data = seed(tenant_id)
            logger.info("Seeded default search profile: %s", data)
        else:
            # Delete is a no-op: the profile is tenant data, not stack-owned
            # infrastructure. Removing it on a stack delete would destroy an
            # operator's configuration.
            logger.info("Delete — leaving seeded profile in place")
    except Exception as exc:  # noqa: BLE001 — must always answer CloudFormation
        status = "FAILED"
        reason = str(exc)[:1000]
        logger.exception("Failed to seed default search profile")

    response_url = event.get("ResponseURL")
    if not response_url:
        # Invoked by the CDK Provider framework (CustomResourceProvider), which strips
        # ResponseURL and answers CloudFormation itself — SUCCESS for any normal
        # return. Returning {"Status": "FAILED"} was therefore reported as success:
        # on a dev environment the seed failed (config table not there yet), the stack went
        # CREATE_COMPLETE, and the environment came up with no default profile in
        # Config. A failure has to be an exception on this path.
        if status == "FAILED":
            raise RuntimeError(f"Search profile seed failed: {reason}")
        return {"Status": status, "Data": data}

    body = json.dumps(
        {
            "Status": status,
            "Reason": reason or "See CloudWatch logs",
            "PhysicalResourceId": f"search-profile-seed-{tenant_id}",
            "StackId": event.get("StackId"),
            "RequestId": event.get("RequestId"),
            "LogicalResourceId": event.get("LogicalResourceId"),
            "NoEcho": False,
            "Data": data,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        response_url,
        data=body,
        method="PUT",
        headers={"content-type": "", "content-length": str(len(body))},
    )
    # A stalled PUT would otherwise hold the invocation until the Lambda's own timeout,
    # which CloudFormation sees as an unresponsive custom resource and waits out for an
    # hour before failing the stack.
    urllib.request.urlopen(request, timeout=30)  # noqa: S310 — CFN-provided presigned S3 URL
    return {"Status": status, "Data": data}


def tenant_created_handler(event, context):  # noqa: ARG001 — EventBridge contract
    """EventBridge entry point: seed the default Search Profile for a NEW tenant.

    The deploy-time custom resource seeds only the default tenant, so a tenant created
    at runtime came up with no profile at all and every search answered
    ``503 PROFILE_UNAVAILABLE`` until an administrator authored and published one from
    scratch. This runs the same idempotent ``seed`` on ``TenantCreated``: the writes are
    conditional, so a replayed event never overwrites a profile the tenant has edited.

    Raises on failure so EventBridge retries rather than leaving the tenant unsearchable.
    """
    detail = (event or {}).get("detail") or {}
    tenant_id = str(detail.get("tenant_id") or detail.get("tenantId") or "").strip()
    if not tenant_id:
        logger.warning("TenantCreated without a tenant id — nothing to seed")
        return {"seeded": False}
    if tenant_id == "default":
        # Owned by the deploy-time custom resource.
        logger.info("TenantCreated for the default tenant — deploy seed owns it")
        return {"seeded": False}
    data = seed(tenant_id)
    logger.info("Seeded default search profile for new tenant %s: %s", tenant_id, data)
    return {"seeded": True, "tenantId": tenant_id}
