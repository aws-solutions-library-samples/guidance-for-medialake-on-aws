/**
 * The link dialog's edge-field draft — what a person typed, and the `metadata` it becomes
 *. Pure, so the rules the server enforces
 * (`ENT_EDGE_METADATA_INVALID`) are mirrored and tested without a DOM.
 *
 * The server stays the authority. This only keeps the dialog from submitting a value the
 * contract refuses: a date that is not ISO-8601 at year, month or day precision, or a number
 * that does not parse. A blank input is NOT SET and is left out of the metadata — never sent
 * as `""`, which a closed vocabulary would refuse.
 */

import type { RelationshipEdgeField } from '../api';

/** What each input holds: text for text-like fields, a flag for a boolean. */
export type EdgeFieldDraft = Record<string, string | boolean>;

/** The field types rendered as a free-text input (with their own validation). */
const NUMBER_TYPES = new Set(['number', 'integer']);
const DATE_TYPES = new Set(['date', 'datetime', 'dateTime']);

/** How the dialog renders one field. */
export type EdgeFieldControl = 'select' | 'date' | 'number' | 'boolean' | 'text';

export function controlFor(field: RelationshipEdgeField): EdgeFieldControl {
  if (field.allowedValues && field.allowedValues.length > 0) return 'select';
  if (field.type === 'boolean') return 'boolean';
  if (NUMBER_TYPES.has(field.type)) return 'number';
  if (DATE_TYPES.has(field.type)) return 'date';
  return 'text';
}

const ISO_REDUCED_DATE = /^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$/;

/**
 * Whether `value` is an ISO-8601 calendar date at year, month or day precision — the
 * same dates the server accepts on an edge period (it also takes a time after a full date,
 * which this dialog never asks for).
 */
export function isIsoDate(value: string): boolean {
  const match = ISO_REDUCED_DATE.exec(value.trim());
  if (!match) return false;
  const month = match[2] === undefined ? 1 : Number(match[2]);
  const day = match[3] === undefined ? 1 : Number(match[3]);
  if (month < 1 || month > 12) return false;
  const lastDay = new Date(Date.UTC(Number(match[1]), month, 0)).getUTCDate();
  return day >= 1 && day <= lastDay;
}

/** The parsed number, or `null` when `value` is not one. */
function parseNumber(value: string, integer: boolean): number | null {
  const trimmed = value.trim();
  if (!/^[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?$/.test(trimmed)) return null;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) return null;
  if (integer && !Number.isInteger(parsed)) return null;
  return parsed;
}

/** Why one field's draft cannot be sent, as an error kind the dialog localizes. */
export type EdgeFieldError = 'date' | 'number';

export interface EdgeMetadataResult {
  metadata: Record<string, unknown>;
  /** Field name → why its value cannot be sent. Empty when every value can. */
  errors: Record<string, EdgeFieldError>;
}

/**
 * The link's `metadata` from the draft: only set values, each in the type its contract
 * declares. A select holding a value outside its vocabulary (a stale draft after the type
 * changed) is dropped rather than sent.
 */
export function edgeMetadataFromDraft(
  fields: readonly RelationshipEdgeField[],
  draft: EdgeFieldDraft
): EdgeMetadataResult {
  const metadata: Record<string, unknown> = {};
  const errors: Record<string, EdgeFieldError> = {};
  for (const field of fields) {
    const raw = draft[field.name];
    if (raw === undefined) continue;
    const control = controlFor(field);
    if (control === 'boolean') {
      if (raw === true) metadata[field.name] = true;
      continue;
    }
    if (typeof raw !== 'string') continue;
    const value = raw.trim();
    if (value === '') continue;
    if (control === 'select') {
      if (field.allowedValues?.includes(value)) metadata[field.name] = value;
    } else if (control === 'date') {
      if (isIsoDate(value)) metadata[field.name] = value;
      else errors[field.name] = 'date';
    } else if (control === 'number') {
      const parsed = parseNumber(value, field.type === 'integer');
      if (parsed === null) errors[field.name] = 'number';
      else metadata[field.name] = parsed;
    } else {
      metadata[field.name] = value;
    }
  }
  return { metadata, errors };
}
