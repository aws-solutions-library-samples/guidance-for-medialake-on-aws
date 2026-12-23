/**
 * Editing a `relationship-table`'s columns (`relationshipProfile.tableColumns`), as pure
 * list operations.
 *
 * ## Every operation returns a list the contract accepts
 *
 * The contract refuses a field column with no fields, a `length` with no end, a thirteenth
 * column and a seventh field. A form that could write any of those would hand the author a
 * structural error for a half-finished edit, so the operations here refuse the edit
 * instead: removing a column's last field is a no-op (remove the column), and adding past a
 * bound returns the list unchanged.
 *
 * ## One list, not two
 *
 * A table with no `tableColumns` draws one column per `edgeFields` entry. The editor shows
 * that as the starting list ({@link columnsForEditing}); the first edit writes
 * `tableColumns` and clears `edgeFields` ({@link profilePatchFor}), so the table never has
 * two places that say what its columns are.
 */

import type {
  ViewRelationshipProfile,
  ViewTableColumn,
  ViewTableColumnSource,
} from '@/features/entities/view-renderer';

/** The contract's bounds (`tableColumns.maxItems`, `fields.maxItems`). */
export const MAX_TABLE_COLUMNS = 12;
export const MAX_COLUMN_FIELDS = 6;
/** The contract's `label.maxLength`. */
export const MAX_COLUMN_LABEL = 40;

/**
 * The relationship endpoint that is not an entity type. A row whose counterpart is an
 * asset carries no entity fields, so its fields are never offered as table columns.
 */
export const ASSET_ENDPOINT_KIND = 'asset';

/** The linked types whose fields a table column can show: every one but the asset. */
export function entityCounterparts(types: readonly string[]): string[] {
  return types.filter((type) => type !== ASSET_ENDPOINT_KIND);
}

/** Sources that take no fields and make sense once per table. */
const SINGLETON_SOURCES: readonly ViewTableColumnSource[] = ['type', 'linked'];

/** The columns the editor starts from: the authored list, else the `edgeFields`. */
export function columnsForEditing(profile: ViewRelationshipProfile | undefined): ViewTableColumn[] {
  if (Array.isArray(profile?.tableColumns) && profile.tableColumns.length > 0) {
    return profile.tableColumns;
  }
  const fields = Array.isArray(profile?.edgeFields) ? profile.edgeFields : [];
  return fields
    .filter((field) => typeof field === 'string' && field.trim() !== '')
    .map((field) => ({ source: 'edge' as const, fields: [field] }));
}

/** The profile patch that stores a column list: an empty list clears the key. */
export function profilePatchFor(columns: readonly ViewTableColumn[]): {
  tableColumns: ViewTableColumn[] | null;
  edgeFields: null;
} {
  return { tableColumns: columns.length > 0 ? [...columns] : null, edgeFields: null };
}

/** Whether a `type` or `linked` column is already in the list. */
export function hasSingleton(
  columns: readonly ViewTableColumn[],
  source: ViewTableColumnSource
): boolean {
  return columns.some((column) => column.source === source);
}

/** Append a column. Unchanged at the bound, or for a second `type` / `linked`. */
export function addColumn(
  columns: readonly ViewTableColumn[],
  column: ViewTableColumn
): ViewTableColumn[] {
  if (columns.length >= MAX_TABLE_COLUMNS) return [...columns];
  if (SINGLETON_SOURCES.includes(column.source) && hasSingleton(columns, column.source)) {
    return [...columns];
  }
  return [...columns, column];
}

export function removeColumn(
  columns: readonly ViewTableColumn[],
  index: number
): ViewTableColumn[] {
  return columns.filter((_, i) => i !== index);
}

export function moveColumn(
  columns: readonly ViewTableColumn[],
  from: number,
  to: number
): ViewTableColumn[] {
  if (to < 0 || to >= columns.length || from < 0 || from >= columns.length) return [...columns];
  const next = [...columns];
  [next[from], next[to]] = [next[to], next[from]];
  return next;
}

/** Set or clear a column's header. A blank header removes the key. */
export function setColumnLabel(
  columns: readonly ViewTableColumn[],
  index: number,
  label: string
): ViewTableColumn[] {
  return columns.map((column, i) => {
    if (i !== index) return column;
    const text = label.slice(0, MAX_COLUMN_LABEL);
    const next: ViewTableColumn = { ...column, label: text };
    if (text.trim() === '') delete next.label;
    return next;
  });
}

/**
 * Replace a column's `fields` or `endFields`. Unchanged when the new list is empty or over
 * the bound: the contract requires at least one name, so the last one is not removable.
 */
export function setColumnFields(
  columns: readonly ViewTableColumn[],
  index: number,
  key: 'fields' | 'endFields',
  fields: readonly string[]
): ViewTableColumn[] {
  if (fields.length === 0 || fields.length > MAX_COLUMN_FIELDS) return [...columns];
  return columns.map((column, i) => (i === index ? { ...column, [key]: [...fields] } : column));
}

/** What a column is called in a control's accessible name: its header, else its first field. */
export function columnName(column: ViewTableColumn, sourceLabel: string): string {
  return column.label?.trim() || column.fields?.[0] || sourceLabel;
}
