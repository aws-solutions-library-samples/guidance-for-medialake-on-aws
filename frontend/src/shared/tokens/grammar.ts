/**
 * Sigil-token tokenizer — the syntax layer shared by chat mentions and search filters.
 *
 * Two surfaces in this product let you type a sigil-prefixed token inline:
 *
 * | Surface | Grammar | Meaning |
 * |---|---|---|
 * | Chat composer | `#type:key:value` | resolve an **entity identity** through the Schema Service |
 * | Search bar | `@value` / `@field:value` | match a **metadata value** on a search field |
 *
 * They differ in what the segments *mean* and in what a committed token *does*. They do not
 * differ in how a token is cut out of free text, and that cutting is the fiddly part: the
 * word-boundary anchor, the quote-aware segment scan, the caret walk that has to survive an
 * unclosed quote, and the rule that keeps `#fff` and `mailto:a@b` from tokenizing at all.
 *
 * So this module produces **segments**, not parts. Each surface assembles its own meaning
 * from them:
 *
 * ```
 * '#person:name:"Ted Calder"'  →  ['person', 'name', 'Ted Calder']   → chat:   {type, key, value}
 * '@format:mp4'                →  ['format', 'mp4']                  → search: {field, value}
 * '@mp4'                       →  ['mp4']                            → search: {value}  (field inferred)
 * ```
 *
 * That split is deliberate: segmentation is a syntax question with one right answer, while
 * assembly is a semantic question with a different right answer per surface. Parameterizing
 * the semantics instead would have meant a flag for "is the first segment a type or a value",
 * which is not a tokenizer's business.
 *
 * ## Why this lives in `shared/`
 *
 * AGENTS.md forbids cross-feature imports, and `chat/mentions/types.ts` records that chat
 * owns its copy *because of that rule*. `shared/` is the sanctioned place for the third
 * thing both features depend on — the same move `useListboxNavigation` made for the popup
 * keyboard model. Neither feature imports the other.
 *
 * ## The grammar spec is three values, and all three are load-bearing
 *
 * - **`sigil`** — `#` for identity, `@` for metadata value. One sigil cannot mean both.
 * - **`requireSeparator`** — whether a committed token must contain a `:`. Chat requires one
 *   because `#` collides with prose constantly: `#1 priority`, `#launch` and `#fff` must stay
 *   text, and both committed chat forms carry a separator anyway (`#type:value`,
 *   `#type:key:value`). Search does not, because `@mp4` — value first, field inferred — is the
 *   form people actually reach for, and requiring `@format:mp4` would mean memorizing opaque
 *   minted field ids.
 * - **`maxSegments`** — where the scan stops, so trailing text after a full token is left to
 *   the caller rather than swallowed.
 *
 * It is a separator rule and not a segment-count rule because a *pending* final segment must
 * still parse: `#person:` is a mention whose value is not typed yet, which the composer shows
 * as `incomplete`. A minimum-segment rule would have made it prose and silently dropped the
 * feedback.
 *
 * ## Segment 0's shape depends on its POSITION, not on the surface
 *
 * This is the rule that stops the tokenizer firing on near-misses, and it took a failing test
 * to get right. Segment 0 is read with the same permissive scan as any other segment, and then
 * checked against what follows it:
 *
 * - **A separator follows** — segment 0 is an *identifier* position (a chat type name, a search
 *   field id), so it must match {@link TOKEN_IDENT_RE} throughout. `#a.b:c` and `@a.b:c`
 *   therefore produce **no token** rather than one with a nonsense type or field.
 * - **No separator follows** — segment 0 is a *value* position, so anything goes:
 *   `@sunset.jpg` filters on `sunset.jpg`. An identifier-only scan here truncated it to
 *   `sunset` and filtered on the wrong string while looking like it had understood the input,
 *   which is the worst of the three possible behaviours.
 *
 * Quoting works in segment 0 too (`@"sunset over bay"`), and a quoted segment 0 followed by a
 * separator is rejected — a field id is never quoted.
 *
 * A malformed token is not inert, which is why `null` is the answer to every ambiguity: in
 * chat an unknown type blocks send, so a tokenizer that fired on `#a.b:c` would turn an
 * ordinary sentence into a validation error.
 */

