/**
 * Reading and writing a profile's keyword bindings.
 *
 * Keyword fields are stored on the CHANNEL that reads the projection holding the field
 * (`channels[].keywordFields`) — a logical field is bound in exactly one projection, so a
 * boost has to name its lane. The API additionally emits a flattened, read-only
 * `retrievalPolicy.keyword.fieldBindings` for readers that only want "what text is
 * searchable at all".
 *
 * These helpers exist because both the list panel and the editor need that answer, and
 * open-coding it is what produced the outage this module was written to fix: the panel
 * dereferenced `keyword.fieldBindings.length` on a response that carried neither the
 * flattened key nor any channel reader, and the resulting TypeError took down the whole
 * settings route through its error boundary.
 */

import type {
  CreateSearchProfileInput,
  KeywordFieldBinding,
  SearchMode,
  SearchProfile,
} from './types';

/**
 * Every keyword binding on the profile, deduplicated by field id in channel order.
 *
 * Prefers `channels`, which is authoritative, and falls back to the flattened key.
 * Both paths are optional-safe on purpose: Config and the frontend deploy
 * independently, so this has to hold whichever side is older.
 */
export function keywordBindingsOf(
  profile: Pick<SearchProfile, 'channels' | 'retrievalPolicy'> | undefined | null
): KeywordFieldBinding[] {
  if (!profile) return [];

  const fromChannels = (profile.channels ?? [])
    .filter((channel) => channel.kind === 'lexical')
    .flatMap((channel) => channel.keywordFields ?? []);
  if (fromChannels.length > 0) return dedupeByFieldId(fromChannels);

  return dedupeByFieldId(profile.retrievalPolicy?.keyword?.fieldBindings ?? []);
}

function dedupeByFieldId(bindings: KeywordFieldBinding[]): KeywordFieldBinding[] {
  const seen = new Set<string>();
  const out: KeywordFieldBinding[] = [];
  for (const binding of bindings) {
    if (seen.has(binding.fieldId)) continue;
    seen.add(binding.fieldId);
    out.push(binding);
  }
  return out;
}

/** Whether the profile retrieves embeddings — the half a Semantic toggle would expose. */
export function hasVectorChannel(
  profile: Pick<SearchProfile, 'channels'> | undefined | null
): boolean {
  return (profile?.channels ?? []).some((channel) => channel.kind === 'vector');
}

/** A lexical channel id for a projection. Stable, so re-saving does not churn ids. */
function lexicalChannelId(projection: string): string {
  return projection;
}

/**
 * Rewrite the profile's lexical channels so they carry exactly `selection`.
 *
 * Returns the FULL channel list to send, vector lanes included and untouched — the
 * endpoint replaces the profile from the body, so a partial list would delete whatever it
 * omitted.
 *
 * Three rules, each of which existed as a bug first:
 *   * a field keeps the boost/highlight/required it was already tuned with, because
 *     recomputing from list position flattened every hand-tuned boost;
 *   * a field moves to the channel that owns its projection, so a binding cannot land on
 *     a lane whose index cannot resolve it;
 *   * a projection with no lexical channel yet gets one, which is what makes a profile
 *     created through the editor publishable instead of `blocked` for having no keyword
 *     field.
 *
 * `projectionOf` comes from the bindable-field catalog. A field whose projection is
 * unknown is dropped rather than guessed: a binding on the wrong channel is silently
 * unresolvable, which is strictly worse than a field the author can see was not saved.
 */
