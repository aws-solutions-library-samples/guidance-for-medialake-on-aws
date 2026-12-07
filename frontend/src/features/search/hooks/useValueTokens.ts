/**
 * The data plane behind inline `@` value tokens.
 *
 * Owns three things the search bar needs and should not itself know how to do:
 *
 * 1. **Which token is being typed** — derived from the input text and caret.
 * 2. **What to suggest for it** — `POST /search/suggestions`, debounced and abortable.
 * 3. **How to compile the input** — a resolver that turns typed tokens into `filters.values`.
 *
 * ## Suggestions are fetched, unlike every other row in that popup
 *
 * `useSearchSuggestions` deliberately issues no request while typing: recents and completions
 * come from history already in the cache. Values cannot — they are corpus contents, tenant-
 * scoped and authorization-filtered, and the client has no copy of them. So this is the one
 * fetching path in the popup, and it carries the mitigations that implies: a debounce from
 * deployment config, an `AbortSignal` so an abandoned keystroke's aggregation is cancelled, and
 * a query key that makes two users' prefixes distinct cache entries.
 *
 * It is affordable because the broad form is **one** round trip for every suggestible field
 * (item 10b), not one per field.
 *
 * ## The resolver reads the cache, so submitting costs nothing
 *
 * A bare `@mp4` has to be attributed to a field before it can become a filter, and the
 * evidence for that attribution is the response the picker just rendered. So the resolver
 * closes over the groups already fetched rather than issuing a lookup at submit time. A token
 * that nothing in the cache explains stays literal text — which is also what happens when the
 * user types a token and submits before the debounce elapses, and is the right outcome there
 * too: the alternative would be an async submit path whose result depends on network timing.
 *
 * ## Gated on the contract, not on probing
 *
 * `capabilities.valueSuggestAvailable` says whether the broad form will return anything at all.
 * A profile that declares no suggestible fields gets no request and no affordance, rather than
 * an empty popup that reads as loading.
 */

import { useCallback, useMemo } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import {
  fetchValueSuggestions,
  valueSuggestionKeys,
  type ValueSuggestionGroup,
  type ValueSuggestions,
} from '../api/valueSuggestions';
import {
  compileValueTokens,
  detectActiveValueToken,
  resolveBareValue,
  resolveFieldName,
  type ActiveValueToken,
  type CompiledTokens,
  type ValueTokenParts,
} from '../tokens';
import type { SearchCapabilities } from '../types';

/** Values per field to request. Ten per group keeps the popup scannable when several match. */
const SUGGEST_LIMIT = 10;

export interface UseValueTokensArgs {
  /** Current input text, untrimmed. */
  query: string;
  /** Caret index. `null` when unknown, which disables detection rather than guessing. */
  caret: number | null;
  /** Resolved capabilities, for the availability gate and the profile id. */
  capabilities?: SearchCapabilities;
  /** Fetch only while the popup can be seen. */
  enabled: boolean;
  /**
   * Keep offering values for this field while no token is active.
   *
   * Set by the caller straight after a value is committed, so a second value for the same field
   * is one keystroke away, and cleared as soon as the user types — at which point they are
   * writing query text, not choosing filters.
   */
  stickyField?: string | null;
  /**
   * The label the UI shows for a field, used to resolve a token that names a field BY LABEL.
   *
   * Without it the only labels known are those a suggestion response happened to carry, which for
   * most facets is none — so the friendly form the picker writes (`@Asset-type:`) resolved to
   * nothing and the filter silently did not apply. The caller owns this because the displayed label
   * comes from i18n, which is not this hook's concern.
   */
  fieldLabel?: (fieldId: string) => string;
  /**
   * Entity type ids the tenant defines. An `@` token whose field — or whose
   * bare value — is one of them is an ENTITY token, not a facet value, and is left in the text
   * for the results route to compile into `filters.entities`.
   */
  entityTypeIds?: readonly string[];
}

/**
 * What the search bar needs, and deliberately nothing more.
 *
 * There is **no `isLoading`** and **no `available`**, though both are known inside the hook.
 * Neither has a consumer, and a returned value with no consumer is a promise the next reader
 * will assume is kept: `available` in particular reads as "the gate", when the real gate is the
 * `enabled` on the query below.
 *
 * `isLoading` is unnecessary rather than merely unused. The popup only renders when there are
 * rows, so an outstanding fetch shows nothing at all — never an empty box that reads as loading,
 * which is the failure the `/`-command "no match" message exists to avoid. Adding a "searching…"
 * affordance would be a deliberate change, and it would have to argue against the rule that this
 * dropdown must never make typing feel slower.
 */
