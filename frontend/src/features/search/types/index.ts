/**
 * Search Feature - Type Definitions
 *
 * Mirrors the ``POST /search`` contract — ONE blended resource over assets and
 * timeline moments, served from the unified ``content-search`` projection. There is
 * no separate moments endpoint and no legacy ``GET /search``: both are gone rather
 * than deprecated, because the two-index paths returned BM25 scores that could not be
 * compared with the ones this route returns.
 *
 * Two consequences shape everything below.
 *
 * **A page is heterogeneous.** Every item carries a ``documentKind`` discriminator
 * (``asset`` | ``observation`` | ``chunk``), and the two kinds do not share a field
 * set: an asset has a title and a thumbnail, a moment has a time interval and the text
 * that matched. :type:`ContentSearchItem` is therefore a discriminated union, not one
 * optional-everything interface — a renderer that reads ``startMs`` off an asset row
 * should not typecheck.
 *
 * **There is no total.** Counts are per kind: "47 results" over a mix of
 * assets and moments answers neither "how many videos" nor "how many places to look".
 * :type:`SearchCounts` replaces ``pagination.total``, which the route deliberately
 * does not send.
 *
 * The facet set is still not a fixed list — the backend projects it from the resolved
 * profile's bindings and returns a map keyed by logical ``fieldId``.
 */

/** The ``document_kind`` discriminator, as the projection writes it. */
export type DocumentKind = 'asset' | 'segment' | 'entity';

/**
 * Kinds that carry a time interval, i.e. that render as a moment.
 *
 * Enumerated rather than derived as "not an asset": ``entity`` is not an asset and is
 * not a moment either, so a complement would render it with a timecode it does not
 * have. One value today, kept as a list because the predicate every caller means is
 * "does this row have an interval".
 */
export const MOMENT_KINDS: readonly DocumentKind[] = ['segment'];

/**
 * A vector lane's evidence: WHICH moment matched, and how well.
 *
 * Rides on an ``asset`` hit rather than on a ``segment`` one, and that is not an
 * oversight in the wire shape — it is the only honest place for it. A clip vector has no
 * document of its own; the renderable document is the ASSET's. The
 * server cannot label the row ``segment`` because it re-fetches every row by
 * ``documentKind``, and a clip has no document in the segment projection at all.
 *
 * So an asset hit carrying this IS a moment, and :func:`hasSemanticMoment` is what says
 * so. Reading ``documentKind`` alone would classify it as a whole-asset match, which is
 * exactly what threw the interval away before it reached the player.
 */
export interface SemanticMoment {
  /** The matching clip's own similarity score. */
  score?: number;
  /**
   * Where to OPEN the asset, in seconds — the start of the best-scoring clip.
   *
   * Distinct from the row's ``startMs``/``endMs`` when several abutting clips merged
   * into one moment: those two are the whole highlighted span, this is the instant
   * inside it that scored highest. Seeking to the span's start would drop the user
   * before the part that actually matched.
   */
  startSeconds?: number | null;
  endSeconds?: number | null;
  /** Which aspect was embedded — ``visual``, ``audio``, ``text``. */
  representation?: string;
  /** The vector route that produced it, for explainability. */
  routeAlias?: string;
  /**
   * How many clips of this asset matched in total.
   *
   * Context, not provenance: "this programme matched at 12 moments, here are the ones
   * you can see". It is the asset's total, so it is NOT the number of clips behind this
   * particular row.
   */
  clipCount?: number;
}

/** Fields every hit carries, whatever its kind. */
interface ContentSearchItemBase {
  documentKind: DocumentKind;
  /** The owning asset. NOT unique in this projection — a moment shares it. */
  assetId: string; /**
   * The document's own globally unique identity, and the pagination tiebreak.
   *
   * Not the asset id: an asset and its forty segments share that one, so a cursor
   * built on it would repeat or skip rows between pages.
   */
  docId?: string;
  /** This hit's own BM25 score, comparable across kinds by construction. */
  score?: number | null;
  /**
   * Matched fragments, keyed by physical field.
   *
   * Typed because the gateway passes it through, but deliberately NOT rendered: the
   * query builder emits no ``highlight`` block today, and a fragment carries ``<em>``
   * markup that would either need injecting as HTML or would show as literal text.
   */
  highlight?: Record<string, string[]>;
}

/** An asset hit (``documentKind: 'asset'``). */
/** One video track's technical leaves, as projected into the asset search document. */
export interface AssetSearchVideoTrack {
  width?: number;
  height?: number;
  durationSeconds?: number;
}

