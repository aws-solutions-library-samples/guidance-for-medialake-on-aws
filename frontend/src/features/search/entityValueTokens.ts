/**
 * Entity VALUE tokens (`#person:Name`, `@topic:Politics`) as chips, the way facet tokens are.
 *
 * A facet token (`@format:mp4`) leaves the box on Enter and becomes a staged chip; the next
 * Enter searches. Entity value tokens did neither: Enter searched at once with the token left
 * in the box, and after the search the token came back as text beside its own chip in the
 * results header. Two gestures that read the same behaved differently.
 *
 * The transport stays what the results route reads: entity tokens travel in `q`
 * (`compileEntityTokens`), facet values in `f`. Only the bar's presentation changes — these
 * helpers find the tokens, take them out of the text the reader edits, and put them back on
 * the query that is sent.
 *
 * Type names match case-insensitively and are written back as the tenant's type id, so
 * `#Person:…` and `@TOPIC:…` mean the same as their lower-case forms.
 */
import {
  ENTITY_TOKEN_SIGIL,
  MEDIA_TOKEN_SIGIL,
  scanEntityTokens,
  serializeEntityToken,
  type EntityTokenSigil,
} from './entityTokens';
import { nameKey } from './nameNormalization';

/** An entity value token held as a chip. `raw` is its canonical text, which is what is sent. */
export interface EntityValueToken {
  raw: string;
  sigil: EntityTokenSigil;
  typeId: string;
  /** The name or id after the colon, as the reader gave it. */
  value: string;
}

/** The tenant's type id for a typed type name, ignoring case; `null` when it is not a type. */
export function canonicalEntityType(name: string, typeIds: readonly string[]): string | null {
  const needle = name.trim().toLowerCase();
  if (!needle) return null;
  return typeIds.find((id) => id.toLowerCase() === needle) ?? null;
}

/** A canonical token for a type and value under a sigil. */
export function entityValueToken(
  sigil: EntityTokenSigil,
  typeId: string,
  value: string
): EntityValueToken {
  return { raw: serializeEntityToken({ type: typeId, value }, sigil), sigil, typeId, value };
}

interface Located extends EntityValueToken {
  start: number;
  end: number;
}

function locate(text: string, typeIds: readonly string[]): Located[] {
  const found: Located[] = [];
  for (const sigil of [ENTITY_TOKEN_SIGIL, MEDIA_TOKEN_SIGIL] as const) {
    for (const token of scanEntityTokens(text, sigil)) {
      const { type, value } = token.parts;
      if (!type || !value?.trim()) continue;
      const typeId = canonicalEntityType(type, typeIds);
      // An `@` token whose type is not an entity type is a FACET token (`@format:mp4`),
      // and a `#` one names nothing the tenant defines; both are left where they are.
      if (!typeId) continue;
      found.push({
        ...entityValueToken(sigil, typeId, value.trim()),
        start: token.start,
        end: token.end,
      });
    }
  }
  return found.sort((a, b) => a.start - b.start);
}

/**
 * The entity value token the caret is in or directly after, or `null`.
 *
 * "Directly after" is what Enter sees: the reader has just typed the last character of the
 * value. A caret past a space has left the token and is writing query text.
 */
export function entityValueTokenAt(
  text: string,
  caret: number,
  typeIds: readonly string[]
): Located | null {
  return locate(text, typeIds).find((t) => caret >= t.start && caret <= t.end) ?? null;
}

/** Take every entity value token out of `text`. The rest keeps its words, single-spaced. */
export function splitEntityValueTokens(
  text: string,
  typeIds: readonly string[]
): { text: string; tokens: EntityValueToken[] } {
  const located = locate(text, typeIds);
  let rest = text;
  for (const token of [...located].reverse()) {
    rest = rest.slice(0, token.start) + rest.slice(token.end);
  }
  return {
    text: rest.replace(/\s+/g, ' ').trim(),
    tokens: located.map(({ raw, sigil, typeId, value }) => ({ raw, sigil, typeId, value })),
  };
}

/** The query to send: the text, then each token once, in first-seen order. */
export function withEntityTokens(text: string, tokens: readonly EntityValueToken[]): string {
  const seen = new Set<string>();
  const raws: string[] = [];
  for (const token of tokens) {
    if (seen.has(token.raw)) continue;
    seen.add(token.raw);
    raws.push(token.raw);
  }
  return [text.trim(), ...raws].filter(Boolean).join(' ');
}

