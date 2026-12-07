/**
 * Where a picked reference goes in a JSON parameter.
 *
 * Two shapes cover every JSON reference in the shipped pipelines:
 *
 *   whole value  the parameter IS the reference (600 of 663):
 *                  "outputTechnical": {{nodes.audio_proxy.output.proxy.technical}}
 *   embedded     the reference is a string inside a JSON object (63 of 663):
 *                  {"medialake": "{{nodes.pick.output.external_id}}"}
 *
 * So: an empty field, or one that is already a single reference, is REPLACED by
 * the new reference — and nothing else ever is. Otherwise the reference goes in at the caret — as-is when
 * the caret is inside a JSON string, wrapped in quotes when it is not, because a
 * bare `{{…}}` between two properties is not JSON and would leave the field
 * unparseable.
 */

import { isWholeReference } from '@/shared/components/editor';

export type JsonInsertion = { mode: 'replace'; text: string } | { mode: 'insert'; text: string };

/** Is `offset` inside a JSON string literal of `text`? */
export function insideJsonString(text: string, offset: number): boolean {
  let inString = false;
  for (let i = 0; i < offset && i < text.length; i++) {
    const ch = text[i];
    if (inString && ch === '\\') {
      i++; // skip the escaped character
      continue;
    }
    if (ch === '"') inString = !inString;
  }
  return inString;
}

export function jsonInsertion(
  text: string,
  cursorOffset: number | null,
  reference: string
): JsonInsertion {
  if (text.trim() === '' || isWholeReference(text)) {
    return { mode: 'replace', text: reference };
  }
  // An unknown caret must never cost the user their JSON: Monaco places the caret
  // at the start of a never-focused document, and inserting there is at worst a
  // parse error the editor shows and one undo removes. Replacing would be a loss.
  return insideJsonString(text, cursorOffset ?? 0)
    ? { mode: 'insert', text: reference }
    : { mode: 'insert', text: JSON.stringify(reference) };
}