/** One representation on an asset search hit — only the fields the card reads. */
export interface AssetSearchRepresentation {
  purposes?: string[];
  sizeBytes?: number | null;
  technical?: {
    durationSeconds?: number;
    fileSizeBytes?: number;
    width?: number;
    height?: number;
    resolution?: { width?: number; height?: number };
  } | null;
}

export interface AssetSearchItem extends ContentSearchItemBase {
  documentKind: 'asset';
  title?: string;
  /** Media type — the closed axis (video/audio/image/…). */
  assetType?: string;
  /** Sub-type — the open format axis (mp4/jpg/dpx/…). */
  format?: string;
  status?: string;
  /** The asset's storage rollup; ``receiving`` while its upload is still in progress. */
  effectiveStorageStatus?: string;
  /** Live processing progress 0..100 (patched in by WS status frames). */
  progress?: number;
  tags?: string[];
  collections?: string[];
  projects?: string[];
  /** Representation purposes available on the asset. */
  purposes?: string[];
  /** Unsigned ``/media/thumb/{key}`` path (served via the media CloudFront plane). */
  thumbnailPath?: string;
  /** Unsigned ``/media/proxy/{key}`` path — the managed viewing proxy for playback. */
  proxyPath?: string;
  createdAt?: string;
  updatedAt?: string;
  createdBy?: string;
  /**
   * A live-source asset's media timeline, returned with every hit that has one whatever
   * `fields` asked for. `liveness` is `live` while the source is open and `complete` once
   * it ended — never `stalled`, which only the asset read can tell. Only `liveness` is
   * read (the card's Live badge); absent for every other asset.
   */
  mediaTimeline?: { liveness?: string | null } | null;
  /**
   * Projected namespace metadata. Only `technical` is read client-side today, and only
   * when the request asked for it via `fields` (the assets page does, for the size,
   * dimensions and duration card fields). Track lists flatten in the index, so a track
   * block may arrive as one object or as a list of them.
   */
  metadata?: {
    technical?: {
      general?: { durationSeconds?: number; fileSizeBytes?: number };
      video?: AssetSearchVideoTrack | AssetSearchVideoTrack[];
    };
  };
  /**
   * The asset's representations as the index carries them. Read for card facts when the
   * namespace metadata above is absent: every registered representation records its own size
   * and technical facts, while `metadata.technical` exists only after the media-info node ran.
   */
  representations?: AssetSearchRepresentation[];
  /**
   * Set when a VECTOR lane matched a clip of this asset — see {@link SemanticMoment}.
   *
   * Its presence makes the row a moment, so it travels with the two interval fields
   * below. They are the MERGED span (several abutting clips of one continuous passage
   * become one row), which is what gets highlighted; `semanticMoment.startSeconds` is
   * where to seek inside it.
   */
  semanticMoment?: SemanticMoment;
  /** The highlighted span's in point, in ms. Present only alongside `semanticMoment`. */
  startMs?: number;
  /** The highlighted span's out point, in ms. Present only alongside `semanticMoment`. */
  endMs?: number;
  /** True when several abutting clips of one passage were merged into this one row. */
  merged?: boolean;
  /**
   * The clips merged into this row, one per clip. Its length is how many segments THIS
   * moment stands for; `semanticMoment.clipCount` is the asset's total and is not.
   */
  contributors?: MomentContributor[];
}

/** One segment that contributed to a merged moment. */
export interface MomentContributor {
  segmentId?: string;
  namespace?: string;
  documentKind?: DocumentKind;
  startMs?: number;
  endMs?: number;
  label?: string;
  speaker?: string;
  confidence?: number;
  score?: number | null;
}

/**
 * A moment hit — an asset plus a time interval (``observation`` or ``chunk``).
 *
 * A merged row keeps the HIGHEST-SCORING contributor's own kind rather than being
 * rewritten to a synthetic ``moment``, so ``documentKind`` still means what the
 * per-kind counts and the ``content.documentKind`` facet mean.
 */