/*
  Names with spaces.

  The token grammar ends a value at whitespace unless it is quoted, which is right for
  `#person:Wendt election` (a name, then search words) and wrong for `#person:RT Kessler`, a name
  that happens to contain a space. Nobody types the quotes. So the words AFTER an unquoted
  entity token are offered to the name: while typing, the picker keeps looking them up as part
  of the name (`entityNameRunAt`); at Enter and at submit the longest run of words that is a
  KNOWN entity name joins the token (`absorbKnownNames`), and whatever is left stays search text.
*/

/** One word of a name: letters, digits and the punctuation names carry (`J.D.`, `O'Neil`). */
const NAME_WORD = /^[\p{L}\p{N}.'’-]+$/u;

export interface EntityNameRun {
  sigil: EntityTokenSigil;
  typeId: string;
  /** Where the token starts. */
  start: number;
  /** The caret: the run covers the token and the words typed after it. */
  end: number;
  /** The token's value followed by the words after it, as typed. */
  fragment: string;
}

/**
 * An unquoted entity value token followed, up to the caret, only by name words.
 *
 * `null` when the caret is inside the token itself (the plain grammar already covers that),
 * when anything but name words sits between the token and the caret, or when the token is
 * quoted (a quoted name is already whole).
 */
export function entityNameRunAt(
  text: string,
  caret: number,
  typeIds: readonly string[]
): EntityNameRun | null {
  const before = locate(text, typeIds).filter((t) => t.end < caret);
  const token = before[before.length - 1];
  if (!token || text.slice(token.start, token.end).includes('"')) return null;
  const between = text.slice(token.end, caret);
  if (!/^\s/.test(between)) return null;
  const words = between.trim() === '' ? [] : between.trim().split(/\s+/);
  if (!words.every((w) => NAME_WORD.test(w))) return null;
  return {
    sigil: token.sigil,
    typeId: token.typeId,
    start: token.start,
    end: caret,
    fragment: `${token.value}${between.replace(/\s+/g, ' ')}`,
  };
}

/**
 * Join the longest run of following words that is a known entity name onto each unquoted
 * entity token. `isKnown` answers from the names the picker has seen.
 *
 * Only runs of two or more words are tried: a one-word value is already what the token holds.
 */
export function absorbKnownNames(
  text: string,
  typeIds: readonly string[],
  isKnown: (name: string) => boolean
): string {
  let out = text;
  for (const token of [...locate(text, typeIds)].reverse()) {
    if (text.slice(token.start, token.end).includes('"')) continue;
    const rest = text.slice(token.end);
    const words: { word: string; end: number }[] = [];
    const wordRe = /\s+([^\s]+)/y;
    let offset = 0;
    for (;;) {
      wordRe.lastIndex = offset;
      const m = wordRe.exec(rest);
      if (!m || !NAME_WORD.test(m[1])) break;
      offset = wordRe.lastIndex;
      words.push({ word: m[1], end: token.end + offset });
    }
    for (let k = words.length; k >= 1; k -= 1) {
      const name = [token.value, ...words.slice(0, k).map((w) => w.word)].join(' ');
      if (!isKnown(name)) continue;
      const raw = entityValueToken(token.sigil, token.typeId, name).raw;
      out = out.slice(0, token.start) + raw + out.slice(words[k - 1].end);
      break;
    }
  }
  return out;
}

/**
 * Where a name picked from a run ends in `text`.
 *
 * The entity lane matches ANY of the words, so `#person:Wendt election` still offers Wendt;
 * picking it must not swallow `election`. The run is cut after the words that spell the
 * picked name (ignoring case and initials' periods); a name the words do not spell — a
 * prefix still being typed, `#person:Van` → "R.T. Kessler" — takes the whole run.
 */
export function nameRunEnd(text: string, run: EntityNameRun, name: string): number {
  const target = nameKey(name);
  const [head] = locate(text, [run.typeId]).filter((t) => t.start === run.start);
  if (!head) return run.end;
  let spelled = head.value;
  let end = head.end;
  if (nameKey(spelled) === target) return end;
  const wordRe = /\s+([^\s]+)/y;
  for (;;) {
    wordRe.lastIndex = end;
    const m = wordRe.exec(text);
    if (!m || wordRe.lastIndex > run.end) return run.end;
    spelled = `${spelled} ${m[1]}`;
    end = wordRe.lastIndex;
    if (nameKey(spelled) === target) return end;
  }
}
