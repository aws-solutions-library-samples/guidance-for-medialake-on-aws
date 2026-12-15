import { useState, useCallback, useEffect, useLayoutEffect, useRef, useId, useMemo } from 'react';
import { Search as MagnifyingGlassIcon, SlidersHorizontal } from 'lucide-react';
import { Kbd, Tooltip } from '@/config/design-system';
import {
  SearchFilterChips,
  SearchSuggestionMenu,
  facetLabel,
  facetFieldRows,
  fieldTokenName,
  scanValueTokens,
  useSearchActions,
  useSearchCapabilities,
  useSelectedProfileId,
  useSearchFilters,
  useSearchSuggestions,
  useValueTokens,
  valueRows,
  writeFieldPrefix,
} from '@/features/search';
import { detectActiveEntityToken, serializeEntityToken } from '@/features/search/entityTokens';
import {
  absorbKnownNames,
  entityNameRunAt,
  nameRunEnd,
  entityValueToken,
  entityValueTokenAt,
  splitEntityValueTokens,
  withEntityTokens,
  type EntityValueToken,
} from '@/features/search/entityValueTokens';
import { entityIdForName, entityNameFor } from '@/features/search/entityNames';
import { useEntityTypes } from '@/features/entities/api';
import { hasEntityRail } from '@/features/search/lens';
import { useEntitySuggestions } from '@/features/search/hooks/useEntitySuggestions';
import { useListboxNavigation } from '@/hooks/useListboxNavigation';
import { useGlobalShortcut } from '@/hooks/useGlobalShortcuts';
import type { SearchInputProps } from '@/types';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';

/**
 * The global search bar.
 *
 * A real **combobox**: the input keeps focus, the popup below advertises its active row
 * through `aria-activedescendant`, and arrow keys move through recent searches, completions
 * and slash commands in one index space. It previously mounted a mouse-only slash menu whose
 * every option was hardcoded `aria-selected={false}`, which made the profile's commands
 * unreachable from the keyboard — for an interaction that is keyboard-first by nature.
 *
 * **Typing is never intercepted.** Nothing is active until the user presses ArrowDown, so the
 * first Enter always submits what was typed. Most queries are typed straight through and never
 * touch the list; a popup that hijacked Enter would break the common case to serve the rare one.
 *
 * Suggestions cost no request while typing — see `useSearchSuggestions`.
 *
 * The Semantic switch is NOT a fixed part of this component: it is rendered only when
 * the resolved search profile says so (`semantic.toggleAvailable`), which a profile can
 * only claim in a `hybrid` or `embedding` mode. A keyword profile has no semantic half,
 * so offering the switch there would be a control that changes nothing.
 *
 * When a profile does expose it but the semantic half cannot run yet, the switch stays
 * visible — that is the operator's explicit choice — and says so on hover instead of
 * silently returning keyword results.
 */
