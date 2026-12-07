import type { BaseEntity } from '@/shared/api';

/**
 * Search Profile types.
 *
 * A profile is the tenant's search experience: which fields free text targets,
 * which facets and sorts are offered, and which slash-menu commands exist.
 *
 * Profiles bind LOGICAL schema field ids, never physical index fields, so an
 * index change never rewrites a profile. Whether a bound field is actually
 * queryable is decided at publish time against the projection's field bindings —
 * which is why `status` and `degradations` matter more than they might look.
 */

/** Lifecycle. A profile only serves queries in `published`/`published_degraded`. */
export type ProfileStatus =
  | 'draft'
  | 'validating'
  | 'published'
  /** Published, but at least one OPTIONAL binding was unavailable. Runs with the valid subset. */
  | 'published_degraded'
  /** A REQUIRED binding was unavailable. Not selectable, cannot execute. */
  | 'blocked'
  | 'archived';

/**
 * How a profile retrieves.
 *
 * `keyword` is the only mode with a complete read path today: no vector index is
 * queried anywhere, so `hybrid` publishes DEGRADED with its semantic half named,
 * and `embedding` is BLOCKED at publish because no subset of it runs.
 */
export type SearchMode = 'keyword' | 'hybrid' | 'embedding';

/**
 * Which channels may produce relevance. Configured, unlike `SearchMode`, which is derived:
 * one reports what the channels ARE, the other which of them the operator trusts.
 */
export type RetrievalMode = 'channels' | 'provider';

/** Entity FILTER behaviour. Whether entities exist is the entity channel. */
export interface EntitySettings {
  scopeTypes: string[];
  /** What a selected entity does to MEDIA results; the server enforces it. */
  assetCombination: 'and' | 'none';
  /** `related`: direct links plus one hop over any relationship type; `direct`: own links. */
  linkDepth: 'direct' | 'related';
}

/** Which result kinds a profile's searches cover by default. */
export type SearchScopeValue = 'assets' | 'entities' | 'all';

/**
 * How an intent-router answer combines with the profile's channel weights (search plan
 * `off` never consults the router, `replace` lets its weights replace the
 * profile's (the default), `multiply` applies the profile's weights as a prior.
 */
export type RoutingMode = 'off' | 'replace' | 'multiply';

/** Fusion settings as the server returns them. The editor authors only `routingMode`. */
export interface FusionSettings {
  strategy: string;
  rrfK: number;
  normalization: string;
  combination: string;
  channelWeights: Record<string, number>;
  depth: number;
  routingMode: RoutingMode;
}

/** The profile's scope policy. Availability is derived server-side from the channels. */
export interface ScopePolicy {
  defaultScope: SearchScopeValue;
  userSelectable: boolean;
}

/** The modes that have a semantic half at all — the only ones that may offer the toggle. */
export const SEMANTIC_MODES: readonly SearchMode[] = ['hybrid', 'embedding'];

export type FacetControl = 'multiselect' | 'range';

/** Why a profile is not fully intact. Always names the field and the reason. */
export interface Degradation {
  kind: /**
     * The profile does not enable this field for this operation — a profile
     * decision, so the remedy is to edit the profile, or nothing at all, because
     * withholding a field is a legitimate thing for a profile to do.
     */
    | 'fieldNotEnabled'
    /**
     * The field is enabled but the index cannot serve it. Split from the former
     * `fieldUnavailable` because the two remedies differ in kind: a profile to
     * edit versus an index to provision, and one label cannot say which.
     */
    | 'fieldNotProvisioned'
    /**
     * Pre-6.3 producers. Kept because Config and Search deploy independently, so a
     * response can still carry this during a rolling deploy. Render it as
     * `fieldNotProvisioned`; do not add new emissions.
     *
     * @deprecated
     */
    | 'fieldUnavailable'
    | 'commandUnavailable'
    | 'strategyUnavailable'
    | 'termsTruncated'
    | 'profileSubstituted'
    /** A declared target names a kind the profile cannot return. */
    | 'targetUnavailable';
  fieldId: string | null;
  /**
   * The retrieval channel this concerns, when it concerns one — never a field id.
   * Always `null` from the publish path, which reports about fields; the key is present
   * because both producers of degradations emit the same shape, so a reader need not
   * know which one sent the row.
   */
  channelId?: string | null;
  feature: string | null;
  reason: string;
  detail: string;
  /** Whether a normal user should see this, vs admin-only detail. */
  userVisible: boolean;
}

