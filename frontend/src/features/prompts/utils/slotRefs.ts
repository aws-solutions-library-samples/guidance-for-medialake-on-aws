/**
 * Slot-reference scanning.
 *
 * `{{name}}` in a segment body (or a media URL) is a *slot* reference, resolved at
 * render time. Collecting them lets the editor tell an author two things the backend
 * only reports at publish: a slot they declared but never referenced, and a
 * reference with no matching declaration — the second of which compiles to a literal
 * `{{name}}` in the prompt text, which is the kind of bug that reaches a model
 * before it reaches a human.
 *
 * Template variables are deliberately not scanned: they substitute by JSON pointer
 * into the content tree, not by `{{...}}` marker, so they never appear in a body.
 */

import type { PromptSegment } from '../types';

/**
 * `{{ name }}` with optional surrounding whitespace.
 *
 * Only identifier-shaped names match. Anything else (a filter expression, a dotted
 * path) is not a slot the backend would bind, so counting it as a reference would
 * produce a false "undeclared slot" warning the author cannot act on.
 */
const SLOT_REFERENCE = /\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}/g;

/** Every slot name referenced by any segment body or media URL. */
export function collectSlotReferences(segments: readonly PromptSegment[]): Set<string> {
  const found = new Set<string>();
  for (const segment of segments) {
    scanInto(segment.templateBody, found);
    scanInto(segment.mediaUrl, found);
    for (const ref of segment.entityRefs ?? []) {
      scanInto(ref.mediaUrl, found);
      scanInto(ref.description, found);
    }
  }
  return found;
}

function scanInto(text: string | null | undefined, into: Set<string>): void {
  if (!text) return;
  // `matchAll` on a fresh iterator each call — the /g regex's `lastIndex` is not
  // shared across calls when used this way.
  for (const match of text.matchAll(SLOT_REFERENCE)) {
    if (match[1]) into.add(match[1]);
  }
}
