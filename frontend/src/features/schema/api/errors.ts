/**
 * Schema Service refusals, typed.
 *
 * Every refusal the schema routes raise carries a `SCHEMA-0xx` code and a message that names
 * the cause and the way forward ("Deprecate and archive it instead"). The screens show that
 * message. They never replace it with a generic one and never show a blank toast: when the
 * server sent no text, the caller's own fallback is used, with the code beside it.
 */

import { ApiError } from '@/shared/api';

/** The codes a screen branches on. Others are shown by message alone. */
export const SCHEMA_ERRORS = {
  NOT_FOUND: 'SCHEMA-001',
  SYSTEM_RECORD: 'SCHEMA-007',
  SECOND_DRAFT: 'SCHEMA-021',
  SCOPE_RULE: 'SCHEMA-026',
  ATTRIBUTE_IMMUTABLE: 'SCHEMA-044',
  MAJOR_NOT_DEPRECATED: 'SCHEMA-050',
  STALE: 'SCHEMA-060',
  PRECONDITION_REQUIRED: 'SCHEMA-061',
  PUBLISH_RACE: 'SCHEMA-063',
  NO_NEW_VERSIONS: 'SCHEMA-064',
  PATH_TYPE_CHANGED: 'SCHEMA-065',
  FIELD_BUDGET: 'SCHEMA-067',
  UNMAPPABLE: 'SCHEMA-068',
  ONTOLOGY_NAMESPACE: 'SCHEMA-069',
  UNCLASSIFIED_CHANGE: 'SCHEMA-071',
  NO_CHANGE: 'SCHEMA-072',
  LAST_LIVE_MAJOR: 'SCHEMA-073',
  BASE_NOT_LIVE: 'SCHEMA-074',
  NOT_DELETABLE: 'SCHEMA-075',
  SOURCE_TAG: 'SCHEMA-076',
  INDEXING_UNKNOWN: 'SCHEMA-077',
  INDEXING_NOT_ALLOWED: 'SCHEMA-078',
  INDEXING_TURN_OFF: 'SCHEMA-079',
  LOOSE_BLOB_ON_CLOSED: 'SCHEMA-080',
} as const;

export type SchemaErrorCode = (typeof SCHEMA_ERRORS)[keyof typeof SCHEMA_ERRORS];

/** The schema service's own error code on a refusal (`SCHEMA-073`), or `null`. */
export function schemaErrorCode(error: unknown): string | null {
  return ApiError.isApiError(error) ? String(error.code) : null;
}

/** A refusal's HTTP status, or `null` for anything that is not an API error. */
export function schemaErrorStatus(error: unknown): number | null {
  return ApiError.isApiError(error) ? error.status : null;
}

/**
 * The text to show for a failed call: the server's message (or its first field-level one),
 * with its code. `fallback` is used only when the server sent no text at all.
 */
export function schemaErrorMessage(error: unknown, fallback: string): string {
  if (ApiError.isApiError(error)) {
    const fieldMessage = error.validationErrors?.find((item) => item.message)?.message;
    const text = (error.message || fieldMessage || '').trim() || fallback;
    const code = String(error.code || '');
    return code.startsWith('SCHEMA-') && !text.includes(code) ? `${text} (${code})` : text;
  }
  if (error instanceof Error && error.message.trim()) return error.message;
  return fallback;
}