export function channelsWithKeywordSelection({
  profile,
  selection,
  projectionOf,
  fallbackProjection,
}: {
  profile: SearchProfile | undefined;
  selection: string[];
  projectionOf: (fieldId: string) => string | null;
  /** Used when the catalog cannot place a field and the profile already has a lexical lane. */
  fallbackProjection?: string | null;
}): NonNullable<CreateSearchProfileInput['channels']> {
  const existing = profile?.channels ?? [];
  const storedBindings = new Map(keywordBindingsOf(profile).map((b) => [b.fieldId, b]));

  // Group the selection by owning projection, preserving the author's order.
  const byProjection = new Map<string, KeywordFieldBinding[]>();
  selection.forEach((fieldId, index) => {
    const projection = projectionOf(fieldId) ?? fallbackProjection ?? null;
    if (!projection) return;
    const stored = storedBindings.get(fieldId);
    const bindings = byProjection.get(projection) ?? [];
    bindings.push({
      fieldId,
      // A newly added field is the only one that takes a derived default. The first
      // field overall is the primary one, which is why it alone defaults to required.
      boost: stored?.boost ?? (index === 0 ? 3 : 1),
      highlight: stored?.highlight ?? false,
      required: stored?.required ?? index === 0,
    });
    byProjection.set(projection, bindings);
  });

  const out: NonNullable<CreateSearchProfileInput['channels']> = [];
  const placed = new Set<string>();

  for (const channel of existing) {
    if (channel.kind !== 'lexical') {
      // Vector lanes are not authored here, and echoing them verbatim is what keeps a
      // hybrid profile hybrid across a save from a form that only knows about text.
      out.push({ ...channel });
      continue;
    }
    placed.add(channel.projection);
    out.push({ ...channel, keywordFields: byProjection.get(channel.projection) ?? [] });
  }

  // Projections the author reached that had no lexical channel yet.
  for (const [projection, keywordFields] of byProjection) {
    if (placed.has(projection)) continue;
    out.push({
      channelId: lexicalChannelId(projection),
      projection,
      kind: 'lexical',
      keywordFields,
    });
  }

  // A lexical channel left with no fields is not a lane, it is a profile that answers
  // every text query with nothing. Drop it so the shape matches what publish will accept.
  return out.filter(
    (channel) => channel.kind !== 'lexical' || (channel.keywordFields?.length ?? 0) > 0
  );
}

/** The subset of a vector index a semantic channel is built from. */
export interface SemanticIndexChoice {
  slug: string;
  modality: string;
  representation: string;
  embeddingSpace?: string | null;
  geometry: { dimension: number };
  expectedModels?: ExpectedModel[];
}

/** One model an index expects vectors from. */
export interface ExpectedModel {
  modelId?: string;
  modelVersion?: string;
  providerId?: string;
}

type ChannelInput = NonNullable<CreateSearchProfileInput['channels']>[number];

/**
 * A semantic channel reading one vector index, addressed by its ROUTE alias.
 *
 * Every system index is fronted by a route whose alias is the index slug, so the
 * slug is the address. The query model comes FROM the index — its first expected
 * model, with that model's provider — never from the author, because a query
 * embedded by any other model ranks confidently and wrongly with no error anywhere.
 * An index declaring no model yields a channel with no `modelId`, which the publish
 * gate reports as unexecutable rather than guessing an encoder.
 */
export function vectorChannelFromIndex(index: SemanticIndexChoice): ChannelInput {
  const model = index.expectedModels?.[0];
  return {
    channelId: `vector-${index.slug}`,
    // A vector hit joins back to the ASSET document it belongs to.
    projection: 'asset',
    kind: 'vector',
    keywordFields: [],
    namespaces: [],
    retrieveDepth: 50,
    routeAlias: index.slug,
    indexId: null,
    embeddingSetId: null,
    modelId: model?.modelId ?? null,
    modelVersion: model?.modelVersion ?? null,
    modelProviderId: model?.providerId ?? null,
    dimensions: index.geometry.dimension,
    modalities: [index.modality],
    representationIds: [index.representation],
  };
}

/**
 * Replace a channel list's vector lanes with the authored set, keeping lexical lanes.
 *
 * Vector lanes go last, in the author's order. The endpoint REPLACES the profile, so
 * whatever this returns is the whole channel set.
 */
export function withVectorChannels(
  channels: NonNullable<CreateSearchProfileInput['channels']>,
  vectorChannels: NonNullable<CreateSearchProfileInput['channels']>
): NonNullable<CreateSearchProfileInput['channels']> {
  return [...channels.filter((channel) => channel.kind !== 'vector'), ...vectorChannels];
}

/**
 * Whether two vector lanes are in different embedding spaces.
 *
 * Fusing them is legal — each is queried with its own model — but their scores are
 * not comparable, so the editor warns rather than refuses.
 */
export function mixesEmbeddingSpaces(spaces: (string | null | undefined)[]): boolean {
  return new Set(spaces.filter(Boolean)).size > 1;
}

/** The channel id the platform uses for the tenant's knowledge-base lane. Fixed so the
 *  editor, the backend's `provider_channel_spec` and any future auto-attach agree. */
export const PROVIDER_CHANNEL_ID = 'knowledge-base';

/** Provider lanes join to the asset projection: a segment names its asset in its key. */
export const PROVIDER_CHANNEL_PROJECTION = 'asset';