export interface MomentSearchItem extends ContentSearchItemBase {
  documentKind: 'segment';
  segmentId?: string;
  /**
   * The owning asset's card facts (dates, tags, size, picture, length), attached by the search
   * route so a moment card can show the fields the reader selected. Absent when the asset could
   * not be read; the card then shows only what the segment itself carries.
   */
  owningAsset?: Omit<AssetSearchItem, 'documentKind' | 'docId'>;
  /** The governed lane that produced it, e.g. ``audio.transcript``. */
  namespace?: string;
  /** The lane version the row belongs to (the document's identity block). */
  namespaceVersion?: number;
  startMs?: number;
  endMs?: number;
  /** The segment's text — a transcript line, a turn summary. */
  label?: string;
  notes?: string;
  /** A provider-scoped speaker label (``speaker_0``), never an entity reference. */
  speaker?: string;
  confidence?: number;
  /**
   * The lane's whole validated payload, keyed by namespace — ``metadata['audio.transcript']
   * .language``, ``metadata['video.shots'].shotType``. The four display columns above are
   * mirrored from it for lane-agnostic rendering; every other field lives only here, at the
   * path its block mapping was generated for.
   */
  metadata?: Record<string, Record<string, unknown>>;
  /** Denormalised so a moment row can name its asset without a join. */
  assetTitle?: string;
  assetType?: string;
  status?: string;
  /** A chunk's constituent observations — the route back to exact in/out points. */
  sourceSegmentIds?: string[];
  /** True when several overlapping segments were merged into this one row. */
  merged?: boolean;
  contributors?: MomentContributor[];
  /** Which lanes agreed something happened here — "why is this moment in my results". */
  contributingNamespaces?: string[];
}

/** One hit from ``POST /search``, discriminated on ``documentKind``. */
export type ContentSearchItem = AssetSearchItem | MomentSearchItem;

/** Narrow a hit to a moment. The kind check is the only safe discriminator. */
export function isMomentItem(item: ContentSearchItem): item is MomentSearchItem {
  // `=== 'segment'`, not `!== 'asset'`: a kind this union does not name (an entity document
  // reaching the asset rail) is not a moment, and treating it as one fetched assets/undefined.
  return item.documentKind === 'segment';
}

/**
 * Whether an asset hit came back because a CLIP matched, rather than its metadata.
 *
 * Needed because ``documentKind`` cannot say so. A vector lane joins its clips to the
 * asset document — there is no segment document to point at — so a semantic moment
 * arrives labelled ``asset`` and is invisible to {@link isMomentItem}.
 *
 * Requires the interval as well as the evidence: a row that says which clip matched but
 * not when cannot be seeked to or highlighted, and treating it as a moment would produce
 * a card with an empty timecode and a link back to 0:00.
 */
export function hasSemanticMoment(
  item: ContentSearchItem
): item is AssetSearchItem & { startMs: number; endMs: number; semanticMoment: SemanticMoment } {
  if (item.documentKind !== 'asset') return false;
  const asset = item as AssetSearchItem;
  return (
    asset.semanticMoment !== undefined &&
    typeof asset.startMs === 'number' &&
    Number.isFinite(asset.startMs) &&
    typeof asset.endMs === 'number' &&
    Number.isFinite(asset.endMs)
  );
}

/** A hit that presents as a moment: a segment document, or an asset matched by a clip. */
export type MomentLikeItem =
  | MomentSearchItem
  | (AssetSearchItem & { startMs: number; endMs: number; semanticMoment: SemanticMoment });

/**
 * Whether a hit should RENDER as a moment card rather than an asset card.
 *
 * The union of the two ways a moment can arrive, and the reason it exists as one
 * predicate: {@link isMomentItem} reads ``documentKind``, which a semantic moment cannot
 * satisfy — a vector lane joins its clips to the asset document, so the row is labelled
 * ``asset`` however specific its interval is. Every UI decision that means "this row is a
 * moment" must ask THIS, or semantic moments take the asset path: an asset card showing a
 * generic thumbnail, no poster prefetch, and their row ids left in the asset selection.
 */
export function rendersAsMoment(item: ContentSearchItem): item is MomentLikeItem {
  return isMomentItem(item) || hasSemanticMoment(item);
}

/**
 * Where to open a hit, in seconds, or ``undefined`` for a whole-asset match.
 *
 * One place for the rule, because two callers need it and they must not disagree: the
 * navigation target and the row key. A row that keyed on a moment the target ignored
 * would collapse several moments into one card that opened at the wrong instant.
 *
 * For a semantic moment this is the BEST CLIP's start, not the merged span's — see
 * {@link SemanticMoment.startSeconds}.
 */
export function hitStartSeconds(item: ContentSearchItem): number | undefined {
  if (hasSemanticMoment(item)) {
    const best = item.semanticMoment.startSeconds;
    if (typeof best === 'number' && Number.isFinite(best) && best >= 0) return best;
    return item.startMs / 1000;
  }
  if (isMomentItem(item)) {
    const startMs = item.startMs;
    if (typeof startMs === 'number' && Number.isFinite(startMs) && startMs >= 0) {
      return startMs / 1000;
    }
  }
  return undefined;
}