export function SearchInput({
  placeholder,
  onSearch,
  className,
  leading,
  committedQuery,
  committedKey,
}: SearchInputProps) {
  const { t } = useI18n(['search', 'common']);
  const [query, setQuery] = useState(committedQuery ?? '');
  /**
   * The draft/committed split.
   *
   * `baseline` is the committed query the box was last synced to; `dirty` is whether the reader
   * has typed since. The box follows the committed query while it is clean, so a refinement
   * that changes the address does not lose its text, and a history replay or browser
   * back/forward (`committedKey`) replaces even a dirty draft, because that IS a different
   * search the reader navigated to.
   */
  const baseline = useRef(committedQuery ?? '');
  const [dirty, setDirty] = useState(false);
  const lastKey = useRef(committedKey);
  // A 503 (no published profile) or a still-loading fetch both resolve to "no toggle",
  // which is the state that cannot mislead.
  // Keyed to the profile in the ADDRESS, not the tenant default. Unkeyed, the switch
  // reported the default profile's contract: a knowledge-base profile that hides the
  // toggle still rendered one, sitting in the OFF position while every search it ran was
  // semantic — the control contradicting the retrieval it was supposed to describe.
  const selectedProfileId = useSelectedProfileId();
  const { data: capabilities } = useSearchCapabilities({
    profileId: selectedProfileId ?? undefined,
  });
  const semanticOffered = capabilities?.semantic?.toggleAvailable ?? false;
  const semanticExecutable = capabilities?.semantic?.executable ?? false;
  /**
   * What the profile runs when nothing has chosen otherwise — including when it hides the
   * switch entirely. A hidden toggle does NOT mean keyword-only: a profile that retrieves
   * through a knowledge base is semantic on every search and offers nothing to toggle.
   */
  const semanticDefaultOn = capabilities?.semantic?.defaultOn ?? false;
  /**
   * The switch reads from the SHARED search filters, not from local state.
   *
   * Local state made the control lie on any entry that did not come from clicking it:
   * open `/search?q=x&semantic=true` (a deep link, a refresh, a shared URL) and the
   * query ran semantic while the switch rendered OFF. The route writes the URL flag
   * into these filters, so sourcing the switch from them keeps what the control SAYS
   * and what the query DID the same value.
   */
  const isSemantic = useSearchFilters().semantic ?? false;
  const { setFilters, setFocusedFacetField, setFiltersModalOpen } = useSearchActions();
  // Still gated on the profile: the flag is remembered across profile changes, so one
  // that hides the toggle must not keep sending something the user cannot see or undo.
  const semanticOn = semanticOffered ? isSemantic : semanticDefaultOn;
  const setIsSemantic = useCallback(
    (next: boolean) => setFilters({ semantic: next }),
    [setFilters]
  );
  /**
   * Flip the switch AND re-run the search on screen.
   *
   * The switch used to change only the stored flag, so on a results page it read "Semantic"
   * over keyword results until the reader pressed Enter again — the control said one thing and
   * the page showed another (seen on a test deployment: "0 assets" under an enabled switch). The committed
   * query is re-run as an `edit`, so scope, filters and sort survive; anything typed but not yet
   * submitted is left in the box, unsent. Off the search route there is nothing to re-run.
   */
  const toggleSemantic = useCallback(() => {
    const next = !isSemantic;
    setIsSemantic(next);
    if (committedQuery !== undefined && committedQuery.trim() !== '') {
      onSearch?.({ query: committedQuery, semantic: next, origin: 'edit' });
    }
  }, [committedQuery, isSemantic, onSearch, setIsSemantic]);
  const [isFocused, setIsFocused] = useState(false);
  const [isPopupOpen, setIsPopupOpen] = useState(false);
  /**
   * Caret index, which is what decides WHICH `@` token the picker is for.
   *
   * Tracked rather than derived from the text: `'@mp4 @mo'` has two tokens and only the caret
   * says which one is being edited. `null` means unknown, which disables token detection
   * instead of guessing at the end of the string — guessing would open the picker on the last
   * token whenever the user clicked into an earlier one.
   */
  const [caret, setCaret] = useState<number | null>(null);

  /**
   * The field whose values stay on offer after one has been chosen, so a filter can take several
   * values without the user re-typing `@`.
   *
   * Cleared by TYPING, which is the signal that the user has moved on from choosing values to
   * writing query text. Holding it in state is what keeps the text itself clean: the alternative,
   * leaving a `@<fieldId>:` prefix in the input, parks the caret inside a token and silently
   * turns the next word typed into a value for this field.
   */
  const [stickyField, setStickyField] = useState<string | null>(null);

  /**
   * Filters the user has DEFINED but not yet searched, shown as chips under the bar.
   *
   * A committed filter leaves the input and becomes a chip, rather than sitting in the box as
   * `@asset.format:mp4` text. The token syntax is an input gesture; once the value is chosen the
   * thing the user has is a filter, and a chip is what a filter looks like everywhere else in
   * this UI — removable, readable, and labelled with the field so `active` cannot be mistaken for
   * some other field's `active`.
   *
   * Cleared by `submit`, which hands these to the search: from then on the SAME filters are drawn
   * from the URL by the results header, so they appear to stay put while moving from "staged" to
   * "applied". Keeping them here afterwards would show every filter twice.
   */
  const [stagedValues, setStagedValues] = useState<Record<string, string[]>>({});

  const stageValue = useCallback((fieldId: string, value: string) => {
    setStagedValues((prev) => {
      const existing = prev[fieldId] ?? [];
      // `MP4` and `mp4` are one filter: the server matches values without regard to case.
      const lower = value.toLowerCase();
      if (existing.some((v) => v.toLowerCase() === lower)) return prev;
      return { ...prev, [fieldId]: [...existing, value] };
    });
  }, []);

  const unstageValue = useCallback((fieldId: string, value: string) => {
    setStagedValues((prev) => {
      const left = (prev[fieldId] ?? []).filter((v) => v !== value);
      const next = { ...prev };
      // The KEY goes when its last value goes, so `Object.keys` stays an honest answer to "is
      // anything staged" — an empty array left behind would read as a filter with no values.
      if (left.length > 0) next[fieldId] = left;
      else delete next[fieldId];
      return next;
    });
  }, []);

  /**
   * Entity VALUE tokens (`#person:Name`, `@topic:Politics`) waiting as chips, like `stagedValues`.
   *
   * Enter in one of these tokens used to search at once with the token left in the box, while
   * Enter in a facet token staged a chip — two gestures that read the same behaving differently.
   * They now share one lifecycle: the token leaves the box as a chip, the next Enter searches, and
   * `submit` puts the tokens back on the query, because `q` is where the results route reads
   * entity tokens from (`compileEntityTokens`).
   */
  const [stagedEntities, setStagedEntities] = useState<
    (EntityValueToken & { entityId?: string })[]
  >([]);
  const stageEntity = useCallback((token: EntityValueToken & { entityId?: string }) => {
    setStagedEntities((prev) => (prev.some((t) => t.raw === token.raw) ? prev : [...prev, token]));
  }, []);
  /** A name the picker has seen, in any spelling of its initials and case. */
  const isKnownName = useCallback((name: string) => entityIdForName(name) !== undefined, []);
  const unstageEntity = useCallback((raw: string) => {
    setStagedEntities((prev) => prev.filter((t) => t.raw !== raw));
  }, []);

  /** Drop a token from the text, leaving the surrounding words spaced as the user had them. */
  //
  // Trimmed at BOTH ends. Trimming only the start left `sunset @format:mp4` as `sunset ` once
  // the token became a chip, which read as the chip having added a space to the query.
  const withoutToken = (text: string, at: { start: number; end: number }) =>
    (text.slice(0, at.start) + text.slice(at.end)).replace(/\s{2,}/g, ' ').trim();
  const inputRef = useRef<HTMLInputElement>(null);
  const listboxId = useId();
  /**
   * A caret position to apply once the committed token has reached the DOM.
   *
   * A ref and a **layout** effect, deliberately not `requestAnimationFrame`. rAF fires after
   * the next paint, which leaves a window in which the user has already typed and the callback
   * then yanks the caret out from under them — their first characters land at the old offset
   * and the query comes out scrambled. That is not hypothetical: it surfaced as an
   * intermittently failing test that got `"unsets"` for `"sunset"`, which is the same bug a
   * fast typist would hit after picking a suggestion. A layout effect runs synchronously after
   * React commits the new value and before paint, so there is no window at all.
   */
  const pendingCaret = useRef<number | null>(null);
  useLayoutEffect(() => {
    const position = pendingCaret.current;
    if (position === null) return;
    pendingCaret.current = null;
    inputRef.current?.setSelectionRange(position, position);
  }, [query]);

  /**
   * The label the UI shows for a facet field — one definition, used by the picker rows, the chips
   * and the token resolver, so the name the user reads is the name that resolves.
   */
  // The server's label for each facet — the binding's logical name — so a tenant-authored
  // facet reads (and is matched from `@`) by the name its author gave it, not its minted id.
  const serverFacetLabels = useMemo(
    () => new Map((capabilities?.facets ?? []).map((f) => [f.fieldId, f.label ?? null])),
    [capabilities?.facets]
  );
  const facetFieldLabel = useCallback(
    (fieldId: string) => facetLabel(fieldId, serverFacetLabels.get(fieldId), t),
    [serverFacetLabels, t]
  );

  /**
   * Inline `@` value filters.
   *
   * This is the one path in the popup that fetches — see `useValueTokens`. It is gated on
   * `capabilities.valueSuggestAvailable`, so a profile that declares no suggestible field
   * shows no affordance rather than an empty menu.
   */
  // The tenant's entity type ids: what makes `@topic` an ENTITY token rather than a facet value
  // the compiler would try to attribute. Fetched only where an entity rail
  // exists; the same query the `#` picker already runs, so it costs no extra request.
  const entityTypes = useEntityTypes({ enabled: hasEntityRail(capabilities) });
  const entityTypeIds = useMemo(
    () => (entityTypes.data ?? []).map((ty) => ty.id),
    [entityTypes.data]
  );

  /**
   * The committed query as the box shows it: words only.
   *
   * Entity value tokens are taken out, the way facet values are (those live in `f` and never
   * reach the box): the results header already shows each as a chip, and showing it twice — as
   * text in the box and as a chip under it — read as two filters. They are kept here and put
   * back on an EDIT, so refining the words does not drop them.
   */
  const committedView = useMemo(
    () => splitEntityValueTokens(committedQuery ?? '', entityTypeIds),
    [committedQuery, entityTypeIds]
  );
  const committedEntityTokens = committedView.tokens;
  useEffect(() => {
    const keyChanged = committedKey !== lastKey.current;
    lastKey.current = committedKey;
    const next = committedView.text;
    if (!keyChanged && (dirty || next === baseline.current)) return;
    baseline.current = next;
    setQuery(next);
    setDirty(false);
    // `dirty` is read, not reacted to: the sync must fire on the COMMITTED side changing.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [committedView.text, committedKey]);
  const {
    active: activeToken,
    groups: valueGroups,
    compile: compileTokens,
  } = useValueTokens({
    query,
    caret,
    capabilities,
    enabled: isPopupOpen,
    stickyField,
    fieldLabel: facetFieldLabel,
    entityTypeIds,
  });

  /**
   * Inline `#` entity tokens (entity lens, plan E.3) — the `@` machinery's sibling.
   *
   * Detected the same way, from the caret; offered only while the profile has an entity
   * rail, so a profile without one shows no `#` affordance rather than an empty menu.
   */
  const activeEntityToken = useMemo(
    () => (caret === null ? null : detectActiveEntityToken(query, caret)),
    [query, caret]
  );
  /**
   * A name with a space, mid-typing: `#person:RT V` with the caret after the `V`.
   *
   * The grammar ends the token at the space, so the picker would close half-way through the
   * name. While the caret sits after an entity token followed only by name words, the picker
   * keeps looking the WHOLE run up as the name; once that finds nothing, the words read as
   * search text again (the run then has no rows and the popup falls back to its other sections).
   */
  const nameRun = useMemo(
    () => (caret === null ? null : entityNameRunAt(query, caret, entityTypeIds)),
    [query, caret, entityTypeIds]
  );
  const hashRun = useMemo(
    () =>
      !activeEntityToken && nameRun?.sigil === '#'
        ? {
            start: nameRun.start,
            end: nameRun.end,
            type: nameRun.typeId,
            fragment: nameRun.fragment,
          }
        : null,
    [activeEntityToken, nameRun]
  );
  const atRun = useMemo(
    () =>
      !activeToken && nameRun?.sigil === '@'
        ? {
            start: nameRun.start,
            end: nameRun.end,
            type: nameRun.typeId,
            fragment: nameRun.fragment,
          }
        : null,
    [activeToken, nameRun]
  );
  const entitySections = useEntitySuggestions({
    active: activeEntityToken ?? hashRun,
    capabilities,
    profileId: selectedProfileId ?? undefined,
    enabled: isPopupOpen,
  });
  /**
   * The `@` side of the same grammar: `@topic` / `@topic:Politics` select
   * media linked to entities. Offered beside the facet values, written under `@`.
   */
  const mediaEntitySections = useEntitySuggestions({
    active: activeToken
      ? {
          start: activeToken.start,
          end: activeToken.end,
          ...(activeToken.field ? { type: activeToken.field } : {}),
          fragment: activeToken.fragment,
        }
      : atRun,
    capabilities,
    profileId: selectedProfileId ?? undefined,
    enabled: isPopupOpen,
    sigil: '@',
  });
  /** The name run is "active" only while the picker still finds entities for it. */
  const runHasRows = (sections: { kind: string; rows: unknown[] }[]) =>
    sections.some((section) => section.kind === 'entity' && section.rows.length > 0);
  const activeHashRun = hashRun && runHasRows(entitySections) ? hashRun : null;
  const activeAtRun = atRun && runHasRows(mediaEntitySections) ? atRun : null;

  /**
   * Values already committed for each field, so the picker never offers one twice.
   *
   * This is what makes multi-select converge: the list shrinks as values are chosen, and the
   * value just picked cannot be picked again. Without it, re-selecting an offered value appended
   * a second identical token — `sunset @asset.status:active @asset.status:active` — reproduced in
   * the browser by highlighting a row with ArrowDown and pressing Enter twice. The compiled
   * FILTER was still correct, because `compileValueTokens` de-duplicates, but the input read as
   * broken.
   *
   * The token AT THE CARET is excluded: while it is being typed or re-picked it is the thing
   * being decided, so counting it would hide the very row the user is reaching for.
   */
  const chosenValues = useMemo(() => {
    const byField = new Map<string, Set<string>>();
    // Staged filters first: a committed value lives in a chip now, not in the text, so scanning
    // the input alone would offer back the value the user just took.
    for (const [fieldId, values] of Object.entries(stagedValues)) {
      byField.set(fieldId, new Set(values));
    }
    // Tokens still in the text as well — a filter can be typed out by hand and left there.
    for (const token of scanValueTokens(query)) {
      const { field, value } = token.parts;
      if (!field || !value) continue;
      if (activeToken && token.start === activeToken.start) continue;
      const bucket = byField.get(field) ?? new Set<string>();
      bucket.add(value);
      byField.set(field, bucket);
    }
    return byField;
  }, [query, activeToken, stagedValues]);

  const withoutChosen = useCallback(
    (sections: ReturnType<typeof valueRows>) =>
      sections
        .map((section) => ({
          ...section,
          rows: section.rows.filter(
            (row) => !chosenValues.get(row.fieldId ?? '')?.has(row.tokenValue ?? row.label)
          ),
        }))
        .filter((section) => section.rows.length > 0),
    [chosenValues]
  );

  const valueSections = useMemo(() => {
    // No active `@` token means no value section at all. This guard is load-bearing: the
    // suggestions query is DISABLED when `activeToken` is null, but react-query still hands
    // back whatever is cached under the current key — and a bare `@` fetches under the very
    // same key (`prefix: ''`, `field: null`). Without this, clearing the `@` and typing an
    // ordinary word rendered the previous bare-`@` response's values, so the popup showed
    // "Asset Type" where recents and completions belong.
    if (!activeToken) {
      // ...UNLESS a value was just committed. `stickyField` is set only by that commit and
      // cleared by the next keystroke, so the values on screen belong to the field the user is
      // still filling in rather than to a stale cache entry.
      return stickyField
        ? withoutChosen(
            valueRows(valueGroups, {
              fieldLabel: (fieldId, label) => facetLabel(fieldId, label, t),
            })
          )
        : [];
    }
    // A bare `@` with nothing typed yet is FIELD-FIRST: show the profile's facet fields by
    // friendly name so the user can pick what to filter on — this is what connects `@` to the
    // whole 24-facet profile rather than the two the server value-suggests.
    if (!activeToken.field && activeToken.fragment.trim() === '') {
      const rows = facetFieldRows(capabilities?.facets, '', {
        fieldLabel: facetFieldLabel,
        // EVERY facet. This is a menu the user is picking FROM, not a ranked completion, and
        // the menu scrolls. A cap of 8 hid every facet after the eighth — which is exactly
        // where a newly added facet lands, so a facet created in the profile editor never
        // appeared under `@`.
        limit: Number.POSITIVE_INFINITY,
      });
      return rows.length > 0 ? [{ kind: 'facetField' as const, rows }] : [];
    }
    const valueSecs = withoutChosen(
      valueRows(valueGroups, {
        fieldLabel: (fieldId, label) => facetLabel(fieldId, label, t),
      })
    );
    // A typed fragment matches FIELD NAMES as well as values, once a field has not been named.
    //
    // Values alone were not enough to reach the profile: the bare `@` menu is capped, so the 16
    // facets below the cap could only be reached by typing — and typing searched values, so
    // `@dur` looked for a value called `dur` and found nothing while "Duration" sat unreachable.
    // Both interpretations of a fragment are legitimate (`@mp` means a value, `@dur` means a
    // field), so both are offered; values stay FIRST because completing a value is the older and
    // more frequent gesture.
    if (!activeToken.field) {
      const fieldRows = facetFieldRows(capabilities?.facets, activeToken.fragment, {
        fieldLabel: facetFieldLabel,
      });
      if (fieldRows.length > 0) {
        return [...valueSecs, { kind: 'facetField' as const, rows: fieldRows }];
      }
    }
    return valueSecs;
  }, [
    activeToken,
    capabilities?.facets,
    facetFieldLabel,
    stickyField,
    valueGroups,
    withoutChosen,
    t,
  ]);

  // Suggestions are fetched only while the popup can be seen: this bar renders on every
  // authenticated page, and history for a user who never focuses it is a wasted request.
  const { sections, rows, unmatchedCommandToken, removeRecent, clearRecent, hasHistory } =
    useSearchSuggestions({
      query,
      commands: capabilities?.inlineCommands,
      // Entity sections FIRST while a `#` token is active: the sigil the user typed decides
      // what they are reaching for, and history completions beneath it are noise.
      // Under `@`, facet fields and values come first — filtering by a field is the common
      // `@` gesture — and the linked-entity filters (`@person`, `@topic:Politics`) after them.
      valueSections:
        (activeEntityToken ?? activeHashRun)
          ? [...entitySections, ...valueSections]
          : [...valueSections, ...mediaEntitySections],
      enabled: isPopupOpen,
    });

  const showPopup = isPopupOpen && (rows.length > 0 || unmatchedCommandToken !== null);
  /** Whether anything is staged, which decides if the column below the pill exists at all. */
  const stagedCount =
    Object.values(stagedValues).reduce((n, values) => n + values.length, 0) + stagedEntities.length;

  /**
   * Run the search, compiling any `@` tokens into facet values first.
   *
   * The tokens are stripped from `q` and travel as `facetValues`, so the URL, the react-query
   * key, the saved-search payload and the filter chips all see one representation of "what is
   * narrowing this". A token nothing resolved stays in `q` verbatim and behaves exactly as it
   * did before this feature existed.
   *
   * **The input is rewritten to the compiled query.** A token is an input gesture that
   * *becomes* a filter, so leaving the raw `@fld-…:mp4` in the box after submitting would put
   * one filter on screen twice — once as text the bar would re-send, once as a chip the user
   * can remove. Removing the chip could then not clear the token, and the next submit would
   * silently reapply it.
   *
   * Staged chips travel the same way and are CLEARED here. They become the applied filters, which
   * the results header draws from the URL — so the chips look like they stay put while moving from
   * staged to applied. Holding them after submitting would render every filter twice.
   *
   * Staged and typed values are merged per field rather than one winning: they are two ways of
   * saying the same kind of thing, and a user who picked `mp4` from the list and typed `mov` meant
   * both.
   */
  const submit = useCallback(
    (text: string, forced?: 'new' | 'edit') => {
      setIsPopupOpen(false);
      setStickyField(null);
      const compiled = compileTokens(text);
      // Entity value tokens leave the box as well, like facet tokens: the box shows the words,
      // the chips show the filters. `typed` holds any the reader typed without staging.
      const typed = splitEntityValueTokens(
        absorbKnownNames(compiled.query, entityTypeIds, isKnownName),
        entityTypeIds
      );
      if (typed.text !== text) {
        setQuery(typed.text);
        setCaret(typed.text.length);
      }
      const merged: Record<string, string[]> = { ...stagedValues };
      for (const [fieldId, values] of Object.entries(compiled.values)) {
        const union = new Set([...(merged[fieldId] ?? []), ...values]);
        merged[fieldId] = [...union];
      }
      setStagedValues({});
      // An EDIT when the box began from a committed query on screen; a fresh search
      // otherwise. Off the search route `committedQuery` is undefined, so typing there is
      // always `new` — a reader on another page is not refining a result set they can see.
      const origin =
        forced ?? (committedQuery !== undefined && baseline.current !== '' ? 'edit' : 'new');
      // An EDIT keeps the entity tokens of the search on screen, exactly as it keeps its facet
      // values (`nextSearchAddress` merges `f` on edit and replaces it on new).
      const carried = origin === 'edit' ? committedEntityTokens : [];
      const sentQuery = withEntityTokens(typed.text, [
        ...carried,
        ...typed.tokens,
        ...stagedEntities,
      ]);
      setStagedEntities([]);
      baseline.current = typed.text;
      setDirty(false);
      onSearch?.({
        query: sentQuery,
        semantic: semanticOn,
        facetValues: Object.keys(merged).length > 0 ? merged : undefined,
        origin,
      });
    },
    [
      committedEntityTokens,
      committedQuery,
      compileTokens,
      entityTypeIds,
      isKnownName,
      onSearch,
      semanticOn,
      stagedEntities,
      stagedValues,
    ]
  );

  /**
   * Commit one row.
   *
   * Three outcomes, which is why they are not one branch:
   *
   * - a **recent search or completion** becomes the query and runs;
   * - a **command** does not run: it names FIELDS, not values, so there is nothing to apply
   *   until the user picks one — it clears the `/token` (which would otherwise be sent as
   *   literal query text) and points the facet panel at the command's first field;
   * - a **value** rewrites the token under the caret and keeps the popup open, because
   *   choosing a filter value is not choosing to search yet. It emits the QUALIFIED form even
   *   when the user typed the bare one, so re-parsing the input later cannot rebind the value
   *   to a different field whose values happen to overlap.
   */
  const commitRow = useCallback(
    (index: number) => {
      const row = rows[index];
      if (!row) return;
      if (row.kind === 'command' && row.command) {
        setQuery('');
        setFocusedFacetField(row.command.fieldIds[0] ?? null);
        submit('');
        return;
      }
      // Entity rows come from either sigil's picker; the token at the caret
      // is the one under THAT sigil.
      const activeForRow =
        row.sigil === '@' ? (activeToken ?? activeAtRun) : (activeEntityToken ?? activeHashRun);
      if (row.kind === 'entityType' && row.entityTypeId && activeForRow) {
        // Picking a TYPE rewrites the token as `<sigil>type:` and stays put, so the popup
        // immediately fills with that type's entities — choosing one is the next thing to
        // do, in the same list, exactly as picking an `@` field does.
        const before = query.slice(0, activeForRow.start);
        const after = query.slice(activeForRow.end);
        const token = `${serializeEntityToken({ type: row.entityTypeId }, row.sigil ?? '#')}:`;
        const next = `${before}${token}${after}`;
        const at = before.length + token.length;
        setQuery(next);
        setCaret(at);
        pendingCaret.current = at;
        return;
      }
      if (row.kind === 'entity' && row.entityId && activeForRow) {
        // A picked entity becomes a CHIP, like a picked facet value: the token leaves the box and
        // the search runs on the next Enter. Searching on the pick meant one gesture searched
        // and its facet twin did not.
        //
        // The chip carries the NAME the reader picked; the route resolves it back to the id
        // through the name cache the picker just fed. Nobody should be shown a UUID in return
        // for choosing "Hugo Lindqvist" from a menu.
        // Picked from a NAME RUN (`#person:Wendt election`): only the words that spell the
        // picked name go; the rest is still search text.
        const run = activeForRow === activeHashRun || activeForRow === activeAtRun ? nameRun : null;
        const span = run
          ? { start: activeForRow.start, end: nameRunEnd(query, run, row.label) }
          : activeForRow;
        const stripped = withoutToken(query, span);
        setQuery(stripped);
        setCaret(stripped.length);
        pendingCaret.current = stripped.length;
        stageEntity({
          ...entityValueToken(
            row.sigil ?? '#',
            row.entityTypeId ?? 'entity',
            row.label || row.entityId
          ),
          entityId: row.entityId,
        });
        setIsPopupOpen(false);
        return;
      }
      if (row.kind === 'facetField' && row.fieldId && activeToken) {
        // A RANGE facet still goes to the modal, and should: its value is a pair of bounds, not
        // a term from a list, so there is nothing to enumerate inline and the server refuses to
        // try. Two number inputs is what that control actually is.
        const control = capabilities?.facets?.find((f) => f.fieldId === row.fieldId)?.control;
        if (control === 'range') {
          const stripped = query.slice(0, activeToken.start) + query.slice(activeToken.end);
          const trimmed = stripped.replace(/\s{2,}/g, ' ').trimEnd();
          setQuery(trimmed);
          setCaret(trimmed.length);
          pendingCaret.current = trimmed.length;
          setIsPopupOpen(false);
          setFocusedFacetField(row.fieldId);
          setFiltersModalOpen(true);
          // Submit, or the gesture does nothing off the results route: this bar is in the global
          // top bar on every authenticated page, but `SearchFilterModal` is rendered BY the
          // results route, because that is where the facets and the URL patchers live. An empty
          // `trimmed` is a browse-all, which is the query whose facets carry buckets anyway.
          submit(trimmed);
          return;
        }
        // Picking a multiselect field REWRITES the token as `@<fieldId>:` and stays put. The
        // caret lands inside the token, so it is still the active one and the popup immediately
        // fills with that field's values — choosing a value is the next thing to do, and it
        // happens in the same list without leaving the keyboard.
        //
        // This used to strip the token, open the modal and SUBMIT for every field, which was the
        // only way to reach a value list back when the server would enumerate values for 2 of
        // this profile's 14 multiselect facets and refused the rest. It searched before the user
        // had finished saying what they wanted, and answered a keystroke with a modal.
        // The FRIENDLY name goes in the box, not the id. The user picked "Asset type" from a menu;
        // `@asset.assetType:` is not a name they recognise, and they have to look at it for as long
        // as it takes to choose a value. `fieldTokenName` keeps the label's wording and case and
        // only replaces what the grammar's identifier position rejects, and `resolveFieldName`
        // normalises both sides identically so it resolves back to this field.
        const next = writeFieldPrefix(query, activeToken, fieldTokenName(row.label));
        setQuery(next.text);
        setCaret(next.caret);
        pendingCaret.current = next.caret;
        return;
      }
      if (row.kind === 'value' && row.fieldId) {
        // The value becomes a CHIP under the bar, not text in the box. With an active token that
        // token is removed — it was the gesture that reached this list, and once the value is
        // chosen the filter is what the user has. With no active token the text is already clean
        // and this is simply another value for the sticky field.
        if (activeToken) {
          const stripped = withoutToken(query, activeToken);
          setQuery(stripped);
          setCaret(stripped.length);
          pendingCaret.current = stripped.length;
        }
        stageValue(row.fieldId, row.tokenValue ?? row.label);
        // Keep the field's list up for ANOTHER value. Multi-select is a second selection, and
        // `stagedValues` collects them under one field.
        //
        // Held in state rather than by leaving a `@<fieldId>:` prefix in the text: the caret would
        // then sit inside a token, and the next word the user typed would silently become a value
        // for this field instead of query text.
        setStickyField(row.fieldId);
        return;
      }
      setQuery(row.label);
      setCaret(row.label.length);
      // A recent search or a completion is a DIFFERENT search the reader picked, not an edit of
      // the one on screen, so it must not inherit that search's filters.
      submit(row.label, 'new');
    },
    [
      activeToken,
      // Read by the `#` type and entity branches. Missing, the callback kept the token from
      // the render it was created in, so a pick could rewrite a stale span of the query.
      activeEntityToken,
      activeAtRun,
      activeHashRun,
      nameRun,
      capabilities?.facets,
      query,
      rows,
      setFocusedFacetField,
      setFiltersModalOpen,
      stageEntity,
      stageValue,
      submit,
    ]
  );

  /**
   * Open the filters, from anywhere this bar is mounted.
   *
   * SUBMITS FIRST, for the same reason the `@` field picker does: this bar lives in the
   * global top bar on every authenticated page, but `SearchFilterModal` is rendered BY the
   * results route, because that is where the facets and the URL patchers are. Setting the
   * store flag alone did nothing visible off that route — and worse, the flag PERSISTED, so
   * the modal sprang open unprompted the next time the user happened to navigate to
   * `/search`. Submitting lands on the route that can honour the request, where the modal
   * opens against real facets.
   *
   * Submitting the CURRENT query, so this never changes what the user searched for. On the
   * results route it re-runs the same search, which react-query serves from cache.
   */
  const openFilters = useCallback(() => {
    setFiltersModalOpen(true);
    submit(query);
  }, [query, setFiltersModalOpen, submit]);

  const {
    activeIndex,
    setActiveIndex,
    onKeyDown: onListboxKeyDown,
    listRef,
  } = useListboxNavigation({
    count: rows.length,
    // Re-filtering must not leave the highlight on a row the user never moved to.
    resetKey: query,
    onCommit: commitRow,
    onDismiss: () => {
      setIsPopupOpen(false);
      // Escape ends the "pick another value" state too. Leaving it set meant reopening the popup
      // came back to a field the user had already walked away from, showing its values where
      // recents and completions belong.
      setStickyField(null);
    },
  });

  /*
    Tab completes a sigil token (`@` filters, `#` entities), the shell gesture.

    Only while a token is being typed at the caret and the popup offers rows for it:
    - ONE candidate left: Tab commits it, exactly as Enter on that row would.
    - SEVERAL: Tab moves the highlight down (Shift+Tab up), wrapping, so the reader walks the
      candidates and commits one with Enter (or Tab once a single row remains after typing).
    Everywhere else Tab keeps its normal meaning (move focus) through the listbox hook.
  */
  const tokenRowIndices = useMemo(
    () =>
      rows.flatMap((row, index) =>
        row.kind === 'value' ||
        row.kind === 'facetField' ||
        row.kind === 'entityType' ||
        row.kind === 'entity'
          ? [index]
          : []
      ),
    [rows]
  );
  const typingToken =
    activeToken !== null ||
    activeEntityToken !== null ||
    activeHashRun !== null ||
    activeAtRun !== null;
  const onInputKeyDown = useCallback(
    (event: React.KeyboardEvent) => {
      if (
        event.key === 'Tab' &&
        !event.altKey &&
        !event.ctrlKey &&
        !event.metaKey &&
        showPopup &&
        typingToken &&
        tokenRowIndices.length > 0
      ) {
        event.preventDefault();
        if (tokenRowIndices.length === 1 && !event.shiftKey) {
          commitRow(tokenRowIndices[0]);
          return;
        }
        const at = tokenRowIndices.indexOf(activeIndex);
        const step = event.shiftKey ? -1 : 1;
        const next =
          at < 0
            ? event.shiftKey
              ? tokenRowIndices.length - 1
              : 0
            : (at + step + tokenRowIndices.length) % tokenRowIndices.length;
        setActiveIndex(tokenRowIndices[next]);
        return;
      }
      onListboxKeyDown(event);
    },
    [
      activeIndex,
      commitRow,
      onListboxKeyDown,
      setActiveIndex,
      showPopup,
      tokenRowIndices,
      typingToken,
    ]
  );

  const resolvedPlaceholder =
    placeholder ??
    (semanticOn ? t('SEARCH_BAR.PLACEHOLDER_SEMANTIC') : t('SEARCH_BAR.PLACEHOLDER_DEFAULT'));

  /**
   * Enter FINISHES THE FILTER FIRST, and only searches once there is no filter in progress.
   *
   * With the caret inside an `@field:value` token, Enter turns that token into a staged CHIP and
   * returns. The search runs on the NEXT Enter, or on the search button. Submitting on the first
   * one meant a half-defined filter went to the server the moment the user finished typing a
   * value, which is the opposite of what typing a filter is for.
   *
   * The token is compiled ON ITS OWN to resolve the typed field name to a field id, because a chip
   * has to name the field it filters. A token that resolves to nothing is NOT staged: it stays in
   * the box and falls through to submit, which is the existing contract for an unrecognised token
   * — it is query text, and inventing a chip for it would claim a filter that does not exist.
   *
   * A token with no value yet (`@format:`, from having just picked a field) also falls through and
   * SUBMITS. It is the natural way to say "that is all the values I wanted", there is nothing to
   * stage, and `compileValueTokens` cuts it rather than sending it as query text.
   */
  const handleSubmit = useCallback(
    (e: React.FormEvent) => {
      e.preventDefault();
      // An entity value token (`#person:Name`, `@topic:Politics`) is finished the same way a
      // facet token is: it becomes a chip and the search waits for the next Enter.
      // A name with spaces typed after the token: the longest run of words that is a KNOWN
      // name joins it (`#person:RT Kessler election` → the R.T. Kessler chip and `election`).
      const at = caret ?? query.length;
      const run = entityNameRunAt(query, at, entityTypeIds);
      if (run) {
        const absorbed = absorbKnownNames(query.slice(0, at), entityTypeIds, isKnownName);
        const token = entityValueTokenAt(absorbed, run.start + 1, entityTypeIds);
        if (token && absorbed !== query.slice(0, at)) {
          const id = entityIdForName(token.value);
          stageEntity({
            ...entityValueToken(
              token.sigil,
              token.typeId,
              (id && entityNameFor(id)) || token.value
            ),
            entityId: id,
          });
          const stripped = withoutToken(absorbed + query.slice(at), token);
          setQuery(stripped);
          setCaret(stripped.length);
          pendingCaret.current = stripped.length;
          return;
        }
      }
      const entityToken = entityValueTokenAt(query, at, entityTypeIds);
      if (entityToken) {
        stageEntity({ ...entityToken, entityId: entityIdForName(entityToken.value) });
        const stripped = withoutToken(query, entityToken);
        setQuery(stripped);
        setCaret(stripped.length);
        pendingCaret.current = stripped.length;
        return;
      }
      if (activeToken?.field && activeToken.fragment.trim() !== '') {
        const raw = query.slice(activeToken.start, activeToken.end);
        const compiled = compileTokens(raw);
        const staged = Object.entries(compiled.values);
        if (staged.length > 0) {
          for (const [fieldId, values] of staged) {
            for (const value of values) stageValue(fieldId, value);
          }
          const stripped = withoutToken(query, activeToken);
          setQuery(stripped);
          setCaret(stripped.length);
          pendingCaret.current = stripped.length;
          return;
        }
      }
      submit(query);
    },
    [
      activeToken,
      caret,
      compileTokens,
      entityTypeIds,
      isKnownName,
      query,
      stageEntity,
      stageValue,
      submit,
    ]
  );

  // `/` focuses the search bar — the widely-understood convention, and now the ONLY thing this
  // component claims globally. It used to listen for `⌘K` on `window` and focus the input,
  // while `useCommandPalette` listened for the same chord and toggled the palette: both ran,
  // and which one the user perceived depended on effect order. `⌘K` is the palette; `/` is the
  // bar.
  //
  // `allowInInput` stays off, so `/` typed inside any text field — including this one, where it
  // opens the slash-command menu — inserts a character instead of being swallowed.
  useGlobalShortcut({
    key: '/',
    description: 'Focus the search bar',
    handler: () => inputRef.current?.focus(),
  });

  return (
    <>
      <form onSubmit={handleSubmit} className={clsx('relative w-full max-w-2xl', className)}>
        {/* Unified pill container */}
        <div
          className={clsx(
            'flex items-center h-11 rounded-full transition-all duration-300',
            'bg-[var(--surface-bg)] surface-backdrop surface-noise',
            'border shadow-lg hover:shadow-xl',
            // The input drops its own outline, so the pill carries the focus indicator
            // (WCAG 2.4.7). A text input matches :focus-visible on any focus, so tracking
            // focus here is the same signal, and the ring matches the primitives'.
            isFocused
              ? 'border-[var(--color-primary)]/50 ring-2 ring-[var(--color-primary)]'
              : 'border-[var(--surface-border)]'
          )}
        >
          {/* An Asset / Clip pill used to sit here, shown only while semantic was on.
              It was removed rather than wired up: its selection lived in local state,
              was dropped by the caller, and never reached the request — so it changed
              neither what was searched nor what was rendered.

              Choosing between whole assets and moments IS available, in two places
              that work: the profile decides which kinds are searched at all, and the
              facet panel filters the returned kinds server-side, which keeps the
              counts and the pagination consistent with the filter. A client-side pill
              could not: hiding one kind after the fact would leave a page showing
              nothing while later pages still held matches. */}

          {/* Leading control — the search scope pill. Inside the pill so the bar reads as one
              composed control with a decision at each end (scope here, profile at the right). */}
          {leading && (
            <div className="flex shrink-0 items-center pl-1.5" data-testid="search-leading">
              {leading({ query })}
            </div>
          )}

          {/* Text input */}
          <div className="relative flex-1 min-w-0">
            <input
              ref={inputRef}
              type="text"
              id="search-input"
              name="search"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setDirty(true);
                // Emptying the box ends the edit: whatever is typed next is a new search, not a
                // refinement of the one the reader just erased.
                if (e.target.value.trim() === '') baseline.current = '';
                setCaret(e.target.selectionStart);
                setIsPopupOpen(true);
                // Typing ends the "pick another value" state: whatever is being typed is query
                // text or a new token, and either way it decides what the popup shows.
                setStickyField(null);
              }}
              /**
               * Caret moves that are not edits — arrow keys, clicks, Home/End — change which
               * `@` token the picker is for, so they have to be observed too. `onSelect` is the
               * event inputs fire for any selection change, caret included.
               */
              onSelect={(e) => setCaret((e.target as HTMLInputElement).selectionStart)}
              onKeyDown={onInputKeyDown}
              onFocus={(e) => {
                setIsFocused(true);
                setCaret(e.target.selectionStart);
                setIsPopupOpen(true);
              }}
              onBlur={() => {
                setIsFocused(false);
                setIsPopupOpen(false);
                // Same reason as the Escape path: clicking away ends the value-picking
                // interaction, so the next focus should open on recents, not on the values of a
                // field abandoned some time ago.
                setStickyField(null);
              }}
              placeholder={resolvedPlaceholder}
              autoComplete="off"
              /* Combobox, not a bare text input: focus stays here and the active row is
                 named by `aria-activedescendant`, which is the only way a screen reader
                 can follow arrow keys through a popup it does not have focus in. */
              role="combobox"
              aria-expanded={showPopup}
              aria-controls={listboxId}
              aria-autocomplete="list"
              aria-activedescendant={
                showPopup && activeIndex >= 0 ? `${listboxId}-o-${activeIndex}` : undefined
              }
              className={clsx(
                'w-full h-full bg-transparent border-none',
                'text-[0.95rem] text-[var(--color-text)] placeholder:text-[var(--color-text-secondary)]',
                'focus-visible:outline-none',
                semanticOn || leading ? 'pl-2' : 'pl-5',
                'pr-2 py-2',
                // The `/` hint below sits over the input's right edge; reserve its width
                // while it shows, or a narrow bar runs the placeholder under it.
                !query && !isFocused && 'sm:pr-9'
              )}
              aria-label={t('common:ACTIONS.SEARCH')}
            />
            {/* ⌘K hint — shown when input is empty and not focused */}
            {!query && !isFocused && (
              <div className="absolute right-2 top-1/2 -translate-y-1/2 pointer-events-none hidden sm:block">
                {/* Hidden on phones: no keyboard shortcut there, and the field needs the width.
                    `/`, not `⌘K`: this hint used to advertise the chord that opens the
                    command PALETTE, which is a different surface. Showing it here told the
                    user the wrong key for the control they were looking at. */}
                <Kbd keys={['/']} className="opacity-50" />
              </div>
            )}
          </div>

          {/* Right-side controls */}
          <div className="flex items-center gap-1 pr-1.5 shrink-0">
            {/* Semantic toggle — rendered only when the profile offers it */}
            {semanticOffered && (
              <>
                <Tooltip
                  content={
                    semanticExecutable
                      ? t('SEARCH_BAR.SEMANTIC_HINT')
                      : t('SEARCH_BAR.SEMANTIC_UNAVAILABLE')
                  }
                >
                  <button
                    type="button"
                    role="switch"
                    aria-checked={semanticOn}
                    onClick={toggleSemantic}
                    className={clsx(
                      'inline-flex items-center gap-1.5 cursor-pointer',
                      'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-1',
                      'rounded-full'
                    )}
                  >
                    {/* Visually hidden on phones (it still names the switch) so the
                        query field keeps usable width in the collapsed top bar. */}
                    <span className="sr-only sm:not-sr-only text-[11.5px] text-[var(--color-text)] whitespace-nowrap">
                      {t('SEARCH_BAR.SEMANTIC')}
                    </span>
                    <span
                      className={clsx(
                        'relative inline-flex h-[18px] w-[32px] shrink-0 rounded-full border transition-colors duration-200',
                        semanticOn
                          ? 'bg-[var(--color-primary)] border-[var(--color-primary)]'
                          : 'bg-[var(--surface-raised-bg)] border-[var(--surface-raised-border)]'
                      )}
                    >
                      <span
                        className={clsx(
                          // Knob color follows the track state so it stays visible
                          // in every theme — hardcoded white vanished on light
                          // themes / light-primary fills.
                          'inline-block h-[14px] w-[14px] rounded-full shadow-sm transition-transform duration-200',
                          'absolute top-[1px]',
                          semanticOn
                            ? 'translate-x-[15px] bg-[var(--color-text-on-primary)]'
                            : 'translate-x-[1px] bg-[var(--color-text-secondary)]'
                        )}
                      />
                    </span>
                  </button>
                </Tooltip>

                {/* Vertical divider */}
                <div className="w-px h-5 bg-[var(--surface-border)] mx-1 shrink-0" />
              </>
            )}

            {/* Filter button */}
            <Tooltip content={t('SEARCH_BAR.OPEN_FILTERS')}>
              <button
                type="button"
                onClick={openFilters}
                className={clsx(
                  'p-1.5 rounded-lg transition-all duration-200',
                  'text-[var(--color-text-secondary)] hover:text-[var(--color-text)]',
                  'hover:bg-[var(--surface-bg-hover)]',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-1'
                )}
                aria-label={t('SEARCH_BAR.OPEN_FILTERS')}
              >
                <SlidersHorizontal className="w-4 h-4" />
              </button>
            </Tooltip>

            {/* Search / submit button — keeps current ghost style */}
            <button
              type="submit"
              className={clsx(
                'p-2 rounded-lg transition-all duration-300 cursor-pointer',
                'opacity-70 hover:opacity-100 hover:scale-110',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-1'
              )}
              aria-label={t('common:ACTIONS.SEARCH')}
            >
              <MagnifyingGlassIcon
                className={clsx(
                  'w-5 h-5 transition-all duration-300',
                  'text-[var(--color-text-secondary)] hover:text-[var(--color-primary)]',
                  'hover:drop-shadow-[0_0_8px_var(--color-primary)]/50'
                )}
              />
            </button>
          </div>
        </div>
        {/* Everything that hangs BELOW the pill lives in one absolutely-positioned column.
            Absolute, not in flow: this bar sits in a fixed top bar, so an in-flow row grew the
            pill's box — which both pushed the suggestion popup down by its height and left the
            chips sitting over the page with no surface under them, reading as text floating on the
            results. */}
        {(showPopup || stagedCount > 0) && (
          <div className="absolute left-0 right-0 top-full z-20">
            {/* Staged filters, directly under the bar, in the same chip form the applied ones
                take. On the same elevated surface as the popup so the two read as one stack
                belonging to the bar rather than as content of the page behind it. */}
            <SearchFilterChips
              className="surface-elevated-backdrop surface-noise mt-2 rounded-xl border border-[var(--surface-border)] bg-[var(--surface-bg)] px-3 py-2 shadow-xl"
              testId="search-staged-filter-chips"
              ariaLabel={t('FILTERS.STAGED')}
              caption={t('FILTERS.STAGED')}
              facetValues={stagedValues}
              onRemoveValue={unstageValue}
              entities={stagedEntities.map((token) => ({
                raw: token.raw,
                entityId: token.entityId,
                label: token.value,
              }))}
              onRemoveEntity={unstageEntity}
              onClearAll={() => {
                setStagedValues({});
                setStagedEntities([]);
              }}
              // Never populated here: a range value is a pair of bounds, and picking a range facet
              // from `@` goes to the filters modal rather than staging anything.
              facetRanges={{}}
              onRemoveRange={() => {}}
            />
            {showPopup && (
              <div id={listboxId} role="listbox" aria-label={t('SUGGESTIONS.LABEL')}>
                <SearchSuggestionMenu
                  sections={sections}
                  activeIndex={activeIndex}
                  idPrefix={listboxId}
                  listRef={listRef}
                  onSelect={(row) => commitRow(rows.indexOf(row))}
                  onHover={setActiveIndex}
                  onRemoveRecent={removeRecent}
                  onClearRecent={hasHistory ? clearRecent : undefined}
                  unmatchedCommandToken={unmatchedCommandToken}
                />
              </div>
            )}
          </div>
        )}
      </form>
    </>
  );
}