export interface SyntaxPolicy {
  implicitOperator: string;
  /** Fixed to `or` across every profile — comma binds loosest. */
  commaOperator: string;
  allowQuotedPhrases: boolean;
  allowExplicitOperators: boolean;
  allowedExplicitOperators: string[];
  allowNegation: boolean;
  allowParentheses: boolean;
  minimumShouldMatch: string | null;
  maxTerms: number;
  maxOrGroups: number;
  /** Match the last word as a prefix too (the entity channel's typeahead). Absent means off. */
  prefixLastTerm?: boolean;
}

export interface KeywordFieldBinding {
  fieldId: string;
  boost: number;
  highlight: boolean;
  /** A missing REQUIRED binding blocks the profile instead of degrading it. */
  required: boolean;
}

/**
 * Lexical channels retrieve text; vector channels retrieve embeddings; provider
 * channels hand the query text to the tenant's search provider (the Bedrock managed
 * knowledge base), which embeds, retrieves and ranks inside the service.
 */
export type ChannelKind = 'lexical' | 'vector' | 'provider';

/**
 * One index a profile retrieves from.
 *
 * Keyword bindings live HERE, not in a flat list on the profile, because a logical
 * field is bound in exactly one projection — so a boost has to name the channel it
 * applies to. `retrievalPolicy.searchMode` is derived from the set of channel kinds,
 * which is why neither it nor the flattened bindings can be written.
 */
export interface SearchChannel {
  channelId: string;
  /** The projection this channel reads. A channel is defined by its index. */
  projection: string;
  kind: ChannelKind;
  keywordFields: KeywordFieldBinding[];
  namespaces: string[];
  retrieveDepth: number;
  /**
   * The stable name for a vector corpus. Preferred over `indexId`: repointing the
   * route is how an index's geometry changes, so a pinned `indexId` keeps querying
   * the retired index after a cutover.
   */
  routeAlias: string | null;
  indexId: string | null;
  embeddingSetId: string | null;
  modelId: string | null;
  modelVersion: string | null;
  /**
   * Which provider embeds the QUERY with `modelId` (`bedrock`, `twelvelabs`). Null
   * means Bedrock — every channel written before this field existed.
   */
  modelProviderId?: string | null;
  dimensions: number | null;
  modalities: string[];
  representationIds: string[];
  /** Provider channels only: the tenant's search provider this channel retrieves through. */
  providerId?: string | null;
  /** This channel's own keyword grammar; absent means the profile's. */
  syntax?: Record<string, unknown>;
}

export interface FacetBinding {
  fieldId: string;
  control: FacetControl;
  required: boolean;
  /** What the filter panel calls the facet. Absent: the field's logical name. */
  label?: string;
}

export interface SortBinding {
  fieldId: string;
  defaultOrder: 'asc' | 'desc';
  required: boolean;
}

/**
 * A slash-menu command. Fully generic: it is just field ids plus presentation,
 * with the editor chosen from each field's schema TYPE. There are no
 * domain-specific commands in code.
 */
export interface InlineCommand {
  commandId: string;
  kind: 'searchFilter';
  label: string;
  description: string;
  aliases: string[];
  icon: string | null;
  priority: number;
  fieldIds: string[];
}

/** A typed document boost. No scripts, no raw query DSL. */
export interface RankingRule {
  ruleId: string;
  kind: 'documentBoost';
  when: { fieldId: string; operator: string; value: unknown };
  boost: number;
}