/**
 * Structured filters applied to a search.
 *
 * Facet selections are keyed generically by logical ``fieldId`` so nothing hardcodes a
 * facet list: ``facetValues`` holds multiselect selections, ``facetRanges`` holds
 * range (min/max) selections. The query builder resolves each id through the
 * projection's activated bindings, so these are field IDS, not physical field names.
 */
export interface SearchFilters {
  query: string;
  /**
   * Whether the caller asked for semantic retrieval (the search bar's toggle).
   *
   * Only reachable when the resolved profile OFFERS the toggle. Sent as-is rather than
   * resolved client-side: whether it could actually run is the server's answer, and it
   * comes back in `searchPlan.semantic` alongside a degradation naming why not.
   */
  semantic?: boolean;
  /** Multiselect facet selections, keyed by facet field id. */
  facetValues?: Record<string, string[]>;
  /**
   * The document kinds this request returns, sent as the request's `types`.
   *
   * Scope, not a filter. It replaced a `content.documentKind` facet pin, which only worked
   * when the profile happened to expose that field as a facet — a tenant profile that did not
   * blended the rails again — and which still ran every non-requested channel. `types` is
   * enforced by the route itself, so a non-requested channel is not dispatched at all.
   */
  types?: readonly string[];
  /**
   * The entity SELECTION: `#` tokens compiled to ids and type ids. Sent as
   * `filters.entities`, never folded into `facetValues` — the PROFILE decides what the
   * selection does to media (`entities.assetCombination`) and at which depth
   * (`entities.linkDepth`), so the server has to see it as a selection.
   */
  entities?: { ids?: readonly string[]; typeIds?: readonly string[] };
  /** Range facet selections (min/max as strings), keyed by facet field id. */
  facetRanges?: Record<string, { min?: string; max?: string }>;
  /**
   * Presence filters, keyed by facet field id — "has any value" / "has no value".
   *
   * A separate map rather than a reserved sentinel inside `facetValues`, because a sentinel
   * would be a legitimate corpus value on some field somewhere. `'missing'` is what answers
   * "show me the untagged assets", which no combination of value selections can express.
   */
  facetPresence?: Record<string, FacetPresenceMode>;
  /**
   * Limit the search to the items of one collection (`filters.collectionId`). The server
   * checks the caller's access to that collection, and the filter composes with every other.
   */
  collectionId?: string;
}

/**
 * The two presence operators, mirroring `PRESENCE_MODES` in `domain/query_builder.py`.
 *
 * A mode string rather than a boolean: this value travels through a URL param, a chip label
 * and an agent tool argument, and at least one of those would deliver `false` as the string
 * `"false"`.
 */
export type FacetPresenceMode = 'exists' | 'missing';

/** Sort order direction. */
export type SearchSortOrder = 'asc' | 'desc';

/**
 * Sort configuration. ``field`` is a free string driven by the sort allow-list
 * (intrinsic sorts + the profile's exposed sorts) rather than a closed union — a sort
 * the profile does not expose falls back to the default order AND says so in the plan.
 */
export interface SearchSort {
  field: string;
  order: SearchSortOrder;
}

/** Type-aware facet control kind. */
export type SearchFacetControl = 'multiselect' | 'range';

/**
 * A single multiselect facet bucket.
 *
 * ``count`` is DISTINCT ASSETS, not documents: a raw document count in a
 * projection holding an asset and every one of its matching moments is not a count of
 * anything a user asked about. ``documentCount`` travels alongside it because the gap
 * between the two is how many moments contributed.
 */
export interface SearchFacetBucket {
  value: string;
  count: number;
  documentCount?: number;
}

/** Numeric/date range bounds for a range facet. */
export interface SearchFacetRange {
  min: number | null;
  max: number | null;
}

/** One facet descriptor from the response facet map. */
export interface SearchFacet {
  control: SearchFacetControl;
  fieldType?: string;
  /**
   * Friendly label from the binding's logical name. When absent, the UI humanizes the
   * field id. Prevents a minted `fld-…` id from surfacing as a facet title.
   */
  label?: string | null;
  /** Present when ``control === 'multiselect'``. */
  values?: SearchFacetBucket[];
  /** Present when ``control === 'range'``. */
  range?: SearchFacetRange;
}

/** The dynamic facet map: keyed by logical field id (order preserved by the API). */
export type SearchFacets = Record<string, SearchFacet>;

/**
 * Cursor pagination metadata.
 *
 * No ``total`` — see :type:`SearchCounts`. A single number over a mix of kinds is the
 * one count nobody can act on, so the route does not send one and this type does not
 * invent one.
 */
export interface SearchPagination {
  nextCursor: string | null;
  hasMore: boolean;
  pageSize: number;
}

