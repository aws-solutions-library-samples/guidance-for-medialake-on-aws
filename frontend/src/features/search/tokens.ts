/**
 * Inline `@` value filters for the search bar.
 *
 * Two forms, both compiling to the same request field:
 *
 * ```
 * '@mp4 sunset'          →  { q: 'sunset', filters: { values: { 'fld-…-format': ['mp4'] } } }
 * '@format:mp4 sunset'   →  same
 * ```
 *
 * The **bare form is primary**. Field ids in this product are opaque minted strings
 * (`fld-system-asset-format`) that nobody types from memory, so a field-qualified-only syntax
 * would be an accelerator that costs more to learn than the facet panel it accelerates. Typing
 * the value and letting the field be inferred is what people reach for, and it is affordable
 * because `POST /search/suggestions` with `fieldId` omitted answers every suggestible field in
 * **one** OpenSearch round trip (item 10b).
 *
 * ## No backend change, and no widening of the authorization boundary
 *
 * Tokens are parsed here and compiled into `filters.values`, then stripped from `q`. Nothing
 * token-shaped reaches `domain/grammar.py`, so the fielded-lookup concern recorded in that
 * module — the reason `query_string` was rejected — does not apply. A client can only name a
 * field the profile advertised, and the server independently re-validates every selection
 * through the binding table: an unbound field is dropped and reported as a
 * `fieldNotProvisioned` degradation rather than honoured.
 *
 * ## An unresolvable token stays literal text
 *
 * This is the rule that makes the feature safe to type into. `@nonsense` is not an error and
 * does not vanish — it goes into `q` verbatim, where it behaves exactly as it did before this
 * feature existed. The alternative (fabricating a filter on a guess) would narrow results for
 * a reason the user cannot see, and the other alternative (a validation error) would punish
 * someone for typing an email address into a search box.
 *
 * ## Why the syntax lives on `shared/tokens`
 *
 * The segmentation is shared with the chat composer's `#` mentions — see
 * `shared/tokens/grammar`. What differs is only what a segment means, and that is this
 * module: segment 0 is a *value* when nothing follows it and a *field name* when a `:` does.
 */

import { createTokenGrammar, quoteIfNeeded } from '@/shared/tokens/grammar';

/** The sigil for metadata-value tokens. `#` is identity, and belongs to chat. */
export const VALUE_TOKEN_SIGIL = '@';

/**
 * Search's binding of the shared tokenizer.
 *
 * `requireSeparator: false` admits the bare `@mp4` form. `maxSegments: 2` is `field:value`;
 * a third segment's `:` is left as ordinary text, because a value containing a colon uses the
 * quoted form (`@title:"a: b"`) rather than growing the arity.
 */
const GRAMMAR = createTokenGrammar({
  sigil: VALUE_TOKEN_SIGIL,
  requireSeparator: false,
  maxSegments: 2,
  // Search field ids contain dots — `asset.format`, `asset.status`, `content.documentKind` — so
  // the identifier position has to admit them. Without this, `@asset.format:mp4` produced NO
  // token and went to the server as literal query text: the field-first picker could name a
  // dotted field but the result was unparseable, and `asset.assetType` was unusable as a
  // qualified token despite the profile advertising it as suggestible.
  identRe: /[A-Za-z0-9_.-]/,
});

/** One parsed token. `field` is a **name as typed**, not yet a resolved field id. */
export interface ValueTokenParts {
  /** The field name the user wrote, when they qualified the token. */
  field?: string;
  /** The value to match. Empty while the user is still typing after `@field:`. */
  value: string;
}

/** A token located in the input, with the offsets needed to rewrite it in place. */
export interface RawValueToken {
  start: number;
  end: number;
  raw: string;
  parts: ValueTokenParts;
}

/**
 * The token being typed at the caret, which drives the picker.
 *
 * `field` present means the user has already named a field, so the picker should offer values
 * from that field alone. Absent means the value-first path: offer values from every suggestible
 * field, grouped.
 */
export interface ActiveValueToken {
  start: number;
  end: number;
  field?: string;
  /** The value fragment so far, which filters the suggestions. */
  fragment: string;
}

/**
 * Assemble parts from segments.
 *
 * One segment is a bare value. Two are `field:value`, where a pending second segment
 * (`@format:`) leaves the value empty — the field is chosen but the value is not typed yet,
 * which is a different state from "the value is the empty string" and drives a different
 * picker.
 */
function assembleParts(segments: readonly string[], trailingSeparator: boolean): ValueTokenParts {
  if (segments.length === 1) return { value: segments[0] };
  return { field: segments[0], value: trailingSeparator ? '' : segments[1] };
}