export interface SearchProfile extends BaseEntity {
  profileId: string;
  revision: number;
  status: ProfileStatus;
  display: {
    name: string;
    description: string;
    icon: string | null;
    allowUserSelection: boolean;
  };
  availability: {
    /** Permission required to SELECT this profile. Never grants data access. */
    selectionPermission: string | null;
    allowUserDefault: boolean;
  };
  targets: string[];
  /** Moment-merge policy. Echoed back by the editor for the same reason. */
  momentMerge: { enabled: boolean; maxSpanSeconds: number };
  /** Entity filter behaviour. */
  entities?: EntitySettings;
  /** Scope policy. */
  scope?: ScopePolicy;
  /** Fusion settings. Echoed back by the editor with only `routingMode` changed. */
  fusion?: FusionSettings;
  retrievalPolicy: {
    /** DERIVED from `channels`, read-only. Declaring a vector channel is what changes it. */
    searchMode: SearchMode;
    /**
     * WRITABLE, unlike `searchMode`: which of the profile's channels ranking may come
     * from. `provider` means the search provider alone, with the other lanes kept only
     * to resolve the user's filters.
     */
    retrievalMode: RetrievalMode;
    /** The Semantic switch's initial position, and the forced state when it is hidden. */
    semanticDefault: boolean;
    /**
     * Whether the search bar's Semantic toggle is RENDERED for this profile. Only
     * honoured in a semantic mode: the publish gate forces it off elsewhere, so a
     * keyword profile can never show a switch that changes nothing.
     */
    showSemanticToggle: boolean;
    keyword: {
      syntax: SyntaxPolicy;
      /**
       * Every lexical channel's keyword fields, flattened — DERIVED and read-only,
       * exactly like `searchMode`.
       *
       * Read this to ask "what text is searchable at all". To CHANGE a binding, write
       * it to the channel that holds the field (`channels[].keywordFields`); the server
       * rejects this key on write rather than ignoring it.
       */
      fieldBindings: KeywordFieldBinding[];
    };
  };
  /** One entry per index retrieved from. The authority for keyword bindings. */
  channels: SearchChannel[];
  facets: FacetBinding[];
  sorts: SortBinding[];
  inlineCommands: InlineCommand[];
  rankingRules: RankingRule[];
  suggestFieldIds: string[];
  degradations: Degradation[];
  isTenantDefault: boolean;
  /** ISO-8601 UTC; format client-side in the viewer's locale. */
  updatedAt: string;
}

/**
 * One projection a profile was validated against.
 *
 * A LIST of these, never one: a profile's channels read several projections and the gate
 * resolves each field in the projection that holds it, so naming a single projection would
 * report whichever sorted first for a failure in another lane.
 */
export interface ProjectionRef {
  projectionId: string;
  revision: number;
  manifestHash: string;
}

/** Dry-run of the publish gate. Never mutates. */
export interface ProfileValidation {
  profileId: string;
  wouldPublishAs: ProfileStatus;
  projections: ProjectionRef[];
  degradations: Degradation[];
  boundFieldCount: number;
}

/** Per-field coverage report — which bindings resolve, and to what. */
export interface ProfileDependencies {
  profileId: string;
  projections: ProjectionRef[];
  fields: {
    fieldId: string;
    /** Human label from the binding's logical_name; falls back to the id. */
    displayName: string;
    feature: string;
    bound: boolean;
    physicalField: string | null;
    mappingType: string | null;
  }[];
  unboundCount: number;
}

/**
 * One field an author MAY bind, from the projection's activated catalog.
 *
 * This is the editor's option source — NOT `ProfileDependencies`, which
 * enumerates a profile's own fields and is therefore circular as a picker source
 * (a new profile has none, and an existing one could only re-pick what it has).
 */
export interface BindableField {
  fieldId: string;
  /** Human label from the binding's logical_name; falls back to the id. */
  displayName: string;
  /**
   * The projection that binds this field, or null when only Schema declares it.
   *
   * The editor needs this to write a keyword binding to the right channel — bindings
   * live on the channel reading the projection that holds the field.
   */
  projection: string | null;
  mappingType: string | null;
  sortMappingType: string | null;
  sourcePath: string | null;
  /** Operations this field can serve, e.g. `["facet","filter","keyword"]`. */
  operations: string[];
  /**
   * The physical field per operation. One logical field resolves DIFFERENTLY per
   * operation (`title` for keyword, `title.keyword` for sort), so this is a map
   * rather than a single value.
   */
  physicalFields: Record<string, string>;
  fieldType: string | null;
  schemaId: string | null;
  /** Whether a projection revision has activated this field. */
  bound: boolean;
  /** Whether the Schema service declares it (false for index-native columns). */
  declaredBySchema: boolean;
  /** Usable NOW: declared by Schema AND bound by the projection. */
  keywordEligible: boolean;
  facetEligible: boolean;
  sortable: boolean;
  suggestEligible: boolean;
  filterEligible: boolean;
  /**
   * What Schema permits regardless of binding state, so the UI can distinguish
   * "not allowed" from "allowed but not bound in this projection revision".
   */
  declaredCeiling: {
    keyword: boolean;
    facet: boolean;
    sort: boolean;
    suggest: boolean;
    filter: boolean;
  };
}