/**
 * Per-kind counts, global and exact.
 *
 * ``assets`` counts DISTINCT assets represented, including assets that matched only
 * through one of their moments — "12 moments across 5 assets" is the sentence a user
 * can act on. ``matchedDocuments`` is the raw hit tally, named for what it is so
 * nothing here claims to be a count of *results*.
 */
export interface SearchCounts {
  byDocumentKind?: Record<string, number>;
  /**
   * DISTINCT assets per retrieval lane — `segment` is the assets that matched through one of
   * their moments. Per lane, because a cross-lane union is not one aggregation.
   */
  assetsByChannel?: Record<string, number>;
  assets?: number;
  segments?: number;
  matchedDocuments?: number;
}

/**
 * What moment merging did to THIS PAGE.
 *
 * ``scope`` is always ``"page"`` and must be rendered as such. Merging runs over the
 * fetched window rather than the whole corpus, so these numbers are page-scoped while
 * :type:`SearchCounts` is global — printing one beside the other unqualified is how
 * "7 moments" becomes the answer to "how many moments matched".
 */
/**
 * What the moment merge did.
 *
 * **The field names here are the WIRE names, and they were wrong for a long time.** This
 * interface used to declare `momentsOnPage`, `contributorsOnPage`, `mergedRowsOnPage` and
 * `scope: 'page'`; the server has always sent `moments`, `contributors`, `rowsRemoved` and
 * `scope: 'resultSet'`. Every field therefore read `undefined`, the summary's merge note
 * was gated on `undefined > 0` and so never rendered once — a whole explanatory line that
 * existed, was tested against fixtures using the invented names, and could not appear in
 * production. Optional fields plus fixtures that agree with the type are exactly the
 * combination that hides this, which is why the names are now annotated with their origin.
 *
 * `scope` is `resultSet`, NOT the page: merging runs over the whole retrieved set before
 * pagination, so on a 9-row page it can legitimately report 130 contributors. Copy built
 * on these numbers must not say "on this page".
 */
export interface SearchMergeReport {
  applied: boolean;
  /** The window merging ran over — the retrieved result set, not the visible page. */
  scope: 'resultSet';
  maxSpanSeconds?: number;
  /** Rows remaining after merging. */
  moments?: number;
  /** Raw documents behind those moments. The gap is what the merge removed. */
  contributors?: number;
  /** `contributors - moments`, sent explicitly rather than left to be derived. */
  rowsRemoved?: number;
  /** Relative score-delta gate for joining abutting spans. */
  adjacencyScoreEpsilon?: number;
  adjacencyGapSeconds?: number;
  /** `segment` when each clip became its own row, `asset` when collapsed. */
  semanticGranularity?: string;
}

/** One page of the ``POST /search`` response (the ``data`` envelope). */
export interface SearchResponse {
  items: ContentSearchItem[];
  pagination: SearchPagination;
  counts?: SearchCounts;
  merge?: SearchMergeReport;
  facets?: SearchFacets;
  /** The explainable search plan — which profile ran, and what it dropped. */
  searchPlan?: SearchPlan;
}

/**
 * What the server actually ran — which profile resolved, how the text parsed, and
 * which filters were applied. Typed loosely below the top level: the plan is for
 * display and diagnostics, and pinning every nested shape here would break the UI
 * on an additive backend change.
 */
