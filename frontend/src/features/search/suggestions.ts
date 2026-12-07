/**
 * What the search bar offers below the input, assembled from data already in the cache.
 *
 * Pure functions, no React — so the ranking rules are testable without rendering, the same
 * split `inline-commands.ts` and `sort-options.ts` already use.
 *
 * ## Where the suggestions come from, and why there is *almost* no network call
 *
 * Query auto-completion research is consistent on two points: engagement concentrates in
 * the top three positions, and a completion ranked from the user's OWN recent queries beats
 * a popularity baseline by a wide margin at short prefixes — exactly where blind prediction
 * is weakest. We have no query log to derive popular completions from (that arrives with
 * telemetry), but per-user history already exists server-side and is already fetched by
 * `useSearchHistory` with a 30s `staleTime`.
 *
 * So completions are prefix matches over the user's own history, filtered in memory. That
 * costs **zero requests while typing** and renders inside any perceived-latency budget,
 * which also means the dropdown can never slow down or intercept raw typing — the property
 * that matters most, because most queries are typed straight through and never touch the
 * list.
 *
 * The one exception is `value` rows, behind an inline `@` token: those are corpus contents,
 * tenant-scoped and authorization-filtered, so the client has no copy to match against. They
 * are fetched — debounced and abortable — in `hooks/useValueTokens`, and reach this module as
 * already-resolved sections.
 *
 * ## Ranking
 *
 * Recency first, then frequency. A query run once an hour ago is a better completion than
 * one run five times last month, and the server returns history newest-first so recency is
 * free. Frequency breaks ties, which is what separates a habitual search from a one-off.
 *
 * ## The zero-state has a frequency threshold; completions do not
 *
 * On an empty, focused input the list is pure recall aid, so a single mistyped query must
 * not become a permanent fixture of it — an entry has to have been run more than once, or be
 * recent, to appear. Once the user is typing they have expressed the prefix themselves, so
 * any matching history entry is useful and the threshold would only hide it.
 */

import type { SearchInlineCommand } from './types';
import { matchCommands, parseCommandToken } from './components/inline-commands';

/** How many rows each section may contribute. Positions 1–3 carry the engagement. */
export const SECTION_LIMIT = 5;

/**
 * Hard cap across all sections.
 *
 * Beyond roughly ten rows a suggestion list stops being scannable and starts needing
 * scrolling, which costs more than the extra options are worth.
 */
export const TOTAL_LIMIT = 10;

/** An entry must be this recent to appear in the zero-state on one occurrence alone. */
const RECENT_WINDOW_MS = 7 * 24 * 60 * 60 * 1000;

/** Minimum occurrences for an older query to earn a place in the zero-state. */
const ZERO_STATE_MIN_OCCURRENCES = 2;

/** The kinds of row, which must never look or behave alike. */
export type SuggestionKind =
  | 'recent'
  | 'completion'
  | 'command'
  | 'value'
  | 'facetField'
  | 'entityType'
  | 'entity';

export interface SuggestionRow {
  kind: SuggestionKind;
  /** Stable within a render, for React keys and `aria-activedescendant` ids. */
  id: string;
  /** What the row shows. */
  label: string;
  /** Secondary line, when the row has one (a command's description). */
  description?: string;
  /** Present on `recent` rows: the entry to delete when the row's × is used. */
  historyId?: string;
  /** Present on `command` rows: the command to invoke. */
  command?: SearchInlineCommand;
  /** Present on `value` rows: the field this value belongs to. */
  fieldId?: string;
  /** Present on `entityType` / `entity` rows: the sigil the token is written under. */
  sigil?: '#' | '@';
  /**
   * Present on `entityType` and `entity` rows (the `#` picker). `entityTypeId` alone is a
   * type scope; with `entityId` it names one entity. The picked token is written in the
   * canonical `#type:id` form — the id is what the server filters on — while the row shows
   * the NAME, because nobody recognises a UUID.
   */
  entityTypeId?: string;
  entityId?: string;
  /**
   * Present on `value` rows: the value **as indexed**, which may differ in case from the label.
   *
   * Kept separate from `label` because a filter must carry the corpus term — a `keyword` field
   * treats `MP4` and `mp4` as different terms — while the label is what reads best on screen.
   */
  tokenValue?: string;
}

/** One labelled group in the popup. Sections are visually and semantically distinct. */
export interface SuggestionSection {
  kind: SuggestionKind;
  /**
   * Group heading, for kinds that have more than one section.
   *
   * Only `value` sections use it today: they are grouped by field, so the heading is the field
   * name and is the only thing distinguishing `mp4 (Format)` from `mp4 (Shot type)`.
   */
  label?: string;
  rows: SuggestionRow[];
}

/** The minimum of a history entry this module needs. */
export interface HistoryLike {
  historyId: string;
  query: string;
  executedAt: string;
}

interface AggregatedQuery {
  query: string;
  historyId: string;
  occurrences: number;
  lastExecutedMs: number;
}