export interface UseValueTokensResult {
  /** The token at the caret, or `null`. Drives whether the value section renders. */
  active: ActiveValueToken | null;
  /** Suggestions for the active token, grouped by field in profile declaration order. */
  groups: ValueSuggestionGroup[];
  /** Compile the input into `{ query, values }`, leaving unresolvable tokens literal. */
  compile: (text: string) => CompiledTokens;
}

export function useValueTokens({
  query,
  caret,
  capabilities,
  enabled,
  stickyField = null,
  fieldLabel,
  entityTypeIds,
}: UseValueTokensArgs): UseValueTokensResult {
  // Values can be enumerated for a `suggest_field_ids` entry OR for any non-range facet: the
  // server answers a NAMED field from either, resolving through the field's FACET binding when
  // it has no SUGGEST one. Gating on `valueSuggestAvailable` alone understated the affordance,
  // because that flag only reports whether the profile declared any `suggest_field_ids` — the
  // budget for the fan-out form, which is 2 fields here against 14 suggestible facets.
  //
  // Range facets are excluded on both sides: their values are bounds rather than a term list,
  // so the server refuses them and offering one in the picker would only produce an error.
  const suggestibleFacetIds = useMemo(
    () =>
      (capabilities?.facets ?? [])
        .filter((facet) => facet.control !== 'range')
        .map((facet) => facet.fieldId),
    [capabilities?.facets]
  );
  const available =
    (capabilities?.valueSuggestAvailable ?? false) || suggestibleFacetIds.length > 0;
  const profileId = capabilities?.profile?.profileId;
  const queryClient = useQueryClient();

  const active = useMemo(
    () => (caret === null ? null : detectActiveValueToken(query, caret)),
    [query, caret]
  );

  // Debounce the FRAGMENT, not the whole input: moving the caret between two tokens changes
  // which values are wanted immediately, and re-paying the debounce for a prefix already
  // fetched would make the popup feel slower than the typing that produced it.
  const fragment = active?.fragment ?? '';
  const debouncedFragment = useDebouncedValue(fragment);

  // The typed field name, NOT debounced: it only changes on a deliberate `:`, and the values
  // for a freshly named field are wanted at once.
  //
  // With NO active token the sticky field takes over: it is set when a value is committed, so the
  // list stays on that field for a second selection. That is how multi-select works here without
  // leaving a `@<fieldId>:` prefix in the text, which would put the caret inside a token and turn
  // the user's next typed word into a value for this field.
  const field = active ? active.field : (stickyField ?? undefined);

  /**
   * Field id / label pairs a typed field name can be matched against.
   *
   * Read from the react-query cache, and read **outside render** — both callers below are a
   * `queryFn` and an event handler. That placement is what dissolves an ordering knot: the
   * labels come from suggestion responses, so a render-time memo would need those responses as
   * a freshness signal, and the query that produces them needs the resolved field id to build
   * its key.
   *
   * The cache is also why the qualified form is typeable at all. `@Format:` can only resolve
   * `Format` if the client knows that label, and the only thing that carries labels is a
   * suggestion response — which a qualified token would otherwise skip. Capabilities
   * advertises `suggestFieldIds` but not their labels.
   *
   * Reading **labels** across cache entries is safe in a way reading **values** would not be,
   * and the asymmetry is the point: a field's label is stable, whereas a value→field
   * attribution is prefix-dependent, so a value from a stale entry could attribute a filter to
   * a field the user can no longer see it under. Values therefore come from the CURRENT
   * response only.
   */
  const readNaming = useCallback(() => {
    const labels: Record<string, string> = {};
    for (const [, data] of queryClient.getQueriesData<ValueSuggestions>({
      queryKey: valueSuggestionKeys.all,
    })) {
      for (const group of data?.groups ?? []) {
        const label = group.label?.trim();
        if (label) labels[group.fieldId] = label;
      }
    }
    return namingFrom(capabilities, labels, fieldLabel);
  }, [capabilities, queryClient, fieldLabel]);

  const suggestions = useQuery({
    // Keyed on the field name **as typed**, not on the resolved id: resolution happens in the
    // fetcher, and a key that depended on it would be back inside the ordering knot.
    queryKey: valueSuggestionKeys.list({
      prefix: debouncedFragment,
      field: field ?? null,
      profileId,
    }),
    queryFn: async ({ signal }) => {
      const fieldId = field ? (resolveFieldName(field, readNaming()) ?? undefined) : undefined;
      // A qualified token naming a field that does not resolve returns nothing rather than
      // falling back to the broad form — answering a narrow question with every field's values
      // would read as the bogus field having matched everything. No request is issued.
      if (field && !fieldId) return { groups: [] };
      return fetchValueSuggestions({
        prefix: debouncedFragment,
        fieldId,
        profileId,
        limit: SUGGEST_LIMIT,
        signal,
      });
    },
    enabled: enabled && available && (active !== null || stickyField != null),
    // Corpus values change on ingest, not on keystroke. A short window makes backspacing
    // through a prefix instant while keeping the list honest within a session.
    staleTime: 30_000,
  });

  const groups = useMemo(() => suggestions.data?.groups ?? [], [suggestions.data]);

  /**
   * Compile the input into a query plus filters.
   *
   * A qualified token resolves through the label cache; a bare one resolves against the
   * CURRENT response's groups, so submitting costs no request — the evidence is what the picker
   * just rendered. A token typed and submitted before the debounce elapsed resolves to nothing
   * and stays literal text, which is the right outcome: the alternative is an async submit path
   * whose result depends on network timing.
   */
  const entityTypesKey = (entityTypeIds ?? []).join(',');
  const compile = useCallback(
    (text: string) => {
      // Lower-cased: `@Topic:Politics` is the same entity token as `@topic:Politics`. Read
      // case-sensitively, the capitalised form fell through to the facet resolver, matched no
      // field, and was searched as literal text.
      const entityTypes = new Set(entityTypesKey ? entityTypesKey.toLowerCase().split(',') : []);
      return compileValueTokens({
        text,
        // `@topic` / `@topic:Politics` — a type the tenant defines — is an entity selection
        // for the results route, not a facet value. A type-named field always wins over a
        // facet that happens to share the label, because the type is what the picker showed.
        isEntityToken: (parts) => entityTypes.has((parts.field ?? parts.value).toLowerCase()),
        resolve: (parts: ValueTokenParts) => {
          if (parts.field) {
            const resolved = resolveFieldName(parts.field, readNaming());
            if (!resolved) return null;
            // The value AS INDEXED when the picker has it, whatever case it was typed in: a
            // typed `MP4` becomes the corpus's `mp4`, so the chip reads like the facet's own
            // value. A value the picker has not seen is kept as typed; the server matches it
            // without regard to case.
            const lower = parts.value.toLowerCase();
            const known = groups
              .find((group) => group.fieldId === resolved)
              ?.values.find((candidate) => candidate.toLowerCase() === lower);
            return { fieldId: resolved, value: known ?? parts.value };
          }
          return resolveBareValue(parts.value, groups);
        },
      });
    },
    [readNaming, groups, entityTypesKey]
  );

  return { active, groups, compile };
}