export interface SearchPlan {
  profile?: {
    profileId: string;
    revision?: number;
    status?: string;
  };
  /** The profile's retrieval mode (`keyword` | `hybrid` | `embedding`). */
  searchMode?: string;
  /**
   * What was asked for versus what ran. `requested && !applied` means the results are
   * keyword-only despite the switch reading ON — the paired degradation says why.
   */
  semantic?: { requested?: boolean; applied?: boolean };
  originalText?: string;
  remainingText?: string;
  /**
   * The keyword side of the plan.
   *
   * Typed only as far as it is CONSUMED — the parsed query as the parser understood it,
   * and the per-field boosts that ordered the lexical hits. The rest of the shape stays
   * open because it is large, server-owned, and read by nothing here; typing it
   * speculatively would invite drift with no consumer to catch it.
   */
  keywordPlan?: {
    parsedQuery?: {
      /** The query as the parser understood it, e.g. `a AND chase AND scene`. */
      display?: string;
      droppedTerms?: unknown[];
      droppedGroups?: unknown[];
      unbalancedQuote?: boolean;
      [key: string]: unknown;
    };
    /** Per-field boosts, which are the lexical half of "why this order". */
    fieldBoosts?: Array<{ fieldId: string; boost: number }>;
    [key: string]: unknown;
  };
  appliedFilters?: Record<string, unknown>[];
  degradations?: Record<string, unknown>[];
  /**
   * Which physical projection answered. Never a user control (index selection is not a
   * setting), but hiding it entirely makes an incident unexplainable.
   */
  projection?: { projectionId?: string; revision?: number };
  /**
   * One entry per DECLARED retrieval channel, in the profile's channel order — including
   * the ones that did not run. A channel absent from this list is indistinguishable from
   * a channel that was never declared, so a lane dropping out of retrieval would look
   * like a profile that never had it.
   */
  channels?: SearchPlanChannel[];
  /**
   * Whether some declared channel did not contribute, so these results are a SUBSET of
   * what the profile describes. Its own flag rather than something to infer from
   * `channels`, because that inference is one every consumer would have to redo.
   */
  partial?: boolean;
  /**
   * What the per-asset diversity cap did, or why it could not run. Present even when it
   * did nothing: a cap that silently suppresses nothing is indistinguishable from a
   * corpus that happened to be diverse, and the two call for opposite next actions.
   */
  diversity?: {
    maxRowsPerAsset?: number;
    applied?: boolean;
    rowsSuppressed?: number;
    assetsCapped?: string[];
    reason?: string;
  };
  /**
   * The fusion SETTINGS that produced this ordering, not just its outcome. A hybrid
   * ordering is otherwise unfalsifiable — two profiles with different `rrfK` return
   * differently-ordered rows that are equally plausible.
   */
  fusion?: {
    strategy?: string | null;
    rrfK?: number;
    channelWeights?: Record<string, number>;
    depth?: number;
    rowsFused?: number;
    applied?: boolean;
    reason?: string;
    /** How raw per-channel scores were made comparable before combining. */
    normalization?: string | null;
    /** How the normalised per-channel scores were combined (e.g. `arithmetic`). */
    combination?: string | null;
    /**
     * Where `channelWeights` came from — `router` when an intent model chose them,
     * otherwise the profile's static configuration.
     *
     * The distinction is the difference between "this profile always ranks visual highest"
     * and "a model decided visual mattered for THIS query", which are different answers to
     * "why did I get these results" and call for different next actions (edit the profile
     * versus rephrase the query).
     */
    weightSource?: string | null;
    /**
     * The intent router's decision, present only when it ran.
     *
     * `reasoning` is the model's own sentence explaining the split. It is the single most
     * useful thing in the whole plan for a user asking why they got these results, and it
     * is prose from a model — so it is displayed as an attributed quote rather than as
     * system copy, and never parsed.
     */
    router?: {
      /**
       * The weight given to each MODALITY, which is the layer the model actually reasons
       * about. `channelWeights` above is the derived per-channel projection of these, so
       * the two must be shown as cause and effect and not as two competing tables.
       */
      modalityWeights?: Record<string, number>;
      modelId?: string;
      /** Whether the decision was served from cache — why the latency is what it is. */
      cached?: boolean;
      latencyMs?: number;
      reasoning?: string;
    };
  };
  /**
   * Which pagination regime served this page. `materialized` is bounded and cached;
   * `composite` is unbounded, uncached, and runs neither the merge nor the diversity cap.
   * A client that treats a bounded set as unbounded pages into a refusal it did not
   * expect, so the regime is named rather than left to be guessed from the cursor shape.
   */
  pagination?: {
    regime?: 'materialized' | 'composite';
    cacheHit?: boolean;
    boundedAt?: number | null;
    offset?: number;
    channelsResumed?: string[];
  };
  /**
   * What the cross-encoder rerank stage did, or why it did not run. Present even when the
   * stage is off, because `requested: false` and `applied: false` are the shipped default
   * and must not read the same as a rerank that was asked for and failed.
   *
   * `rerankedThrough` is how far the pass actually REACHED, which is not `depth`: a result
   * set shorter than the configured depth is reranked to its end, and a client that reads
   * `depth` as the considered window overstates what the model saw.
   */
  rerank?: {
    requested?: boolean;
    applied?: boolean;
    /** Only ever set on a skip. `applied: true` carries no reason. */
    reason?: string;
    /** The resolved model alias, present only when the stage ran. */
    model?: string;
    depth?: number;
    rerankedThrough?: number;
    /**
     * How many rows the model returned a score for. Lower than `rerankedThrough` when a
     * row rendered to no text and was never sent — such a row keeps its fused place
     * rather than being dropped or given a default score.
     */
    rowsScored?: number;
    /**
     * Every row that moved, as 1-based `from`/`to` positions within the window. Absent
     * rows did not move; an empty array means the model agreed with the fused order,
     * which is a different fact from the stage not running.
     */
    positionDeltas?: Array<{ id: string; from: number; to: number }>;
    elapsedMs?: number;
  };
}

