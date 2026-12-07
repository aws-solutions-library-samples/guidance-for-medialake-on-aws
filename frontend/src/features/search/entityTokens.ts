/**
 * Inline entity tokens for the search bar — the sigil decides the side.
 *
 * ```
 * '#topic'              →  Entities scope, only topics
 * '#topic politics'     →  Entities scope, topics ranked by the text "politics"
 * '#topic:Politics'     →  the topic entity named Politics, on the entity rail
 * '@topic'              →  media linked to any topic          (filters.entities.typeIds)
 * '@topic politics'     →  the same, text "politics" searched in the media
 * '@topic:Politics'     →  media linked to the topic Politics (filters.entities.ids)
 * ```
 *
 * `#` is the entity-graph side and never narrows media; `@` is the media side. The same
 * token shape is read under either sigil, so one compiler serves both and the caller names
 * the sigil. An `@` token whose first segment is NOT an entity type is a facet token and
 * belongs to `tokens.ts`; this module leaves it alone (`resolve` returns `null`).
 *
 * Two rules shared with the `@` facet grammar make this safe to type into:
 *
 * - **Tokens compile to ordinary request members.** A `#` token becomes `entity.type` /
 *   a selection on the ENTITY rail; an `@` entity token becomes `filters.entities` for the
 *   media rails, which the PROFILE then applies (`assetCombination`, `linkDepth`) — nothing
 *   token-shaped reaches the server.
 * - **An unresolvable token stays literal text.** `#nonsense` / `@nonsense` are not errors
 *   and do not vanish: they go into `q` verbatim.
 */
import { createTokenGrammar } from '@/shared/tokens/grammar';

export const ENTITY_TOKEN_SIGIL = '#';
/** The media-side sigil, shared with facet value tokens (`tokens.ts`). */
export const MEDIA_TOKEN_SIGIL = '@';
export type EntityTokenSigil = typeof ENTITY_TOKEN_SIGIL | typeof MEDIA_TOKEN_SIGIL;

/** Field ids the entity token compiles to. Bound by the seeded profile (plan E.1). */
export const ENTITY_FIELDS = {
  /** Entity rail: the entity's type. */
  entityType: 'entity.type',
} as const;

const grammarFor = (sigil: EntityTokenSigil) =>
  createTokenGrammar({
    sigil,
    requireSeparator: false,
    maxSegments: 2,
    identRe: /[A-Za-z0-9_.-]/,
  });
const GRAMMARS = {
  [ENTITY_TOKEN_SIGIL]: grammarFor(ENTITY_TOKEN_SIGIL),
  [MEDIA_TOKEN_SIGIL]: grammarFor(MEDIA_TOKEN_SIGIL),
} as const;

export interface EntityTokenParts {
  /** Entity type slug when qualified (`#person:…`) or when the token IS a type (`#person`). */
  type?: string;
  /** Entity id or bare name; absent when the token names only a type. */
  value?: string;
}

export interface RawEntityToken {
  start: number;
  end: number;
  raw: string;
  parts: EntityTokenParts;
}

function assemble(segments: string[], trailingSeparator: boolean): EntityTokenParts {
  // The tokenizer represents `#person:` as two segments, the second empty. That is a type
  // with nothing after it — the `#person` form mid-typing — not a qualified token with an
  // empty value.
  if (segments.length === 2 && segments[1] === '') return { type: segments[0] };
  if (segments.length === 2) return { type: segments[0], value: segments[1] };
  // A single segment is EITHER a type (`#person`) or a bare name (`#jamie`). The resolver
  // decides, because only it knows the tenant's types; here it is carried as `value` and the
  // resolver promotes it to `type` when it matches one.
  if (trailingSeparator) return { type: segments[0] };
  return { value: segments[0] };
}

export function scanEntityTokens(
  text: string,
  sigil: EntityTokenSigil = ENTITY_TOKEN_SIGIL
): RawEntityToken[] {
  return GRAMMARS[sigil]
    .scanTokens(text)
    .map(({ start, end, raw, segments, trailingSeparator }) => ({
      start,
      end,
      raw,
      parts: assemble(segments, trailingSeparator),
    }));
}

export function detectActiveEntityToken(
  text: string,
  cursor: number
): { start: number; end: number; type?: string; fragment: string } | null {
  const active = GRAMMARS[ENTITY_TOKEN_SIGIL].detectActiveToken(text, cursor);
  if (!active) return null;
  return {
    start: active.start,
    end: active.end,
    ...(active.segmentIndex === 1 ? { type: active.precedingSegments[0] } : {}),
    fragment: active.fragment,
  };
}

export function serializeEntityToken(
  parts: EntityTokenParts,
  sigil: EntityTokenSigil = ENTITY_TOKEN_SIGIL
): string {
  if (parts.type && parts.value) {
    return `${sigil}${parts.type}:${quoteIfNeeded(parts.value)}`;
  }
  return `${sigil}${parts.type ?? parts.value ?? ''}`;
}

