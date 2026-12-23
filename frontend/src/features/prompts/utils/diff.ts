/**
 * Prompt compare — split a prompt into the two things it is.
 *
 * `bodyToText` is the prose a character-level text diff should read: the body (or,
 * for a segmentation prompt, the instructions and each definition's description).
 * `structureOf` reshapes everything else — variables, output, settings, definitions'
 * fields — for the shared structured grid, keyed by name so a rename reads as a
 * remove plus an add rather than a rewrite of a positional entry.
 *
 */

import type { PromptContent } from '../types';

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

/** The prompt's PROSE: the body, or the instructions plus definition descriptions. */
export function bodyToText(content: PromptContent): string {
  if (content.promptType === 'segmentation') {
    const chunks: string[] = [];
    if (content.instructions?.trim()) chunks.push(content.instructions.trim());
    for (const definition of content.definitions) {
      chunks.push(
        `### ${definition.id} [${definition.coverage}]\n${definition.description.trim()}`
      );
    }
    return chunks.join('\n\n');
  }
  return content.body ?? '';
}

function compactSettings(settings: Record<string, unknown> | null | undefined) {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(settings ?? {})) {
    if (value !== null && value !== undefined) out[key] = value;
  }
  return out;
}

/** Everything that is not prose, keyed for a field-by-field grid. */
export function structureOf(content: PromptContent): Record<string, unknown> {
  const variables: Record<string, unknown> = {};
  for (const variable of content.variables) {
    const { name, ...rest } = variable;
    variables[name] = Object.fromEntries(
      Object.entries(rest).filter(([, v]) => v !== null && v !== undefined && v !== '')
    );
  }
  const definitions: Record<string, unknown> = {};
  for (const definition of content.definitions) {
    const fields: Record<string, unknown> = {};
    for (const field of definition.fields) {
      const { name, ...rest } = field;
      fields[name] = Object.fromEntries(
        Object.entries(rest).filter(([, v]) => v !== null && v !== undefined && v !== '')
      );
    }
    definitions[definition.id] = {
      coverage: definition.coverage,
      ...(definition.referenceImages.length ? { referenceImages: definition.referenceImages } : {}),
      ...(definition.schemaBinding ? { schemaBinding: definition.schemaBinding } : {}),
      fields,
    };
  }
  return {
    promptType: content.promptType,
    produces: content.produces,
    cache: content.cache,
    variables,
    ...(content.output ? { output: content.output } : {}),
    ...(content.recommended?.model ? { recommendedModel: content.recommended.model } : {}),
    settings: compactSettings(content.recommended?.settings as Record<string, unknown>),
    ...(content.promptType === 'segmentation'
      ? {
          timeSource: content.timeSource,
          ...(content.segmentDuration ? { segmentDuration: content.segmentDuration } : {}),
          definitions,
        }
      : {}),
  };
}