/** One retrieval channel's outcome, exactly as `ChannelOutcome.as_plan_entry` emits it. */
export interface SearchPlanChannel {
  channelId: string;
  /**
   * Human name for a vector channel's index ("Video · Visual · Segment (Marengo 3.5)").
   * Absent for lexical channels, which are named from their projection, and whenever
   * the server could not resolve it.
   */
  label?: string | null;
  /** The read alias or index this channel queried. */
  index?: string;
  /** `ok` | `skipped` | `unavailable`. */
  state?: string;
  /**
   * Whether this channel produced a result set at all. Stated as well as `state` because
   * it is the question a reader actually has, and deriving it from a string comparison in
   * every consumer is how one consumer gets it backwards.
   *
   * A channel that answered with ZERO ROWS is `searched: true` and is not a fault; an
   * unavailable one is `searched: false`. Both contribute nothing to the page, which is
   * exactly why this cannot be inferred from `documents`.
   */
  searched?: boolean;
  /** Named skip or failure reason, or null when the channel answered. */
  reason?: string | null;
  detail?: string | null;
  /** How many documents this channel contributed to the retrieved window. */
  documents?: number;
  /** This channel's own `track_total_hits` total, over the whole filtered set. */
  total?: number;
}

/**
 * What the resolved profile can actually do (``GET /search/capabilities``).
 *
 * Reports only bindings that RESOLVE, so the UI never renders a control the query path
 * would drop. ``targets`` is the one the result list needs BEFORE the first response:
 * a profile that searches moments gets the blended ranked list, and inferring that
 * from whatever page 1 happened to contain would flip the layout as the user types.
 */
export interface SearchCapabilities {
  profile?: {
    profileId: string;
    revision?: number;
    status?: string;
    name?: string;
  };
  searchMode?: string;
  /**
   * The Semantic toggle's contract. `toggleAvailable` decides whether the control is
   * RENDERED (the profile's choice); `executable` says whether switching it on would
   * change the retrieval at all.
   */
  /**
   * Scope: which kinds a search covers by default, whether the reader may
   * change it, and which scopes the profile can SERVE — derived from its runnable channels,
   * so the page never offers a rail the profile cannot run.
   */
  scope?: {
    defaultScope?: 'assets' | 'entities' | 'all';
    userSelectable?: boolean;
    available?: ('assets' | 'entities' | 'all')[];
  };
  /** Entity FILTER behaviour: which `#type` scopes are offered, and asset narrowing. */
  entities?: {
    scopeTypes?: string[];
    /** What a selection does to MEDIA results; the server enforces it. */
    assetCombination?: 'and' | 'none';
    /** `related`: direct links plus one hop over any relationship type; `direct`: own links. */
    linkDepth?: 'direct' | 'related';
  };
  semantic?: {
    toggleAvailable?: boolean;
    /**
     * The state the switch starts in — and, when `toggleAvailable` is false, the state
     * every search on this profile runs with. Reading only `toggleAvailable` left a
     * client unable to tell a hidden-and-ON profile from a hidden-and-OFF one, so it
     * assumed OFF and a provider-backed profile retrieved nothing.
     */
    defaultOn?: boolean;
    executable?: boolean;
    unavailableReason?: string | null;
  };
  syntax?: Record<string, unknown>;
  /** Declared targets, e.g. ``["assets", "segments"]``. */
  targets?: string[];
  searchableFieldIds?: string[];
  /**
   * `label` is the binding's logical name ("Slug" for a minted `fld-…` id). Absent on older
   * servers; the client then falls back to a translation or the humanized id.
   */
  facets?: { fieldId: string; control?: string; label?: string | null }[];
  sorts?: { fieldId: string; defaultOrder?: string; label?: string | null }[];
  inlineCommands?: SearchInlineCommand[];
  suggestFieldIds?: string[];
  /**
   * Whether `POST /search/suggestions` with `fieldId` OMITTED will return anything.
   *
   * The client renders the inline `@` affordance from this rather than probing and showing an
   * empty popup. False whenever the profile declares no suggestible field — or declares some
   * that no projection binds, since the server drops those and reports `fieldNotProvisioned`.
   */
  valueSuggestAvailable?: boolean;
  degradations?: Record<string, unknown>[];
}

/**
 * A slash-menu command offered by the resolved profile (plan C.4a).
 *
 * FULLY GENERIC by construction: a command is a label plus the ids of fields it
 * filters, and the editor widget is chosen from each field's Schema TYPE. There are
 * no domain-specific commands in code — a "rights" command is just a command whose
 * `fieldIds` happen to be rights fields, on a tenant that authored them. So the menu
 * must render whatever the profile sends and must never special-case a `commandId`.
 */
