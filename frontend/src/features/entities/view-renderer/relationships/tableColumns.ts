/**
 * The columns of a `relationship-table`, as a pure model.
 *
 * ## Authored, not inferred
 *
 * `relationshipProfile.tableColumns` lists the columns in order, each with a SOURCE:
 *
 * | Source | The cell shows |
 * |---|---|
 * | `type` | the linked entity's type name, for a table that mixes types |
 * | `target` | a field of the linked entity (`counterpart.fields`, asked for by name) |
 * | `edge` | a field of the link (`metadata`) |
 * | `length` | the time between a start and an end field of the linked entity |
 * | `linked` | who made the link, and when |
 *
 * A profile with no `tableColumns` draws one `edge` column per `edgeFields` entry, which is
 * what the table drew before columns were authorable. Nothing else is added: the table
 * shows the name and what the author listed.
 *
 * ## One column, several fields
 *
 * A `target`, `edge` or `length` column names a LIST of fields and shows the first that has
 * a value. That is what lets one "Start" column serve a table of interviews (`startTime`),
 * stories (`startAt`) and events (`startsAt`) without three sparse columns, and without the
 * renderer guessing which field of a type means "start".
 *
 * ## Values are classified by SHAPE
 *
 * Same rule as edge values (`classifyEdgeValue`): no type rides the row, so a value is a
 * timecode, a date, a short tag or text by what it looks like. A timecode is a STRING in
 * `[hh:]mm:ss[.mmm]` form only. A bare number is never one, or `durationMinutes: 4` would
 * read as four seconds into the programme.
 */

import type { RelationshipSectionRow } from '../../api';
import { edgeTimeToSeconds } from '@/shared/utils/edgeTime';
import type { ViewRelationshipProfile, ViewTableColumn, ViewTableColumnSource } from '../types';
import { classifyEdgeValue, edgeColumns, type EdgeValueKind } from './relationshipSectionModel';

/** The contract's bounds, restated because nothing injects JSON-Schema limits. */
export const MAX_TABLE_COLUMNS = 12;
/** The section route's `targetFields` ceiling (`section_common.MAX_TARGET_FIELDS`). */
export const MAX_TARGET_FIELDS = 24;

const SOURCES: readonly ViewTableColumnSource[] = ['type', 'target', 'edge', 'length', 'linked'];
/** The sources whose value is read from named fields. */
const FIELD_SOURCES: readonly ViewTableColumnSource[] = ['target', 'edge', 'length'];

/** One column the table draws. */
export interface TableColumn {
  /** Stable React key and test handle: the source, its fields, and its position. */
  key: string;
  source: ViewTableColumnSource;
  /** Tried in order; the START fields on `length`. Empty on `type` and `linked`. */
  fields: readonly string[];
  /** `length` only: the END fields. */
  endFields: readonly string[];
  /** The authored header, or `null` when the renderer names the column itself. */
  label: string | null;
}

/** How one table cell renders. The edge kinds, plus the four a table adds. */
export type TableCellKind = EdgeValueKind | 'timecode' | 'duration' | 'type' | 'linked';

/**
 * One classified cell.
 *
 * `parts` carries raw strings like an edge cell's. `seconds` is set on `timecode` (the
 * position) and `duration` (the length), so the renderer formats and links without parsing
 * again.
 */
export interface TableCell {
  kind: TableCellKind;
  parts: readonly string[];
  seconds?: number;
}

const ABSENT: TableCell = { kind: 'absent', parts: [] };

/** `[hh:]mm:ss[.mmm]`: the form pipelines write a media position in. */
const TIMECODE = /^\d{1,3}:\d{2}(?::\d{2})?(?:\.\d+)?$/;

function fieldList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  for (const entry of value) {
    if (typeof entry !== 'string') continue;
    const name = entry.trim();
    if (name !== '') seen.add(name);
  }
  return [...seen];
}

/**
 * The columns a section's table draws, in authored order.
 *
 * Tolerant of a stored body of any age: an entry that is not a column (an unknown source,
 * a field source with no fields, a `length` with no end) is skipped rather than drawn as
 * an empty column. With no usable `tableColumns` the columns are the `edgeFields`.
 */
export function tableColumnsOf(
  profile: ViewRelationshipProfile | null,
  humanize: (field: string) => string
): TableColumn[] {
  const authored = profile?.tableColumns;
  const columns: TableColumn[] = [];
  if (Array.isArray(authored)) {
    for (const entry of authored as ViewTableColumn[]) {
      if (columns.length >= MAX_TABLE_COLUMNS) break;
      if (entry === null || typeof entry !== 'object' || !SOURCES.includes(entry.source)) continue;
      const reads = FIELD_SOURCES.includes(entry.source);
      const fields = reads ? fieldList(entry.fields) : [];
      const endFields = entry.source === 'length' ? fieldList(entry.endFields) : [];
      if (reads && fields.length === 0) continue;
      if (entry.source === 'length' && endFields.length === 0) continue;
      const label =
        typeof entry.label === 'string' && entry.label.trim() ? entry.label.trim() : null;
      columns.push({
        key: `${columns.length}:${entry.source}:${fields.join('|')}`,
        source: entry.source,
        fields,
        endFields,
        label,
      });
    }
  }
  if (columns.length > 0) return columns;
  return edgeColumns(profile, humanize).map((column, index) => ({
    key: `${index}:edge:${column.field}`,
    source: 'edge',
    fields: [column.field],
    endFields: [],
    label: null,
  }));
}

