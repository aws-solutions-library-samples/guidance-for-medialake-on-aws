/**
 * Mention grammar — pure parse / serialize / validate.
 *
 * The 3-part grammar is `#{type}:{key}:{value}` with a single `#` sigil for
 * everything; values with spaces (or colons/quotes) are double-quoted
 * (`#person:name:"Ted Calder"`). A mention may omit its key
 * (`#asset:launch-master.mov`), in which case resolution walks the type's
 * ordered `defaultKeyPolicy` (first match wins — resolved by callers, not here).
 *
 * **Why `#` and not `@`.** The product uses two token sigils for two different
 * operations, and one sigil cannot mean both:
 *
 * - `#` resolves an **entity identity** — a person, a collection, an asset —
 *   through the capabilities document's per-type `resolver`. It costs a resolver
 *   round trip and can fail to resolve.
 * - `@` matches a **metadata value** on a search field, served by the search
 *   service's `POST /search/suggestions` over a profile's suggestible fields.
 *
 * Different latency, different failure mode, different suggestion source, so
 * they read as different tokens. `#` carries the established convention for a
 * named thing with identity (GitHub `#123`, Linear, Slack `#channel`).
 *
 * **No legacy `@` parse path exists, deliberately.** This composer is the only
 * consumer of the grammar, and persisted chat message text is rendered as
 * markdown with no mention parsing — a historical `@person:name:Ted` rendered as
 * literal text before this change and still does, so there is nothing for a
 * compatibility reader to rescue.
 *
 * This module is intentionally **React-free and contract-free at the syntax
 * layer**: {@link parseMention} / {@link scanMentions} / {@link serializeMention}
 * are pure string transforms; {@link validateParts} and {@link effectiveKey}
 * take an already-resolved {@link ResolvableTypeEntry} so the same functions
 * serve the composer, and the tests.
 */

import { createTokenGrammar, quoteIfNeeded } from '@/shared/tokens/grammar';
import type {
  CapabilitiesDocument,
  MentionParts,
  MentionValidity,
  ResolvableTypeEntry,
} from './types';

/**
 * The single trigger sigil for all entity mentions.
 *
 * Must equal `GRAMMAR_BLOCK["sigil"]` in
 * `backend/src/schema/domain/capabilities.py`. The capabilities document also
 * reports it (`grammar.sigil`), but that field stays informational and this
 * constant stays authoritative: the parser runs during render, before
 * capabilities have necessarily loaded, and a sigil that is `undefined` on first
 * paint would mean the composer could not tokenize what the user is typing.
 * Parity is asserted in `__tests__/grammar.test.ts` against the document
 * fixture rather than resolved at runtime.
 */
export const MENTION_SIGIL = '#';

/**
 * Chat's binding of the shared tokenizer.
 *
 * `requireSeparator` is what keeps `#launch`, `#1` and `#fff` as prose — see the note on
 * {@link readMentionAt}. `maxSegments: 3` is the `#type:key:value` arity; a fourth segment's
 * `:` is left as trailing text rather than swallowed.
 */
const GRAMMAR = createTokenGrammar({
  sigil: MENTION_SIGIL,
  requireSeparator: true,
  maxSegments: 3,
});

/** A raw mention located within free text. */
export interface RawMention {
  /** Inclusive start index of the sigil in the source text. */
  start: number;
  /** Exclusive end index (index of the first char after the mention). */
  end: number;
  /** The verbatim substring `text.slice(start, end)`. */
  raw: string;
  parts: MentionParts;
}

/**
 * Read a single mention beginning at `text[index]` (which must be the sigil).
 *
 * Returns the parsed parts and the exclusive end index, or `null` if the sigil
 * is not the start of a mention.
 *
 * **A committed mention must contain a separator.** `#launch`, `#1` and `#fff`
 * are ordinary prose, a list marker and a hex colour — not mentions — and both
 * committed forms of the grammar carry a `:` regardless (`#type:value` and
 * `#type:key:value`). Without this rule every `#word` in a message tokenizes as
 * a zero-segment mention, which {@link validateParts} reports as `unknown-type`
 * and the composer treats as a grammar error that **blocks send**. The `@` form
 * had the same latent defect (`@here`, `@everyone`) and it is fixed here rather
 * than carried over, because `#` collides with ordinary prose far more often.
 *
 * The in-progress bare prefix (`#per`, before any `:` is typed) is not this
 * function's concern: {@link detectActiveMention} walks the caret's segment
 * independently and still drives the type-stage suggestions.
 *
 * Segmentation is quote-aware and lives in `shared/tokens/grammar` — an unquoted
 * `:` separates segments, but a double-quoted segment may contain spaces and
 * colons. At most three segments are read (`type`, `key`, `value`); any trailing
 * text is left to the caller.
 */
export function readMentionAt(
  text: string,
  index: number
): { parts: MentionParts; end: number } | null {
  const scan = GRAMMAR.readTokenAt(text, index);
  if (!scan) return null;
  const [type, ...segments] = scan.segments;
  return { parts: assembleParts(type, segments, scan.trailingSeparator), end: scan.end };
}