/** Parse a standalone token string, or `null` when it is not one. */
export function parseValueToken(raw: string): ValueTokenParts | null {
  const scan = GRAMMAR.readTokenAt(raw, 0);
  return scan ? assembleParts(scan.segments, scan.trailingSeparator) : null;
}

/** Every token in the input, left to right, with offsets. */
export function scanValueTokens(text: string): RawValueToken[] {
  return GRAMMAR.scanTokens(text).map(({ start, end, raw, segments, trailingSeparator }) => ({
    start,
    end,
    raw,
    parts: assembleParts(segments, trailingSeparator),
  }));
}

/**
 * Serialize parts to canonical form, quoting only what would otherwise re-segment.
 *
 * A field is emitted only when present. The picker deliberately emits the **qualified** form
 * after a selection even when the user typed the bare one: it records which field was chosen,
 * so re-parsing the input later cannot silently rebind the value to a different field whose
 * values happen to overlap.
 */
export function serializeValueToken(parts: ValueTokenParts): string {
  const value = quoteIfNeeded(parts.value);
  return parts.field
    ? `${VALUE_TOKEN_SIGIL}${parts.field}:${value}`
    : `${VALUE_TOKEN_SIGIL}${value}`;
}

/** The token at the caret, or `null` when the caret is not inside one. */
export function detectActiveValueToken(text: string, cursor: number): ActiveValueToken | null {
  const active = GRAMMAR.detectActiveToken(text, cursor);
  if (!active) return null;
  return {
    start: active.start,
    end: active.end,
    ...(active.segmentIndex === 1 ? { field: active.precedingSegments[0] } : {}),
    fragment: active.fragment,
  };
}

/** The minimum of a field this module needs to match a typed name against. */
export interface FieldNaming {
  fieldId: string;
  /** The server's human label, when it sent one. */
  label?: string | null;
}

/** Slug a label the way a user would type it: lowercase, spaces to hyphens. */
function slug(text: string): string {
  // Every run of non-alphanumerics becomes one hyphen, so the comparison is blind to the
  // punctuation a label happens to carry. Without that, a French label like `Type d'actif` had no
  // typeable form at all: the apostrophe is not an identifier character, so whatever the user (or
  // the picker) wrote could never match the label it came from.
  return text
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
}

/**
 * The label rendered as something typeable in a token's field position.
 *
 * The picker writes THIS rather than the field id, because the id is what the user sees in the
 * box while they finish the filter and `@asset.assetType:` is not a name anyone recognises — the
 * menu they just picked from said "Asset type".
 *
 * Case is kept, so it still reads like the label; only the characters the grammar's identifier
 * position rejects are replaced, each run becoming a single hyphen. `slug` normalises both sides
 * the same way, so `Asset-type` resolves back to the field labelled `Asset type`.
 */