/**
 * The counterpart fields the section read must ask for: every name a `target` or `length`
 * column reads, once, in first-seen order, cut at the route's ceiling.
 */
export function targetFieldsOf(columns: readonly TableColumn[]): string[] {
  const names = new Set<string>();
  for (const column of columns) {
    if (column.source !== 'target' && column.source !== 'length') continue;
    for (const field of [...column.fields, ...column.endFields]) names.add(field);
  }
  return [...names].slice(0, MAX_TARGET_FIELDS);
}

/** One value of the linked entity or the link, classified by shape. */
export function classifyTableValue(value: unknown): TableCell {
  if (typeof value === 'string' && TIMECODE.test(value.trim())) {
    const seconds = edgeTimeToSeconds(value.trim());
    if (seconds !== null) return { kind: 'timecode', parts: [value.trim()], seconds };
  }
  return classifyEdgeValue(value);
}

function firstFilled(
  fields: readonly string[],
  source: Record<string, unknown> | null | undefined
): TableCell {
  for (const field of fields) {
    const cell = classifyTableValue(source?.[field]);
    if (cell.kind !== 'absent') return cell;
  }
  return ABSENT;
}

/** A start or end as seconds on its own scale: a media position, or an instant. */
function momentOf(cell: TableCell): { scale: 'media' | 'clock'; seconds: number } | null {
  if (cell.kind === 'timecode' && cell.seconds !== undefined) {
    return { scale: 'media', seconds: cell.seconds };
  }
  if (cell.kind === 'date') {
    const ms = Date.parse(cell.parts[0]);
    return Number.isNaN(ms) ? null : { scale: 'clock', seconds: ms / 1000 };
  }
  return null;
}

/**
 * The cell for one column on one row.
 *
 * `length` needs a start and an end on the SAME scale (two positions in a programme, or two
 * instants) with the end after the start. Anything else is absent: a length the table
 * cannot stand behind is not shown as zero.
 */
export function tableCellOf(row: RelationshipSectionRow, column: TableColumn): TableCell {
  switch (column.source) {
    case 'type': {
      const slug = row.counterpart.entityTypeId?.trim();
      return slug ? { kind: 'type', parts: [slug] } : ABSENT;
    }
    case 'linked':
      return { kind: 'linked', parts: [] };
    case 'edge':
      return firstFilled(column.fields, row.metadata);
    case 'target': {
      const cell = firstFilled(column.fields, row.counterpart.fields);
      // A number of the linked entity is a quantity, not a label: plain text, not a pill.
      return cell.kind === 'tag' && typeof valueOf(column.fields, row) === 'number'
        ? { kind: 'text', parts: cell.parts }
        : cell;
    }
    case 'length': {
      const start = momentOf(firstFilled(column.fields, row.counterpart.fields));
      const end = momentOf(firstFilled(column.endFields, row.counterpart.fields));
      if (start === null || end === null || start.scale !== end.scale) return ABSENT;
      const seconds = end.seconds - start.seconds;
      return seconds > 0 ? { kind: 'duration', parts: [], seconds } : ABSENT;
    }
    default:
      return ABSENT;
  }
}

function valueOf(fields: readonly string[], row: RelationshipSectionRow): unknown {
  for (const field of fields) {
    const value = row.counterpart.fields?.[field];
    if (value !== null && value !== undefined && value !== '') return value;
  }
  return undefined;
}

/**
 * The columns minus those that say nothing on the LOADED rows, when `hideEmpty` is on.
 *
 * - a field column no loaded row fills is dropped (it returns when a later page fills it);
 * - `type` is dropped while every loaded row is one type: the column would repeat one word;
 * - `linked` always has a value, so it always stays.
 *
 * With no rows nothing is judged: the section is on its empty state and draws no table.
 */
export function populatedTableColumns(
  columns: readonly TableColumn[],
  rows: readonly RelationshipSectionRow[],
  hideEmpty: boolean
): TableColumn[] {
  if (!hideEmpty || rows.length === 0) return [...columns];
  const types = new Set(rows.map((row) => row.counterpart.entityTypeId ?? ''));
  return columns.filter((column) => {
    if (column.source === 'linked') return true;
    if (column.source === 'type') return types.size > 1;
    return rows.some((row) => tableCellOf(row, column).kind !== 'absent');
  });
}

/**
 * Whether a column's short values draw as pills.
 *
 * Only when EVERY loaded value in it is short. A `role` column holding "host" and "partner
 * and Democratic strategist" would otherwise draw one as a pill and the next as a sentence,
 * and the same fact would look like two kinds of thing.
 */
export function columnDrawsTags(
  column: TableColumn,
  rows: readonly RelationshipSectionRow[]
): boolean {
  if (column.source !== 'edge' && column.source !== 'target') return false;
  return !rows.some((row) => tableCellOf(row, column).kind === 'text');
}
