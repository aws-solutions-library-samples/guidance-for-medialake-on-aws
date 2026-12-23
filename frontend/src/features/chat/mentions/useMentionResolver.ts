/**
 * Live mention value autocomplete + client-side resolution.
 *
 * After `#{type}:{key}:` the composer resolves values as the user types by
 * calling the resolver named in the contract's per-type `resolver` field
 * (`{ service, endpointTemplate }`) through the shared ky client. There is **no
 * hardcoded routing**: the request path is built from the template string
 * (see {@link buildResolverPath}), with `{type}`/`{value}` filled from the
 * mention.
 *
 * **Division of labor (the honesty guarantee).** The resolver
 * endpoint template is *candidate retrieval only*: it does free-text matching
 * (`entities?type={type}&q={value}`, `search?q={value}`) and returns a
 * potentially fuzzy, unfiltered result set. It never carries a
 * `{key}={value}` query param — the consumer endpoints do not accept one. The
 * matched key's precision is instead enforced **client-side** here:
 * - live suggestions ({@link toSuggestions}) keep only items whose matched-key
 *   field value *starts with* the typed fragment, so a fuzzy candidate set
 *   still renders a relevant list;
 * - one-shot resolution ({@link resolveMention}) commits ONLY on a
 *   case-insensitive *exact* match of the matched key's field value — never a
 *   silent first-hit guess. No exact match → `null` → degrade-to-text.
 *
 * Behavior:
 * - Debounced (~250ms) so keystrokes don't spam the resolver.
 * - Bounded: only `searchable=true` keys are ever autocompleted
 *   (the caller passes `enabled` accordingly); production-aliased data is
 *   served by the resolver endpoints themselves — no client-side data filtering
 *   assumptions.
 * - Fails gracefully: a resolver error yields no suggestions and never throws
 *   into the composer (the token simply stays pending-validation).
 *
 * Suggestion extraction is driven by the contract's `displayField` and the
 * intrinsic `id` key — no other field names are hardcoded. The resolver
 * response is read defensively across the common envelope shapes
 * (`{data:{items}}`, `{items}`, bare array).
 */

import { useEffect, useMemo, useState } from 'react';
import { api } from '@/shared/api';
import { logger } from '@/utils/logger';
import { buildResolverPath, getTypeEntry } from './contract';
import { effectiveKey } from './grammar';
import type {
  CapabilitiesDocument,
  MentionParts,
  ResolvedReference,
  ResolverSuggestion,
} from './types';

/** Debounce window for live value autocomplete keystrokes. */
export const RESOLVER_DEBOUNCE_MS = 250;

export interface UseMentionResolverArgs {
  document: CapabilitiesDocument | undefined;
  type: string;
  /** The effective resolver key (already resolved through defaultKeyPolicy). */
  key: string;
  /** The in-progress value fragment the user is typing. */
  value: string;
  /** Whether resolution should run (key searchable, value non-empty, etc.). */
  enabled: boolean;
}

export interface UseMentionResolverResult {
  suggestions: ResolverSuggestion[];
  isLoading: boolean;
}

/** Coerce an unknown resolver payload into a flat list of record items. */
function extractItems(payload: unknown): Record<string, unknown>[] {
  if (Array.isArray(payload)) return payload as Record<string, unknown>[];
  if (payload && typeof payload === 'object') {
    const obj = payload as Record<string, unknown>;
    const data = obj.data;
    if (Array.isArray(data)) return data as Record<string, unknown>[];
    if (data && typeof data === 'object') {
      const items = (data as Record<string, unknown>).items;
      if (Array.isArray(items)) return items as Record<string, unknown>[];
    }
    if (Array.isArray(obj.items)) return obj.items as Record<string, unknown>[];
    if (Array.isArray(obj.results)) return obj.results as Record<string, unknown>[];
  }
  return [];
}

/** Read a string-ish field off a record, if present. */
function readField(item: Record<string, unknown>, field: string | undefined): string | undefined {
  if (!field) return undefined;
  const raw = item[field];
  if (raw === undefined || raw === null) return undefined;
  return String(raw);
}

/**
 * Map a resolver response to suggestions using the contract's `displayField`
 * and the intrinsic `id`. Items without an `id` are skipped (nothing to
 * reference); the label falls back to the resolved value when `displayField`
 * is absent from an item.
 *
 * Because the resolver template does free-text candidate retrieval (no
 * `{key}={value}` filter — see the module doc), the returned set can be fuzzy.
 * Suggestions are filtered client-side to items whose `matchedKey` field value
 * *starts with* the typed `fragment` (case-insensitive) so the live list stays
 * relevant. When the `matchedKey` field is absent from an item (resolver shapes
 * vary), we fall back to prefix-matching the `displayField`. An empty
 * `fragment` applies no filter.
 */
export function toSuggestions(
  payload: unknown,
  displayField: string | undefined,
  matchedKey: string,
  fragment = ''
): ResolverSuggestion[] {
  const needle = fragment.trim().toLowerCase();
  return extractItems(payload)
    .map((item): ResolverSuggestion | null => {
      const id = readField(item, 'id');
      if (!id) return null;

      // Prefix-match the matched key's field (defensively fall back to the
      // display field when the key field is absent).
      if (needle) {
        const keyValue = readField(item, matchedKey);
        const compareValue = keyValue ?? readField(item, displayField);
        if (compareValue === undefined) return null;
        if (!compareValue.toLowerCase().startsWith(needle)) return null;
      }

      const value = readField(item, matchedKey) ?? readField(item, displayField) ?? id;
      const displayValue = readField(item, displayField) ?? value;
      return { id, value, displayValue };
    })
    .filter((s): s is ResolverSuggestion => s !== null);
}