function quoteIfNeeded(value: string): string {
  return /[\s:"]/.test(value) ? `"${value.replace(/"/g, '\\"')}"` : value;
}

/** What one resolved token means on each rail. */
export interface ResolvedEntityToken {
  /** A specific entity, by id. */
  entityId?: string;
  /** An entity type slug. */
  typeId?: string;
  /** Display label for the chip. */
  label: string;
}

export type EntityTokenResolver = (
  parts: EntityTokenParts,
  sigil: EntityTokenSigil
) => ResolvedEntityToken | null;

export interface CompiledEntityTokens {
  /** The query with resolved tokens removed. */
  query: string;
  /** ENTITY rail filters from `#` tokens: `entity.type`. */
  entityValues: Record<string, string[]>;
  /** Entity ids a `#type:Name` token named — the entity rail SELECTS these. */
  selectedEntityIds: string[];
  /** MEDIA selection from `@` entity tokens: `filters.entities.ids`. */
  mediaEntityIds: string[];
  /** MEDIA selection from `@` entity tokens: `filters.entities.typeIds`. */
  mediaTypeIds: string[];
  /**
   * Every resolved token with the text it was typed as and its sigil, so a chip can remove
   * exactly that token from the query. Order of appearance.
   */
  resolved: {
    raw: string;
    sigil: EntityTokenSigil;
    entityId?: string;
    typeId?: string;
    label: string;
  }[];
  /** Tokens left in the query as literal text. */
  unresolved: string[];
  /** Whether any `#` token (including a lone `#`) is present — the entity side was asked for. */
  hasEntityTokens: boolean;
  /**
   * Whether any `@` token with a type or a value is present — resolved or not. `@` is the
   * MEDIA side's sigil, so the query asks for assets (see `resolveScope`).
   */
  hasMediaTokens: boolean;
  /** A lone `#` with nothing else: the reader asked for the entity view itself. */
  bareEntitySigil: boolean;
}

const EMPTY: CompiledEntityTokens = {
  query: '',
  entityValues: {},
  selectedEntityIds: [],
  mediaEntityIds: [],
  mediaTypeIds: [],
  resolved: [],
  unresolved: [],
  hasEntityTokens: false,
  hasMediaTokens: false,
  bareEntitySigil: false,
};

/**
 * Compile the `#` AND `@` entity tokens of one input.
 *
 * `resolve` answers for both sigils: it knows the tenant's entity types and the names the
 * picker has fed. An `@` token it cannot resolve is NOT unresolved here — it may be a facet
 * token (`@mp4`, `@format:mp4`), which `tokens.ts` compiles at submit — so it is simply left
 * in place. A `#` token it cannot resolve stays literal text, as before.
 */
export function compileEntityTokens({
  text,
  resolve,
}: {
  text: string;
  resolve: EntityTokenResolver;
}): CompiledEntityTokens {
  /*
    A LONE `#` — the whole query is the sigil — means "entities": the reader typed `#`,
    pressed Enter, and wants the entity view with no type narrowing. Handled here because the
    shared grammar is right to treat a lone sigil as ordinary text (a lone `@` in a sentence
    must never become a token); the disagreement belongs to the entity surface.
  */
  if (text.trim() === ENTITY_TOKEN_SIGIL) {
    return { ...EMPTY, hasEntityTokens: true, bareEntitySigil: true };
  }
  const entityValues: Record<string, string[]> = {};
  const selectedEntityIds: string[] = [];
  const mediaEntityIds: string[] = [];
  const mediaTypeIds: string[] = [];
  const resolvedTokens: CompiledEntityTokens['resolved'] = [];
  const unresolved: string[] = [];
  const cuts: { start: number; end: number }[] = [];
  let hasEntityTokens = false;
  let hasMediaTokens = false;
  const pushUnique = (list: string[], value: string) => {
    if (!list.includes(value)) list.push(value);
  };

  for (const sigil of [ENTITY_TOKEN_SIGIL, MEDIA_TOKEN_SIGIL] as const) {
    for (const token of scanEntityTokens(text, sigil)) {
      const entitySide = sigil === ENTITY_TOKEN_SIGIL;
      if (!token.parts.type && !token.parts.value) {
        // `#` mid-typing (`#person:` with nothing after is a type; this is `#` alone inside
        // text). Cut on the entity side; a bare `@` is text and stays.
        if (entitySide) {
          hasEntityTokens = true;
          cuts.push(token);
        }
        continue;
      }
      if (!entitySide) hasMediaTokens = true;
      const resolved = resolve(token.parts, sigil);
      if (!resolved) {
        if (entitySide) {
          hasEntityTokens = true;
          unresolved.push(token.raw);
        }
        continue;
      }
      resolvedTokens.push({
        raw: token.raw,
        sigil,
        entityId: resolved.entityId,
        typeId: resolved.typeId,
        label: resolved.label,
      });
      if (entitySide) {
        hasEntityTokens = true;
        if (resolved.entityId) pushUnique(selectedEntityIds, resolved.entityId);
        else if (resolved.typeId) {
          const list = (entityValues[ENTITY_FIELDS.entityType] ??= []);
          pushUnique(list, resolved.typeId);
        }
      } else if (resolved.entityId) pushUnique(mediaEntityIds, resolved.entityId);
      else if (resolved.typeId) pushUnique(mediaTypeIds, resolved.typeId);
      cuts.push(token);
    }
  }

  let query = text;
  for (const cut of [...cuts].sort((x, y) => y.start - x.start)) {
    query = query.slice(0, cut.start) + query.slice(cut.end);
  }
  query = query.replace(/\s+/g, ' ').trim();

  return {
    query,
    entityValues,
    selectedEntityIds,
    mediaEntityIds,
    mediaTypeIds,
    resolved: resolvedTokens,
    unresolved,
    hasEntityTokens,
    hasMediaTokens,
    bareEntitySigil: false,
  };
}