/**
 * Collapse history into one row per distinct query, newest-first.
 *
 * Case-insensitive: `Sunset` and `sunset` are one search to a person, and showing both
 * spends two of five slots saying the same thing. The newest entry's casing and `historyId`
 * win — deleting the row the user sees should delete the entry they saw.
 */
export function aggregateHistory(entries: readonly HistoryLike[]): AggregatedQuery[] {
  const byQuery = new Map<string, AggregatedQuery>();
  for (const entry of entries) {
    const trimmed = entry.query.trim();
    if (!trimmed) continue;
    const key = trimmed.toLowerCase();
    const executedMs = Date.parse(entry.executedAt);
    const existing = byQuery.get(key);
    if (!existing) {
      byQuery.set(key, {
        query: trimmed,
        historyId: entry.historyId,
        occurrences: 1,
        // An unparseable timestamp sorts oldest rather than poisoning the comparison with
        // NaN, which would make the sort order depend on array position.
        lastExecutedMs: Number.isNaN(executedMs) ? 0 : executedMs,
      });
      continue;
    }
    existing.occurrences += 1;
    if (!Number.isNaN(executedMs) && executedMs > existing.lastExecutedMs) {
      existing.lastExecutedMs = executedMs;
      existing.query = trimmed;
      existing.historyId = entry.historyId;
    }
  }
  return [...byQuery.values()].sort(
    (a, b) => b.lastExecutedMs - a.lastExecutedMs || b.occurrences - a.occurrences
  );
}

/**
 * Recent searches for an empty, focused input.
 *
 * `now` is injected rather than read from `Date.now()` so the recency window is testable
 * and so a frozen clock in a visual test produces a stable list.
 */
export function recentRows(
  entries: readonly HistoryLike[],
  { now = Date.now(), limit = SECTION_LIMIT }: { now?: number; limit?: number } = {}
): SuggestionRow[] {
  return aggregateHistory(entries)
    .filter(
      (q) =>
        q.occurrences >= ZERO_STATE_MIN_OCCURRENCES || now - q.lastExecutedMs <= RECENT_WINDOW_MS
    )
    .slice(0, limit)
    .map((q) => ({
      kind: 'recent' as const,
      id: `recent-${q.historyId}`,
      label: q.query,
      historyId: q.historyId,
    }));
}

/**
 * Completions for a prefix, from the user's own history.
 *
 * Prefix, not substring: a completion is an offer to finish what is being typed, and a
 * mid-string match does not finish anything — it replaces the input with something the user
 * did not start writing. An exact match is dropped because completing a query to itself
 * offers nothing and would spend a top slot doing it.
 */
export function completionRows(
  entries: readonly HistoryLike[],
  prefix: string,
  { limit = SECTION_LIMIT }: { limit?: number } = {}
): SuggestionRow[] {
  const needle = prefix.trim().toLowerCase();
  if (!needle) return [];
  return aggregateHistory(entries)
    .filter((q) => {
      const candidate = q.query.toLowerCase();
      return candidate.startsWith(needle) && candidate !== needle;
    })
    .slice(0, limit)
    .map((q) => ({
      kind: 'completion' as const,
      id: `completion-${q.historyId}`,
      label: q.query,
    }));
}

/** Slash-command rows for a leading `/token`, from the resolved profile. */
export function commandRows(
  commands: readonly SearchInlineCommand[] | undefined,
  query: string,
  { limit = SECTION_LIMIT }: { limit?: number } = {}
): SuggestionRow[] {
  const token = parseCommandToken(query);
  if (token === null || !commands?.length) return [];
  return matchCommands([...commands], token)
    .slice(0, limit)
    .map((command) => ({
      kind: 'command' as const,
      id: `command-${command.commandId}`,
      label: command.label,
      description: command.description,
      command,
    }));
}

/**
 * Value rows for an active `@` token, one section per field.
 *
 * `fieldLabel` resolves the heading through the caller's label chain (i18n key → server label →
 * humanized id), which is why it is injected rather than read from the group: this module is
 * pure and `t()` is not available here.
 *
 * Sections keep the server's order, which is the profile's own `suggestFieldIds` declaration
 * order. That stability is the point — a picker that reshuffled its groups between keystrokes
 * as fields drop in and out of the matches would make the row under the cursor move.
 */
export function valueRows(
  groups: readonly { fieldId: string; label?: string | null; values: readonly string[] }[],
  {
    fieldLabel,
    limit = SECTION_LIMIT,
  }: { fieldLabel: (fieldId: string, serverLabel?: string | null) => string; limit?: number }
): SuggestionSection[] {
  return groups
    .map((group) => ({
      kind: 'value' as const,
      label: fieldLabel(group.fieldId, group.label),
      rows: group.values.slice(0, limit).map((value) => ({
        kind: 'value' as const,
        // The field id is in the row id: the same value can appear under two fields, and two
        // rows sharing a DOM id would make `aria-activedescendant` point at whichever the
        // browser found first.
        id: `value-${group.fieldId}-${value}`,
        label: value,
        fieldId: group.fieldId,
        tokenValue: value,
      })),
    }))
    .filter((section) => section.rows.length > 0);
}