/** Characters allowed in segment 0 and in any bare non-final segment. */
export const TOKEN_IDENT_RE = /[A-Za-z0-9_-]/;

/** The three values that distinguish one surface's token grammar from another's. */
export interface TokenGrammarSpec {
  /** The trigger character. Must be a single char; it is matched by identity. */
  sigil: string;
  /**
   * Whether a committed token must contain a `:` separator.
   *
   * `true` keeps `#launch`, `#1` and `#fff` as prose. `false` admits the bare value form
   * (`@mp4`), where the field is inferred from which field the value belongs to.
   */
  requireSeparator: boolean;
  /** Segments to read at most; the rest of the string is the caller's. */
  maxSegments: number;
  /**
   * Characters allowed in the IDENTIFIER position (segment 0 before a separator).
   *
   * Per-surface because the two surfaces have genuinely different identifier alphabets, and the
   * cost of getting it wrong is asymmetric. Search field ids are dotted — `asset.format`,
   * `content.documentKind` — so search must admit `.` or those fields cannot be named at all.
   * Chat type names are not dotted, and there a false positive is expensive: an unknown type
   * BLOCKS message send, so `#see fig.2: here` tokenizing would turn an ordinary message into
   * one the user cannot send. Chat therefore keeps the strict alphabet.
   *
   * Defaults to {@link TOKEN_IDENT_RE}.
   */
  identRe?: RegExp;
}

/** A token located within free text. */
export interface RawToken {
  /** Inclusive index of the sigil in the source text. */
  start: number;
  /** Exclusive end index — the first character after the token. */
  end: number;
  /** The verbatim `text.slice(start, end)`. */
  raw: string;
  /** Segments in order, unquoted. At least one; at most `maxSegments`. */
  segments: string[];
  /**
   * True when the token ends on a separator with nothing after it (`#type:`, `@format:`).
   *
   * The final segment is still *pending* in that case, which is what distinguishes "the
   * value is the empty string" from "the user has not typed the value yet".
   */
  trailingSeparator: boolean;
}

/** The result of reading one token at a known offset. */
export interface TokenScan {
  segments: string[];
  trailingSeparator: boolean;
  /** Exclusive end index of what was consumed. */
  end: number;
}

/**
 * The token being edited at the caret, which is what drives a staged picker.
 *
 * `segmentIndex` is the position of the caret's segment, and each surface maps that onto its
 * own stage names — chat's `0 → type, 1 → key, 2 → value` is chat's semantics, not this
 * module's.
 */
export interface ActiveToken {
  /** Inclusive index of the sigil. */
  start: number;
  /** The caret index — the exclusive end of the in-progress token. */
  end: number;
  /** Which segment the caret sits in, 0-based. */
  segmentIndex: number;
  /** Segments before the caret's, in order. Length equals `segmentIndex`. */
  precedingSegments: string[];
  /** The caret's own segment so far, unquoted. Filters the suggestion list. */
  fragment: string;
  /** True when the caret sits inside an unclosed `"…"`. Spaces are then part of the value. */
  quoted: boolean;
}

/** The bound tokenizer for one surface's grammar. */
export interface TokenGrammar {
  readonly spec: TokenGrammarSpec;
  readTokenAt(text: string, index: number): TokenScan | null;
  scanTokens(text: string): RawToken[];
  detectActiveToken(text: string, cursor: number): ActiveToken | null;
  serializeSegments(segments: readonly string[]): string;
}

