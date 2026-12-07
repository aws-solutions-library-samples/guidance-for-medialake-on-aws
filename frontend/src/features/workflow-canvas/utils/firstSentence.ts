/**
 * Fallback text for node versions released before the manifest had `summary` and
 * `help`.
 *
 * - `firstSentence(description)`: the summary fallback. The header then clamps it to
 *   two lines with More.
 * - `helpFallback(description)`: the help-line fallback. The first sentence, cut at
 *   the last word boundary at or before 90 characters with "…" when it is longer, and
 *   a flag saying whether More has anything more to show.
 *
 * A sentence ends at `.`, `!` or `?` followed by whitespace or the end of the text.
 * These do not end one: `e.g.` and `i.e.` (and their capitalised forms), a dot
 * between digits (`1.5`), a dot inside backticks (`` `model.kind` ``), and an ellipsis
 * (`...`, `…`). A closing quote or bracket right after the stop stays with the
 * sentence (`'… the default.')`).
 */

/** The cap for a help line and a node summary, in characters after whitespace flattening. */
export const HELP_CAP = 90;

const ABBREVIATIONS = ['e.g.', 'i.e.', 'E.g.', 'I.e.', 'etc.', 'vs.', 'cf.'];

/** Collapse every run of whitespace to one space and trim, as the manifest gates measure. */
export function flattenWhitespace(text: string): string {
  return text.replace(/\s+/g, ' ').trim();
}

function endsWithAbbreviation(text: string, stopIndex: number): boolean {
  const upTo = text.slice(0, stopIndex + 1);
  return ABBREVIATIONS.some((abbr) => {
    if (!upTo.endsWith(abbr)) return false;
    const before = upTo.length - abbr.length - 1;
    // Only a whole word: "the.g." is not "e.g.".
    return before < 0 || /[\s(["'`]/.test(upTo[before]);
  });
}

/** The first sentence of `text`, whitespace flattened. The whole text when it has one sentence. */
export function firstSentence(text: string | null | undefined): string {
  const flat = flattenWhitespace(text ?? '');
  let inCode = false;
  for (let i = 0; i < flat.length; i++) {
    const ch = flat[i];
    if (ch === '`') {
      inCode = !inCode;
      continue;
    }
    if (inCode || (ch !== '.' && ch !== '!' && ch !== '?')) continue;

    if (ch === '.') {
      const prev = flat[i - 1] ?? '';
      const next = flat[i + 1] ?? '';
      // A decimal, an ellipsis, or a dot inside a word or a path.
      if (/\d/.test(prev) && /\d/.test(next)) continue;
      if (prev === '.' || next === '.') continue;
      if (endsWithAbbreviation(flat, i)) continue;
    }

    // Keep closing quotes and brackets that belong to the sentence.
    let end = i + 1;
    while (end < flat.length && /[)"'\]»”’]/.test(flat[end])) end += 1;
    if (end === flat.length || flat[end] === ' ') return flat.slice(0, end);
  }
  return flat;
}

export interface HelpFallback {
  /** The line to show: at most `cap` characters. */
  text: string;
  /** True when the description holds more than the line shows, so More has something to open. */
  hasMore: boolean;
}

/**
 * The help line for a parameter whose version declares no `help`: its first sentence,
 * cut at the last word boundary at or before `cap` characters with "…".
 */
export function helpFallback(description: string | null | undefined, cap = HELP_CAP): HelpFallback {
  const full = flattenWhitespace(description ?? '');
  const sentence = firstSentence(full);
  if (sentence.length <= cap) {
    return { text: sentence, hasMore: sentence.length < full.length };
  }
  // Leave room for the ellipsis; cut at the last space so no word is split.
  const room = sentence.slice(0, cap - 1);
  const lastSpace = room.lastIndexOf(' ');
  const cut = (lastSpace > 0 ? room.slice(0, lastSpace) : room).replace(/[\s,;:–—-]+$/, '');
  return { text: `${cut}…`, hasMore: true };
}