/**
 * Facet-field rows for a bare `@` token — the profile's filterable fields by friendly name.
 *
 * This is the field-first half of the `@` affordance, and the reason it exists: a bare `@`
 * used to jump straight to VALUE suggestions, which the server only answers for the handful of
 * fields it marks value-suggestible (two, on the shipped profile). So the popup showed a few
 * asset-type values and nothing of the 24 facets the profile actually exposes — the "not
 * connected" symptom. Listing the fields first, from `capabilities.facets`, connects the `@`
 * to the whole profile: the user picks a field by its friendly name, and the control that can
 * filter it (a value list, a range) opens in the filters modal, where the applied selection
 * becomes a chip.
 *
 * Filtered by the typed fragment against BOTH the friendly label and the field id, so `@dur`
 * finds "Video duration" whether the user is thinking in labels or in ids. `fieldLabel` is
 * injected for the same reason `valueRows` injects it: this module is pure and has no `t()`.
 */
export function facetFieldRows(
  facets: readonly { fieldId: string; control?: string }[] | undefined,
  fragment: string,
  { fieldLabel, limit = SECTION_LIMIT }: { fieldLabel: (fieldId: string) => string; limit?: number }
): SuggestionRow[] {
  const needle = fragment.trim().toLowerCase();
  return (facets ?? [])
    .map((facet) => ({ fieldId: facet.fieldId, label: fieldLabel(facet.fieldId) }))
    .filter(
      ({ fieldId, label }) =>
        needle === '' ||
        label.toLowerCase().includes(needle) ||
        fieldId.toLowerCase().includes(needle)
    )
    .slice(0, limit)
    .map(({ fieldId, label }) => ({
      kind: 'facetField' as const,
      id: `facet-field-${fieldId}`,
      label,
      fieldId,
    }));
}

/**
 * The whole popup, in render order, capped.
 *
 * A leading `/` is a command invocation and nothing else: mixing history rows underneath
 * would put two different outcomes — run a search, invoke an action — in one undifferentiated
 * list at the moment the user has been most explicit about which they want.
 *
 * An active `@` token is the same kind of explicit signal, and takes the popup for the same
 * reason: the user is naming a filter value, and offering "recent searches" beneath it would
 * mix "narrow this search" with "run a different one".
 */
export function buildSuggestions({
  query,
  history,
  commands,
  valueSections,
  now,
}: {
  query: string;
  history: readonly HistoryLike[];
  commands?: readonly SearchInlineCommand[];
  /** Sections from {@link valueRows}, when an `@` token is being typed. */
  valueSections?: readonly SuggestionSection[];
  now?: number;
}): SuggestionSection[] {
  const trimmed = query.trim();

  if (valueSections && valueSections.length > 0) {
    // Field rows are exempt from the total cap. The field-first `@` menu is a complete list to
    // pick from (it scrolls), and a field-name match typed as `@slug` is the answer the user
    // is looking for: capping them together let value rows, which render first, push it out.
    //
    // Under `@`, the linked-entity filters (`@person`, `@topic:Politics`) come LAST, after the
    // fields: filtering by a field is the common `@` gesture, and an entity type listed first
    // read as the `#` entity search. They keep their own cap so values cannot crowd them out.
    const isMediaLink = (section: SuggestionSection) =>
      (section.kind === 'entityType' || section.kind === 'entity') &&
      section.rows.some((row) => row.sigil === '@');
    const fields = valueSections.filter((section) => section.kind === 'facetField');
    const mediaLinks = valueSections.filter(isMediaLink);
    const values = valueSections.filter(
      (section) => section.kind !== 'facetField' && !isMediaLink(section)
    );
    return [
      ...capSections(values, TOTAL_LIMIT),
      ...fields,
      ...capSections(mediaLinks, TOTAL_LIMIT),
    ];
  }

  if (parseCommandToken(query) !== null) {
    const rows = commandRows(commands, query);
    return rows.length > 0 ? [{ kind: 'command', rows }] : [];
  }

  const sections: SuggestionSection[] = [];
  if (!trimmed) {
    const rows = recentRows(history, { now });
    if (rows.length > 0) sections.push({ kind: 'recent', rows });
  } else {
    const rows = completionRows(history, trimmed);
    if (rows.length > 0) sections.push({ kind: 'completion', rows });
  }

  return capSections(sections, TOTAL_LIMIT);
}

/** Trim sections in render order until the total fits, dropping empties. */
function capSections(sections: SuggestionSection[], total: number): SuggestionSection[] {
  const capped: SuggestionSection[] = [];
  let remaining = total;
  for (const section of sections) {
    if (remaining <= 0) break;
    const rows = section.rows.slice(0, remaining);
    if (rows.length === 0) continue;
    capped.push({ ...section, rows });
    remaining -= rows.length;
  }
  return capped;
}

/** Flatten to the single index space arrow keys move through, across section boundaries. */
export function flattenSections(sections: readonly SuggestionSection[]): SuggestionRow[] {
  return sections.flatMap((section) => section.rows);
}