/** True when a segment must be double-quoted to serialize unambiguously. */
export function needsQuoting(value: string): boolean {
  return /[\s:"]/.test(value);
}

/** Wrap a segment in double quotes when its content would otherwise re-segment. */
export function quoteIfNeeded(value: string): string {
  return needsQuoting(value) ? `"${value}"` : value;
}

/** True when a segment is shaped like an identifier — a type name or a field id. */
function isIdentifier(segment: string, quoted: boolean, identRe: RegExp): boolean {
  if (quoted || segment.length === 0) return false;
  for (const char of segment) {
    if (!identRe.test(char)) return false;
  }
  return true;
}

/**
 * True when index `i` is a token start position: the sigil at a word boundary.
 *
 * The boundary check is what keeps `user@example.com` and `C#` from tokenizing. It is
 * whitespace-or-start rather than a `\b`-style class on purpose — `(@format:mp4)` should not
 * tokenize either, because a token inside punctuation is far more likely to be prose about
 * the syntax than a use of it.
 */
function isTokenStart(text: string, i: number, sigil: string): boolean {
  return text[i] === sigil && (i === 0 || /\s/.test(text[i - 1]));
}

/**
 * Read one segment starting at `i`, quote-aware.
 *
 * A quoted segment may contain spaces and colons; a bare one runs to whitespace, `:` or `"`.
 * The caller needs `quoted` because a quoted segment is *present* even when empty
 * (`@field:""` names the empty value) while a bare empty segment means the value is still
 * pending, and needs `closed` because a caret sitting after a completed `"…"` is outside the
 * token whereas a caret inside an unclosed one is not.
 */
function readSegment(
  text: string,
  i: number
): { segment: string; next: number; quoted: boolean; closed: boolean } {
  if (text[i] === '"') {
    i++; // opening quote
    const start = i;
    while (i < text.length && text[i] !== '"') i++;
    const segment = text.slice(start, i);
    const closed = text[i] === '"';
    if (closed) i++;
    return { segment, next: i, quoted: true, closed };
  }
  const start = i;
  while (i < text.length && !/\s/.test(text[i]) && text[i] !== ':' && text[i] !== '"') i++;
  return { segment: text.slice(start, i), next: i, quoted: false, closed: false };
}

/**
 * Bind a tokenizer to one surface's grammar.
 *
 * Returned as an object of bound functions rather than free functions taking a spec, so a
 * caller cannot accidentally tokenize with the wrong sigil — the mistake that would silently
 * make one surface's tokens parse on the other.
 */
export function createTokenGrammar(spec: TokenGrammarSpec): TokenGrammar {
  const { sigil, requireSeparator, maxSegments, identRe = TOKEN_IDENT_RE } = spec;

  /**
   * Read one token starting at `text[index]`, which must be the sigil.
   *
   * Returns `null` when this is not a token: a lone sigil, a segment 0 that is in the wrong
   * shape for its position (see below), or — under `requireSeparator` — no `:` after
   * segment 0. Callers treat `null` as "this is ordinary text", which is the only safe
   * default: a token that half-parses is worse than none, because downstream validation turns
   * it into a user-visible error about a sentence the user did not intend as syntax.
   */
  function readTokenAt(text: string, index: number): TokenScan | null {
    if (text[index] !== sigil) return null;

    const first = readSegment(text, index + 1);
    if (first.segment.length === 0 && !first.quoted) return null; // lone sigil
    let i = first.next;
    const hasSeparator = text[i] === ':';

    if (requireSeparator && !hasSeparator) return null;
    if (hasSeparator && !isIdentifier(first.segment, first.quoted, identRe)) return null;

    const segments: string[] = [first.segment];
    let trailingSeparator = false;
    while (segments.length < maxSegments && text[i] === ':') {
      i++; // consume ':'
      trailingSeparator = true;
      const next = readSegment(text, i);
      segments.push(next.segment);
      i = next.next;
      if (next.quoted || next.segment.length > 0) trailingSeparator = false;
    }

    return { segments, trailingSeparator, end: i };
  }

  /**
   * Every committed token in free text, left to right and non-overlapping.
   *
   * A position that fails {@link readTokenAt} advances by one character rather than skipping
   * the word, so `@@format:mp4` still finds the inner token — a doubled sigil is a typo, not
   * a reason to lose the rest of the line.
   */
  function scanTokens(text: string): RawToken[] {
    const tokens: RawToken[] = [];
    let i = 0;
    while (i < text.length) {
      if (isTokenStart(text, i, sigil)) {
        const scan = readTokenAt(text, i);
        if (scan) {
          tokens.push({
            start: i,
            end: scan.end,
            raw: text.slice(i, scan.end),
            segments: scan.segments,
            trailingSeparator: scan.trailingSeparator,
          });
          i = scan.end;
          continue;
        }
      }
      i++;
    }
    return tokens;
  }

  /**
   * The token being edited at `cursor`, or `null` when the caret is not inside one.
   *
   * Unlike {@link readTokenAt} this does **not** apply `requireSeparator`: the whole point is
   * to drive suggestions for a token still being typed, and `#per` / `@m` — one partial
   * segment — is exactly when the picker is most useful. It walks forward from the nearest
   * word-boundary sigil at or before the caret and stops at the caret, so a token that already
   * terminated (an unquoted space, a closing quote, a segment past `maxSegments`) yields
   * `null` and closes the picker.
   *
   * The backward scan runs to the start of the text rather than stopping at the first
   * whitespace, which looks wasteful and is not: a caret inside an unclosed quote
   * (`#person:name:"Ted Cal|ise"`) sits *after* a space that is part of the value, so bailing
   * on whitespace would close the picker exactly where multi-word completion is needed. Inputs
   * here are a search box and a chat composer, so the scan is bounded by a line, not a
   * document.
   */
  function detectActiveToken(text: string, cursor: number): ActiveToken | null {
    let start = -1;
    for (let i = cursor - 1; i >= 0; i--) {
      if (isTokenStart(text, i, sigil)) {
        start = i;
        break;
      }
    }
    if (start === -1) return null;

    // Segment 0. Read against the caret, not the end of text: everything after the caret is
    // not yet part of what the user is typing.
    const head = text.slice(0, cursor);
    const first = readSegment(head, start + 1);
    let i = first.next;
    if (i === cursor) {
      return {
        start,
        end: cursor,
        segmentIndex: 0,
        precedingSegments: [],
        fragment: first.segment,
        quoted: first.quoted,
      };
    }
    // Continued only by ':', and only when segment 0 is shaped like an identifier — the same
    // rule `readTokenAt` applies, so the picker never opens on a token that could not commit.
    if (head[i] !== ':' || !isIdentifier(first.segment, first.quoted, identRe)) return null;
    const preceding: string[] = [first.segment];
    i++;

    for (let index = 1; index < maxSegments; index++) {
      const next = readSegment(head, i);
      // A quoted segment whose closing quote is already typed has TERMINATED the token, even
      // when the caret sits immediately after it: the user has committed that value, and
      // reopening the picker there would offer to replace what they just closed.
      if (next.closed) return null;
      i = next.next;
      if (i === cursor) {
        return {
          start,
          end: cursor,
          segmentIndex: index,
          precedingSegments: preceding,
          fragment: next.segment,
          quoted: next.quoted,
        };
      }
      if (head[i] !== ':') return null; // space or quote terminated it
      preceding.push(next.segment);
      i++;
    }

    // Past the last segment the grammar allows: not an active token.
    return null;
  }

  /** Serialize segments back to canonical form, quoting only what would re-segment. */
  function serializeSegments(segments: readonly string[]): string {
    return sigil + segments.map(quoteIfNeeded).join(':');
  }

  return { spec, readTokenAt, scanTokens, detectActiveToken, serializeSegments };
}
