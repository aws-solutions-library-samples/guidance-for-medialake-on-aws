/**
 * Prompt compare — split a prompt into the two things it is.
 *
 * `bodyToText` renders the segments as a Markdown document for the Monaco text
 * diff; `structureOf` reshapes everything else for the shared structured grid.
 * v2 content is a *list* of segments rather than three fixed slots, so a segment's
 * heading carries its id, role, and content type: two versions that reordered
 * their segments produce a readable move rather than one enormous rewritten
 * block, and a segment whose `contentType` changed shows it on the heading line.
 */

import type { ComparableContent, PromptSegment } from '../types';

/** Pretty-print a value as stable JSON; '' when empty/nullish. */
export function toPrettyJson(value: unknown): string {
  if (value === undefined || value === null) return '';
  if (Array.isArray(value) && value.length === 0) return '';
  if (typeof value === 'object' && Object.keys(value as object).length === 0) return '';
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

/**
 * The body of one segment, rendered as the text it actually contributes.
 *
 * A media or schema segment has no meaningful `templateBody`, so falling back to
 * the URL or the schema makes the diff show what changed instead of two empty
 * blocks.
 */
function segmentBody(segment: PromptSegment): string {
  const parts: string[] = [];
  if (segment.templateBody?.trim()) parts.push(segment.templateBody.trim());
  if (segment.mediaUrl) parts.push(`mediaUrl: ${segment.mediaUrl}`);
  if (segment.schemaRef) {
    const ref = segment.schemaRef;
    parts.push(`schemaRef: ${ref.blockId}@v${ref.major}`);
    if (segment.renderAs) parts.push(`renderAs: ${segment.renderAs}`);
  }
  if (segment.jsonSchema) parts.push(toPrettyJson(segment.jsonSchema));
  if (segment.entityRefs?.length) parts.push(toPrettyJson(segment.entityRefs));
  if (segment.conditional) parts.push(`conditional: ${segment.conditional}`);
  if (segment.cacheable) parts.push('cacheable: true');
  return parts.join('\n');
}

/**
 * The prompt BODY alone — its segments as a Markdown document — for Monaco.
 *
 * The compare dialog splits a prompt in two: the body is prose, and a
 * character-level text diff is how prose is read; everything else (slots,
 * variables, contract, invocation context, facets) is structure, and a
 * field-by-field grid is how structure is read. One document that folded both together
 * made a slot rename appear as a JSON blob rewrite.
 */
export function bodyToText(content: ComparableContent): string {
  const segments = content.segments ?? [];
  return segments
    .map((segment, index) => {
      const heading = `### ${index + 1}. ${segment.segmentId || '(unnamed)'} [${segment.role}/${segment.contentType}]`;
      return `${heading}\n${segmentBody(segment)}`;
    })
    .join('\n\n');
}

/** Everything in a prompt that is not body: the structured half for the grid. */
export function structureOf(content: ComparableContent): Record<string, unknown> {
  return {
    category: content.category ?? null,
    modalityIo: content.modalityIo ?? null,
    // Keyed by slot name so a renamed slot reads as remove + add, and a changed
    // slot reads under its own name rather than as `slots[2].maxLength`.
    slots: Object.fromEntries((content.slots ?? []).map((slot) => [slot.name, slot])),
    templateVariables: Object.fromEntries(
      (content.templateVariables ?? []).map((v) => [v.name, v])
    ),
    outputContract: content.outputContract ?? null,
    invocationContext: content.invocationContext ?? null,
  };
}