/**
 * Add or remove the tenant's knowledge-base channel on a channel list.
 *
 * `enabled` on: the canonical provider channel is present exactly once, pointed at
 * `providerId`, and an existing one is kept (with its author-edited depth and
 * modalities) but re-pointed if the tenant's provider changed. `enabled` off: every
 * provider channel is removed. Every other channel passes through untouched.
 *
 * Pure so the dialog's payload builder can be tested without rendering it.
 */
/** The entity rail's channel id and projection (entity lens, plan E.2). */
export const ENTITY_CHANNEL_ID = 'entity';
export const ENTITY_CHANNEL_PROJECTION = 'entity';

/**
 * Add or remove the entity channel, leaving every other channel untouched.
 *
 * The channel is what makes the entity rail EXIST, and the server derives the profile's
 * available scopes from it — there is no separate flag to disagree with it.
 * A channel created here parses its query under implicit OR, like the seeded one: an entity
 * matches by name, and only some of the reader's words are a name.
 */
export function withEntityChannel(
  channels: NonNullable<CreateSearchProfileInput['channels']>,
  enabled: boolean
): NonNullable<CreateSearchProfileInput['channels']> {
  const others = channels.filter((c) => c.channelId !== ENTITY_CHANNEL_ID);
  if (!enabled) return others;
  const existing = channels.find((c) => c.channelId === ENTITY_CHANNEL_ID);
  return [
    ...others,
    existing ?? {
      channelId: ENTITY_CHANNEL_ID,
      projection: ENTITY_CHANNEL_PROJECTION,
      kind: 'lexical',
      keywordFields: [
        { fieldId: 'entity.name', boost: 3, highlight: true, required: false },
        { fieldId: 'entity.aliases', boost: 2, highlight: false, required: false },
      ],
      namespaces: [],
      retrieveDepth: 100,
      modalities: [],
      representationIds: [],
      syntax: { implicitOperator: 'or' },
    },
  ];
}

export function withProviderChannel(
  channels: NonNullable<CreateSearchProfileInput['channels']>,
  { enabled, providerId }: { enabled: boolean; providerId: string | null }
): NonNullable<CreateSearchProfileInput['channels']> {
  const others = channels.filter((c) => c.kind !== 'provider');
  if (!enabled || !providerId) return others;
  const existing = channels.find((c) => c.kind === 'provider');
  return [
    ...others,
    existing
      ? { ...existing, providerId }
      : {
          channelId: PROVIDER_CHANNEL_ID,
          projection: PROVIDER_CHANNEL_PROJECTION,
          kind: 'provider',
          providerId,
          keywordFields: [],
          namespaces: [],
          retrieveDepth: 50,
          modalities: [],
          representationIds: [],
        },
  ];
}

/** Whether a channel list already retrieves through a provider. */
export function hasProviderChannel(channels: readonly { kind: string }[] | undefined): boolean {
  return (channels ?? []).some((c) => c.kind === 'provider');
}

type ChannelList = NonNullable<CreateSearchProfileInput['channels']>;

/** A lane with a semantic half: a vector index or the tenant's knowledge base. */
function isSemanticChannel(channel: ChannelList[number]): boolean {
  return channel.kind === 'vector' || channel.kind === 'provider';
}

/**
 * The retrieval mode a channel set adds up to — the client twin of the server's
 * `derive_search_mode`. The server refuses `searchMode` as an input, so the editor shows
 * what the channels it is about to send WILL derive to: any semantic lane (vector index
 * or knowledge base) beside a lexical one is `hybrid`, semantic lanes alone are
 * `embedding`, and no semantic lane is `keyword`. The entity rail is lexical.
 */
export function deriveSearchMode(channels: ChannelList): SearchMode {
  const hasSemantic = channels.some(isSemanticChannel);
  const hasLexical = channels.some((channel) => channel.kind === 'lexical');
  if (hasSemantic && hasLexical) return 'hybrid';
  if (hasSemantic) return 'embedding';
  return 'keyword';
}

/**
 * Whether every semantic lane can actually be queried — the client twin of the server's
 * `vector_channels_are_executable`. ALL, not ANY: a profile that can reach two of its
 * three lanes silently returns a subset. A knowledge-base lane needs its provider id; a
 * vector lane needs its route, its query model and its dimension, all of which come
 * from the index it was picked from.
 */
export function semanticLanesExecutable(channels: ChannelList): boolean {
  const semantic = channels.filter(isSemanticChannel);
  if (semantic.length === 0) return false;
  return semantic.every((channel) =>
    channel.kind === 'provider'
      ? Boolean(channel.providerId)
      : Boolean(channel.routeAlias) && Boolean(channel.modelId) && Boolean(channel.dimensions)
  );
}