/**
 * Assemble {@link MentionParts} from a type and its trailing segments.
 *
 * - 0 segments → unreachable via {@link readMentionAt}, which requires a
 *   separator; retained so the assembly rule stays total.
 * - 1 segment → key omitted; the segment is the value.
 * - 2 segments → `[key, value]`.
 *
 * A trailing separator with no following segment (`#type:` or `#type:key:`)
 * means the value is still pending, so the value stays empty.
 *
 * This is the half the shared tokenizer deliberately does **not** own: it emits
 * segments, and what a segment MEANS is per-surface. Search reads the same
 * segment 0 as a field id, not a type.
 */
function assembleParts(
  type: string,
  segments: string[],
  sawTrailingSeparator: boolean
): MentionParts {
  if (segments.length === 0) {
    return { type, value: '' };
  }
  if (segments.length === 1) {
    // `#type:seg` — the single segment is the value (key omitted). A trailing
    // separator (`#type:`) leaves an empty value.
    return { type, value: sawTrailingSeparator ? '' : segments[0] };
  }
  // `#type:key:value` — a trailing separator (`#type:key:`) leaves value empty.
  return {
    type,
    key: segments[0] || undefined,
    value: sawTrailingSeparator ? '' : segments[1],
  };
}

/**
 * Parse a standalone mention string (must start with the sigil) into its parts.
 * Returns `null` when the string is not a well-formed mention prefix.
 */
export function parseMention(raw: string): MentionParts | null {
  const read = readMentionAt(raw, 0);
  return read ? read.parts : null;
}

/** Locate every mention in free text (word-boundary anchored on the sigil). */
export function scanMentions(text: string): RawMention[] {
  return GRAMMAR.scanTokens(text).map(({ start, end, raw, segments, trailingSeparator }) => {
    const [type, ...rest] = segments;
    return { start, end, raw, parts: assembleParts(type, rest, trailingSeparator) };
  });
}

/**
 * Serialize parts back to canonical grammar. Values needing quoting are
 * wrapped in double quotes; an omitted key yields the 2-part `#type:value`.
 */
export function serializeMention(parts: MentionParts): string {
  const value = quoteIfNeeded(parts.value);
  if (parts.key) {
    return `${MENTION_SIGIL}${parts.type}:${parts.key}:${value}`;
  }
  return `${MENTION_SIGIL}${parts.type}:${value}`;
}

/**
 * The effective resolver key for a mention: the explicit key if present, else
 * the first entry of the type's `defaultKeyPolicy`, else the intrinsic `id`.
 * (First-match-wins across `defaultKeyPolicy` is a resolution concern — this
 * returns the first candidate for the initial resolver call.)
 */
export function effectiveKey(
  parts: MentionParts,
  typeEntry: ResolvableTypeEntry | undefined
): string {
  if (parts.key) return parts.key;
  const policy = typeEntry?.defaultKeyPolicy;
  if (policy && policy.length > 0) return policy[0];
  return 'id';
}

/**
 * The mention currently being typed at the caret, driving the two-step UX.
 * `stage` selects which suggestion step to show; `fragment` is the text of the
 * segment under the caret (used to filter suggestions).
 */
export interface ActiveMention {
  /** Index of the mention's sigil in the source text. */
  start: number;
  /** Current caret index (exclusive end of the in-progress mention). */
  end: number;
  stage: 'type' | 'key' | 'value';
  /** Type token parsed so far. */
  type: string;
  /** Key parsed so far (only meaningful at the `value` stage). */
  key?: string;
  /** The segment fragment under the caret (unquoted). */
  fragment: string;
}

/**
 * Detect the mention being edited at `cursor`, if any, for the two-step UX.
 *
 * Delegates the caret walk to `shared/tokens/grammar` and maps the segment index onto chat's
 * stage names — `0 → type`, `1 → key`, `2 → value`. That mapping is chat's semantics, which is
 * why the shared layer reports an index instead: search's segment 1 is a value, not a key.
 *
 * Quote-aware: a caret inside an unclosed `"…"` value is still the `value` stage even across
 * spaces. Returns `null` when the caret is not inside an in-progress mention (e.g. the mention
 * already terminated at an unquoted space before the caret).
 */
export function detectActiveMention(text: string, cursor: number): ActiveMention | null {
  const active = GRAMMAR.detectActiveToken(text, cursor);
  if (!active) return null;
  const [type = '', key] = active.precedingSegments;
  const stage = (['type', 'key', 'value'] as const)[active.segmentIndex];
  if (!stage) return null;
  return {
    start: active.start,
    end: active.end,
    stage,
    // At the type stage the fragment IS the type; afterwards the type is a preceding segment.
    type: stage === 'type' ? active.fragment : type,
    ...(stage === 'value' ? { key: key ?? '' } : {}),
    fragment: active.fragment,
  };
}

/**
 * Validate a mention's grammar against the contract (not authorization).
 *
 * - `unknown-type` — the type token is not a resolvable type.
 * - `unknown-key`  — an explicit key not present in the type's `keys` map.
 * - `incomplete`   — type/key valid but the value is still empty.
 * - `valid`        — resolvable type, known-or-omitted key, non-empty value.
 */
export function validateParts(
  parts: MentionParts,
  document: CapabilitiesDocument | undefined
): MentionValidity {
  const typeEntry = document?.resolvableTypes?.[parts.type];
  if (!typeEntry) return 'unknown-type';
  if (parts.key && !typeEntry.keys?.[parts.key]) return 'unknown-key';
  if (!parts.value) return 'incomplete';
  return 'valid';
}