/** The full catalog of bindable fields: Schema's declared set + binding state. */
export interface BindableFieldCatalog {
  projections: ProjectionRef[];
  /**
   * False when the Schema service did not answer — the catalog then holds bound
   * fields only, and the UI must say so rather than presenting a short list as
   * though it were complete.
   */
  schemaAvailable: boolean;
  fields: BindableField[];
}

/**
 * Body for create and update.
 *
 * `PUT` REPLACES the stored record — the backend rebuilds the profile from this body
 * alone, so any field omitted here reverts to its dataclass default. Every field the
 * editor does not offer a control for therefore still has to be representable, so the
 * editor can carry the stored value through. Omitting one is not "leave unchanged", it
 * is "reset to default", which is how pressing Save silently downgraded a profile.
 */
export interface CreateSearchProfileInput {
  display: {
    name: string;
    description?: string;
    icon?: string | null;
    allowUserSelection?: boolean;
  };
  availability?: { selectionPermission?: string | null; allowUserDefault?: boolean };
  targets?: string[];
  /** Passthrough — no control, but a replace would reset the merge span. */
  momentMerge?: { enabled?: boolean; maxSpanSeconds?: number };
  /** Entity filter behaviour. Omit to leave unchanged. */
  entities?: Partial<EntitySettings>;
  /** Scope policy. Omit to leave unchanged. */
  scope?: Partial<ScopePolicy>;
  /**
   * Fusion settings. Omit to leave unchanged. When sent, send the whole stored block: the
   * server replaces it, so a partial block would reset the weights and `rrfK`.
   */
  fusion?: Partial<FusionSettings>;
  retrievalPolicy?: {
    /**
     * `searchMode` is deliberately absent: it is derived from `channels` and the server
     * REJECTS it. Declare a vector channel to reach hybrid or embedding retrieval.
     *
     * `keyword.fieldBindings` is absent for the same reason — write bindings to
     * `channels[].keywordFields`.
     */
    showSemanticToggle?: boolean;
    /** Omit to leave unchanged — the server treats an absent key as "keep". */
    retrievalMode?: RetrievalMode;
    /** Omit to leave unchanged. Independent of `showSemanticToggle`. */
    semanticDefault?: boolean;
    keyword?: { syntax?: Partial<SyntaxPolicy> };
  };
  /**
   * Retrieval lanes, including their keyword bindings.
   *
   * OMIT to leave the stored channels untouched; that is what the server does with an
   * absent key, and it is how a form that authors only the lexical lane avoids erasing
   * a vector one. An explicit `[]` still clears them.
   */
  channels?: {
    channelId: string;
    projection: string;
    kind: ChannelKind;
    keywordFields?: { fieldId: string; boost?: number; highlight?: boolean; required?: boolean }[];
    namespaces?: string[];
    retrieveDepth?: number;
    routeAlias?: string | null;
    indexId?: string | null;
    embeddingSetId?: string | null;
    modelId?: string | null;
    modelVersion?: string | null;
    modelProviderId?: string | null;
    dimensions?: number | null;
    modalities?: string[];
    representationIds?: string[];
    providerId?: string | null;
    syntax?: Record<string, unknown>;
  }[];
  facets?: { fieldId: string; control?: FacetControl; required?: boolean; label?: string }[];
  sorts?: { fieldId: string; defaultOrder?: 'asc' | 'desc'; required?: boolean }[];
  /** Passthrough — no control in the editor. */
  inlineCommands?: InlineCommand[];
  /** Passthrough — no control in the editor. */
  rankingRules?: RankingRule[];
  suggestFieldIds?: string[];
}

export type UpdateSearchProfileInput = CreateSearchProfileInput;

export interface SearchProfileFilters {
  status?: ProfileStatus;
}