/**
 * Whether a resolver item is an EXACT (case-insensitive) match for `value` on
 * the `matchedKey` field. Falls back to the `displayField` value when the key
 * field is absent from the item (resolver shapes vary). Used at commit time to
 * make a wrong-entity reference structurally impossible.
 */
function itemExactlyMatches(
  item: Record<string, unknown>,
  matchedKey: string,
  displayField: string | undefined,
  value: string
): boolean {
  const keyValue = readField(item, matchedKey);
  const compareValue = keyValue ?? readField(item, displayField);
  if (compareValue === undefined) return false;
  return compareValue.toLowerCase() === value.trim().toLowerCase();
}

/**
 * One-shot resolution of a completed mention (used at commit/blur when the
 * user typed a value rather than picking a suggestion). Walks the type's
 * `defaultKeyPolicy` when the key was omitted, honoring policy order.
 *
 * A candidate resolves ONLY on a case-insensitive *exact* match of the matched
 * key's field value (falling back to `displayField` equality when the key
 * field is absent from the item). The first candidate key whose field exactly
 * matches wins — the `key` recorded on the {@link ResolvedReference} is that
 * matched key (for `mentionedEntities` honesty), not merely the first policy
 * entry. No exact match across all candidate keys → `null`, so the caller's
 * degrade-to-text affordance fires — never a silent first-hit guess.
 *
 * Since the resolver template no longer carries `{key}`, different candidate
 * keys build IDENTICAL request paths. We fetch each distinct path only once
 * (one HTTP call), then verify every candidate key's field against that shared
 * response. Never throws — resolver failures resolve to `null`.
 */
export async function resolveMention(
  document: CapabilitiesDocument | undefined,
  parts: MentionParts
): Promise<ResolvedReference | null> {
  const entry = getTypeEntry(document, parts.type);
  if (!entry || !parts.value) return null;

  // Ordered candidate keys: the explicit key, else the full defaultKeyPolicy.
  const candidates = parts.key
    ? [parts.key]
    : entry.defaultKeyPolicy && entry.defaultKeyPolicy.length > 0
      ? entry.defaultKeyPolicy
      : [effectiveKey(parts, entry)];

  // Fetch each distinct resolver path once (dedupe: with `{key}` gone from the
  // template, different candidate keys collapse to the same path). Cache the
  // payload (or a failure sentinel) so we make a single HTTP call per path.
  const payloadByPath = new Map<string, Record<string, unknown>[]>();
  const failedPaths = new Set<string>();

  for (const key of candidates) {
    const path = buildResolverPath(entry.resolver, { type: parts.type, key, value: parts.value });
    if (!path || failedPaths.has(path)) continue;

    let items = payloadByPath.get(path);
    if (items === undefined) {
      try {
        const payload = await api.get<unknown>(path);
        items = extractItems(payload);
        payloadByPath.set(path, items);
      } catch (error) {
        logger.warn('[Chat] Mention resolveMention failed', { type: parts.type, key, error });
        failedPaths.add(path);
        continue;
      }
    }

    // Verify this candidate key's field against the (shared) response. The
    // first candidate key with an exact match wins, honoring policy order.
    const hit = items.find((item) =>
      itemExactlyMatches(item, key, entry.displayField, parts.value)
    );
    if (hit) {
      const id = readField(hit, 'id');
      if (!id) continue; // no id → nothing to reference; keep walking.
      const value = readField(hit, key) ?? readField(hit, entry.displayField) ?? id;
      const displayValue = readField(hit, entry.displayField) ?? value;
      return { type: parts.type, key, value: parts.value, id, displayValue };
    }
  }
  return null;
}

const EMPTY_SUGGESTIONS: ResolverSuggestion[] = [];

/**
 * Debounced resolver hook. Returns live suggestions for the current
 * `type:key:value` fragment; degrades to an empty list on any failure.
 */
export function useMentionResolver({
  document,
  type,
  key,
  value,
  enabled,
}: UseMentionResolverArgs): UseMentionResolverResult {
  // The request in flight is derived from the inputs; the answer is stored with the
  // request it belongs to, so "loading" is simply "no answer for the current request yet".
  const request = useMemo(() => {
    if (!enabled || !value.trim()) return null;
    const entry = getTypeEntry(document, type);
    const path = buildResolverPath(entry?.resolver, { type, key, value });
    return path ? { entry, path } : null;
  }, [document, type, key, value, enabled]);
  const [answer, setAnswer] = useState<{
    request: object;
    suggestions: ResolverSuggestion[];
  } | null>(null);

  useEffect(() => {
    if (!request) return;
    const { entry, path } = request;

    let cancelled = false;

    const timer = setTimeout(async () => {
      try {
        const payload = await api.get<unknown>(path);
        if (cancelled) return;
        setAnswer({
          request,
          suggestions: toSuggestions(payload, entry?.displayField, key, value),
        });
      } catch (error) {
        // Graceful degradation — never throw into the composer.
        if (!cancelled) {
          logger.warn('[Chat] Mention resolver request failed', { type, key, error });
          setAnswer({ request, suggestions: [] });
        }
      }
    }, RESOLVER_DEBOUNCE_MS);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [request, type, key, value]);

  const suggestions = request && answer ? answer.suggestions : EMPTY_SUGGESTIONS;
  const isLoading = request !== null && answer?.request !== request;
  return { suggestions, isLoading };
}