export function fieldTokenName(label: string): string {
  return label
    .trim()
    .replace(/[^A-Za-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
}

/**
 * Resolve a field name **as typed** to a field id.
 *
 * Three ways to name a field, in decreasing precision: the exact minted id, the server's
 * label, or a punctuation-insensitive slug of that label (`Shot Type` → `shot-type`, and
 * equally `Asset-type` → the field labelled `Asset type`). The slug exists because the token
 * grammar's identifier position rejects spaces, so a two-word label has no other typeable
 * form — and it is what lets the picker write the label the user just read instead of the
 * minted id they have never seen.
 *
 * Exact-id first, so a tenant that labels one field with another field's id cannot shadow it.
 * Returns `null` when nothing matches, which the caller turns into literal text rather than a
 * guess.
 */
export function resolveFieldName(name: string, fields: readonly FieldNaming[]): string | null {
  const exact = fields.find((f) => f.fieldId === name);
  if (exact) return exact.fieldId;
  const needle = slug(name);
  const byLabel = fields.find((f) => f.label && slug(f.label) === needle);
  return byLabel ? byLabel.fieldId : null;
}

/**
 * Resolve a **bare** value to the field that owns it.
 *
 * Matched case-insensitively against values already fetched for the current input, so this
 * costs no request: the picker was open and suggesting while the user typed, and the response
 * it rendered is exactly the evidence needed here.
 *
 * When two fields both contain the value, the **first in the supplied order wins**, and that
 * order is the profile's own `suggestFieldIds` declaration order as returned by the server.
 * Refusing to choose would be worse: the user typed a value that exists, and dropping it to
 * literal text because it is popular would be the opposite of helpful. Ambiguity is
 * recoverable by qualifying the token, which is what the qualified form is for.
 */
export function resolveBareValue(
  value: string,
  groups: readonly { fieldId: string; values: readonly string[] }[]
): { fieldId: string; value: string } | null {
  const needle = value.trim().toLowerCase();
  if (!needle) return null;
  for (const group of groups) {
    // The corpus value, not the typed one: a filter must carry the term as indexed, and
    // `mp4` vs `MP4` is a different term to a `keyword` field.
    const match = group.values.find((candidate) => candidate.toLowerCase() === needle);
    if (match !== undefined) return { fieldId: group.fieldId, value: match };
  }
  return null;
}

/** What a token resolved to, or `null` to leave it as literal text. */
export type TokenResolver = (parts: ValueTokenParts) => { fieldId: string; value: string } | null;

export interface CompiledTokens {
  /** The input with every resolved token removed, whitespace collapsed. */
  query: string;
  /** `filters.values`, keyed by resolved field id. */
  values: Record<string, string[]>;
  /** Tokens left in `query` because nothing resolved them. Surfaced for telemetry, not UI. */
  unresolved: string[];
}

/**
 * Compile an input into a query string plus value filters.
 *
 * Resolved tokens are cut out of the query; unresolved ones stay exactly where they were.
 * Cutting is done right to left so earlier offsets stay valid, and the remaining whitespace is
 * collapsed so `'@mp4 sunset'` yields `'sunset'` rather than `' sunset'` — a leading space is
 * harmless to the server but shows up in the URL, in history and in the "results for …" line.
 *
 * A value is de-duplicated per field, and two tokens on the same field become a two-element
 * array — which the server reads as "match any of these", so `@mp4 @mov` widens rather than
 * contradicting itself.
 */
export function compileValueTokens({
  text,
  resolve,
  isEntityToken,
}: {
  text: string;
  resolve: TokenResolver;
  /**
   * Whether a token belongs to the ENTITY grammar instead: `@topic` /
   * `@topic:Politics` share the sigil but compile to `filters.entities`, by the results route.
   * Such a token is left in the text untouched — neither cut nor reported unresolved.
   */
  isEntityToken?: (parts: ValueTokenParts) => boolean;
}): CompiledTokens {
  const tokens = scanValueTokens(text);
  const values: Record<string, string[]> = {};
  const unresolved: string[] = [];
  const cuts: { start: number; end: number }[] = [];

  for (const token of tokens) {
    if (isEntityToken?.(token.parts)) continue;
    // A token with no value yet (`@format:`) is not a filter and not an error — it is a
    // half-typed accelerator. Left in the query it would send `@format:` as search text, so
    // it is cut without contributing a filter.
    if (!token.parts.value) {
      cuts.push(token);
      continue;
    }
    const resolved = resolve(token.parts);
    if (!resolved) {
      unresolved.push(token.raw);
      continue;
    }
    const bucket = (values[resolved.fieldId] ??= []);
    if (!bucket.includes(resolved.value)) bucket.push(resolved.value);
    cuts.push(token);
  }

  let query = text;
  for (const cut of [...cuts].reverse()) {
    query = query.slice(0, cut.start) + query.slice(cut.end);
  }

  return { query: query.replace(/\s+/g, ' ').trim(), values, unresolved };
}

/**
 * Rewrite the token at the caret as a bare `@field:` prefix, ready for a value.
 *
 * Deliberately WITHOUT the trailing space `replaceActiveToken` appends. The two are opposites:
 * that one has finished with a token and wants the caret clear of it, this one has just named a
 * field and wants the caret INSIDE the token, so `detectActiveValueToken` keeps reporting it as
 * active and the value list for that field stays on screen.
 *
 * Writing the field's ID rather than its label is what makes the token resolvable: an id is
 * matched exactly, whereas a label only resolves if that field's label happens to be known in
 * this session. `compileValueTokens` cuts a still-valueless token instead of sending it as
 * search text, so an abandoned prefix costs nothing.
 */
export function writeFieldPrefix(
  text: string,
  at: { start: number; end: number },
  fieldId: string
): { text: string; caret: number } {
  const prefix = `${VALUE_TOKEN_SIGIL}${fieldId}:`;
  const next = text.slice(0, at.start) + prefix + text.slice(at.end);
  return { text: next, caret: at.start + prefix.length };
}

/**
 * Replace the token at the caret with a committed one, returning the new text and caret.
 *
 * A trailing space is appended so the caret lands ready for the next word — without it the
 * caret sits against the committed token and the picker immediately reopens on it, which reads
 * as the selection not having taken.
 */
export function replaceActiveToken(
  text: string,
  at: { start: number; end: number },
  parts: ValueTokenParts
): { text: string; caret: number } {
  const committed = `${serializeValueToken(parts)} `;
  const next = text.slice(0, at.start) + committed + text.slice(at.end);
  return { text: next, caret: at.start + committed.length };
}