export interface SearchInlineCommand {
  commandId: string;
  label: string;
  fieldIds: string[];
  kind?: string;
  description?: string;
  /** Alternate names the command matches on, e.g. `["rights"]` for `/clearance`. */
  aliases?: string[];
  icon?: string | null;
  /** Lower sorts first. */
  priority?: number;
}

/**
 * A profile the CALLER may select, from ``GET /search/profiles``.
 *
 * Permission-filtered server-side: an unauthorized profile is ABSENT rather than
 * returned-and-disabled, because a disabled entry still discloses that the profile
 * exists and what it is called. So the UI renders every item it receives
 * and never filters again.
 */
export interface SelectableSearchProfile {
  profileId: string;
  name: string;
  description?: string | null;
  icon?: string | null;
  status: string;
  isTenantDefault: boolean;
  /** Published, but with some declared capability unavailable. */
  degraded: boolean;
}

/**
 * Search UI state the STORE owns.
 *
 * Deliberately small. Facet selections, sort and the chosen profile live in the URL
 * (`features/search/url-state`) because they describe what was searched and must be
 * shareable, back-navigable and replayable from a saved search. What is left here is a
 * per-user preference (`pageSize`), transient UI (`focusedFacetFieldId`), and a MIRROR of
 * the address (`filters.query`, `filters.semantic`, `profileId`) for the consumers that
 * cannot see the search route's params — the global top-bar `SearchInput`, chat's
 * `getSelectedProfileId()`, and `ResultsHeader`'s query fallback. The mirror is never read
 * by the request path.
 */
export interface SearchState {
  filters: SearchFilters;
  pageSize: number;
  /**
   * The profile the caller has chosen, or `null` to use the tenant default.
   *
   * `null` is NOT the same as the default profile's id. Sending no `profileId` lets the
   * server resolve the tenant default at query time, so a tenant that changes its
   * default is followed automatically; pinning the id would freeze every user on the
   * profile that happened to be default when they last searched.
   */
  profileId: string | null;
  /**
   * The search scope chosen off the search route, or `null` to follow the profile.
   *
   * On the search route the address (`?scope=`) is the truth and this mirrors it; anywhere
   * else there is no address to write, so the pill writes here and the bar carries the
   * value into the next search. Same shape and same reasoning as `profileId` above.
   */
  scope: 'all' | 'assets' | 'entities' | null;
  /**
   * The facet group the slash menu asked to reveal, or `null`.
   *
   * A slash command names FIELDS, not values — the profile decides which fields are
   * inline-filter-eligible and the Schema type decides the editor. So selecting a
   * command cannot apply a filter on its own; it points at the control that can. Held
   * in the store because the command is chosen in the top-bar search input and the
   * control lives in the facet panel on the results page.
   */
  focusedFacetFieldId: string | null;
  /**
   * Whether the filters modal is open.
   *
   * Held in the store because the trigger (the button in the top-bar search input) and the
   * modal (rendered by the results route, where the facet data and the URL patchers live)
   * are in different component trees. A local `useState` in the input could not reach the
   * route, and lifting the facet data up to the input instead would put the whole search
   * response in global state for one button. This is the smaller coupling: a single boolean.
   */
  filtersModalOpen: boolean;
}

/**
 * Actions on the store's own state.
 *
 * There is deliberately no `toggleFacetValue` / `setFacetRange` / `setSort` / `resetFilters`
 * here. Those used to exist and became a trap the moment the URL took over: a component
 * wired to them would change store state that the request path no longer reads, so the
 * facet would appear to do nothing. The address helpers in `../url-state` are the only way
 * to change a filter.
 */
export interface SearchActions {
  setQuery: (query: string) => void;
  setFilters: (filters: Partial<SearchFilters>) => void;
  setPageSize: (pageSize: number) => void;
  /** Choose a profile, or `null` to fall back to the tenant default. */
  setProfileId: (profileId: string | null) => void;
  /** Choose a scope off the search route, or `null` to follow the profile. */
  setScope: (scope: 'all' | 'assets' | 'entities' | null) => void;
  /** Ask the facet panel to reveal one field's control (slash-menu selection). */
  setFocusedFacetField: (fieldId: string | null) => void;
  /** Open or close the filters modal (trigger lives in the search bar, modal in the route). */
  setFiltersModalOpen: (open: boolean) => void;
}

// Re-export ConfidenceLevel for convenience (used by ResultsHeader's filter UI).
export type { ConfidenceLevel } from '../components/ConfidenceFilter';