/**
 * The field id / label pairs a typed field name can match against.
 *
 * Ids come from the profile's `suggestFieldIds` AND its non-range facets — together the
 * authoritative list of what may be named, now that the server answers a named facet from its
 * FACET binding. Listing only `suggestFieldIds` here made the picker write tokens it could not
 * then resolve: choosing "Format" put `@asset.format:mp4` in the box and compilation dropped it
 * as unresolved, so the filter silently did not apply.
 *
 * Labels come from those seen in this session. A field with no known label is still matchable by
 * its exact id, which is the form the picker itself writes.
 */
function namingFrom(
  capabilities: SearchCapabilities | undefined,
  fieldLabels: Record<string, string>,
  displayLabel?: (fieldId: string) => string
): { fieldId: string; label?: string | null }[] {
  const ids = [
    ...(capabilities?.suggestFieldIds ?? []),
    ...(capabilities?.facets ?? [])
      .filter((facet) => facet.control !== 'range')
      .map((facet) => facet.fieldId),
  ].filter((fieldId, at, all) => all.indexOf(fieldId) === at);
  const known: { fieldId: string; label?: string | null }[] = [];
  for (const fieldId of ids) {
    // BOTH names are registered when they differ, each pointing at the same field. The server's
    // label is what a suggestion response taught us; the displayed label is what the menu showed
    // and therefore what the user believes the field is called. Either should resolve, and since
    // both map to one id there is no ambiguity to arbitrate.
    const seen = fieldLabels[fieldId];
    const shown = displayLabel?.(fieldId);
    known.push({ fieldId, label: seen ?? shown ?? null });
    if (seen && shown && shown !== seen) known.push({ fieldId, label: shown });
  }
  // A label known for a field on neither list should not happen, but keeping it costs nothing
  // and dropping it would make a suggestion the user can see unusable as a qualified token.
  for (const [fieldId, label] of Object.entries(fieldLabels)) {
    if (!ids.includes(fieldId)) known.push({ fieldId, label });
  }
  return known;
}
