/**
 * The columns of a `relationship-table`: an ordered list the author adds to, reorders,
 * renames and removes from.
 *
 * ## Adding always yields a whole column
 *
 * The contract refuses a column that reads fields and names none. So "Add a column" is a
 * list of finished choices rather than a blank row: the linked item's type, who linked it,
 * and one entry per field of the linked item and per field of the link. Picking one appends
 * a column that is already valid; further fields ("or else this one") are added on the
 * column itself. A length needs a start AND an end, so it has its own two-picker row that
 * writes nothing until both are chosen.
 *
 * ## A column's last field is not removable
 *
 * `setColumnFields` refuses the empty list. Removing the column is the control for that,
 * and it is on the same card.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Input, Select, SelectItem } from '@/shared/components/ui/primitives';
import type {
  ViewSectionDefinition,
  ViewTableColumn,
  ViewTableColumnSource,
} from '@/features/entities/view-renderer';
import type { FieldOption } from '../../model/fieldCatalog';
import { inspectorPathForFinding, type AnchoredFinding } from '../../model/findings';
import {
  MAX_COLUMN_LABEL,
  MAX_TABLE_COLUMNS,
  addColumn,
  columnName,
  columnsForEditing,
  hasSingleton,
  moveColumn,
  profilePatchFor,
  removeColumn,
  setColumnFields,
  setColumnLabel,
} from '../../model/tableColumns';
import { ControlLabel, Field, FieldPicker, FieldRowList, Hint } from './InspectorControls';

/** Decorative glyphs, `aria-hidden` at every use. */
const UP_GLYPH = '\u2191';
const DOWN_GLYPH = '\u2193';
const REMOVE_GLYPH = '\u2715';

/** Under a list of alternatives: a name the linked types here do not have is not an error. */
const ALTERNATIVES_NOTE = 'VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_FIELDS_UNRESOLVED';

const SOURCE_KEYS: Record<ViewTableColumnSource, string> = {
  type: 'VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_SOURCE_TYPE',
  target: 'VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_SOURCE_TARGET',
  edge: 'VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_SOURCE_EDGE',
  length: 'VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_SOURCE_LENGTH',
  linked: 'VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_SOURCE_LINKED',
};

export interface TableColumnsEditorProps {
  section: ViewSectionDefinition;
  /** The linked types' fields, or `null` when they could not be read. */
  targetOptions: FieldOption[] | null;
  /** The link's declared fields, or `null` when the catalog does not list them. */
  edgeOptions: FieldOption[] | null;
  /**
   * This section's findings. A `target` or `length` column's field list that no installed
   * type declares is reported against `relationshipProfile.tableColumns.<n>.fields` (or
   * `.endFields`); each is drawn under the list it is about.
   */
  findings?: readonly AnchoredFinding[];
  onSetProfile: (sectionId: string, patch: Record<string, unknown>) => void;
}

export function TableColumnsEditor({
  section,
  targetOptions,
  edgeOptions,
  findings = [],
  onSetProfile,
}: TableColumnsEditorProps) {
  const { t } = useI18n('entities');
  const columns = columnsForEditing(section.relationshipProfile);
  const write = (next: ViewTableColumn[]) => onSetProfile(section.id, profilePatchFor(next));
  const full = columns.length >= MAX_TABLE_COLUMNS;

  const addItems = [
    ...(hasSingleton(columns, 'type')
      ? []
      : [{ id: 'type', label: t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_ADD_TYPE') }]),
    ...(targetOptions ?? []).map((option) => ({
      id: `target:${option.name}`,
      label: t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_ADD_TARGET', { field: option.name }),
    })),
    ...(edgeOptions ?? []).map((option) => ({
      id: `edge:${option.name}`,
      label: t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_ADD_EDGE', { field: option.name }),
    })),
    ...(hasSingleton(columns, 'linked')
      ? []
      : [{ id: 'linked', label: t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_ADD_LINKED') }]),
  ];

  const addByKey = (key: string) => {
    if (key === 'type' || key === 'linked') {
      write(addColumn(columns, { source: key }));
      return;
    }
    const [source, ...rest] = key.split(':');
    const field = rest.join(':');
    if ((source === 'target' || source === 'edge') && field !== '') {
      write(addColumn(columns, { source, fields: [field] }));
    }
  };

  return (
    <div className="space-y-1.5" data-testid="inspector-table-columns">
      <ControlLabel>{t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMNS_FIELD')}</ControlLabel>
      <Hint testId="inspector-table-columns-hint">
        {t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMNS_HINT')}
      </Hint>
      {columns.length === 0 ? (
        <Hint testId="inspector-table-columns-empty">
          {t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMNS_EMPTY')}
        </Hint>
      ) : (
        <ol className="space-y-1.5">
          {columns.map((column, index) => {
            const sourceLabel = t(SOURCE_KEYS[column.source] ?? SOURCE_KEYS.edge);
            const name = columnName(column, sourceLabel);
            const options = column.source === 'edge' ? edgeOptions : targetOptions;
            return (
              <li
                // Keyed by POSITION: a key built from the header would change on every
                // keystroke in it and remount the input mid-word.
                key={index}
                className="space-y-1.5 rounded border border-[var(--surface-border)] bg-[var(--surface-bg)] p-1.5"
                data-testid={`inspector-table-column-${index}`}
                data-column-source={column.source}
              >
                <div className="flex items-center gap-1">
                  <span className="flex-1 truncate text-[10px] font-semibold text-text">
                    {`${index + 1}. ${sourceLabel}`}
                  </span>
                  <Button
                    variant="ghost"
                    onPress={() => write(moveColumn(columns, index, index - 1))}
                    isDisabled={index === 0}
                    aria-label={t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_UP', { column: name })}
                    data-testid={`inspector-table-column-up-${index}`}
                  >
                    <span aria-hidden="true">{UP_GLYPH}</span>
                  </Button>
                  <Button
                    variant="ghost"
                    onPress={() => write(moveColumn(columns, index, index + 1))}
                    isDisabled={index === columns.length - 1}
                    aria-label={t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_DOWN', { column: name })}
                    data-testid={`inspector-table-column-down-${index}`}
                  >
                    <span aria-hidden="true">{DOWN_GLYPH}</span>
                  </Button>
                  <Button
                    variant="ghost"
                    onPress={() => write(removeColumn(columns, index))}
                    aria-label={t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_REMOVE', { column: name })}
                    data-testid={`inspector-table-column-remove-${index}`}
                  >
                    <span aria-hidden="true">{REMOVE_GLYPH}</span>
                  </Button>
                </div>
                <Input
                  label={t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_LABEL_FIELD')}
                  value={column.label ?? ''}
                  maxLength={MAX_COLUMN_LABEL}
                  onChange={(value: string) => write(setColumnLabel(columns, index, value))}
                  data-testid={`inspector-table-column-label-${index}`}
                />
                {column.source === 'target' || column.source === 'edge' ? (
                  <FieldRowList
                    label={t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_FIELDS_FIELD')}
                    options={options}
                    values={column.fields ?? []}
                    onChange={(next) => write(setColumnFields(columns, index, 'fields', next))}
                    testId={`inspector-table-column-fields-${index}`}
                    // A link's fields are each checked at save. A linked item's are
                    // alternatives: one that the linked types have is enough.
                    unresolvedKey={column.source === 'target' ? ALTERNATIVES_NOTE : undefined}
                  />
                ) : null}
                {column.source === 'target' ? (
                  <ColumnFindings findings={findingsAt(findings, index, 'fields')} index={index} />
                ) : null}
                {column.source === 'length' ? (
                  <>
                    <FieldRowList
                      label={t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_START_FIELDS_FIELD')}
                      options={targetOptions}
                      values={column.fields ?? []}
                      onChange={(next) => write(setColumnFields(columns, index, 'fields', next))}
                      testId={`inspector-table-column-fields-${index}`}
                      unresolvedKey={ALTERNATIVES_NOTE}
                    />
                    <ColumnFindings
                      findings={findingsAt(findings, index, 'fields')}
                      index={index}
                    />
                    <FieldRowList
                      label={t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_END_FIELDS_FIELD')}
                      options={targetOptions}
                      values={column.endFields ?? []}
                      onChange={(next) => write(setColumnFields(columns, index, 'endFields', next))}
                      testId={`inspector-table-column-end-fields-${index}`}
                      unresolvedKey={ALTERNATIVES_NOTE}
                    />
                    <ColumnFindings
                      findings={findingsAt(findings, index, 'endFields')}
                      index={index}
                      end
                    />
                  </>
                ) : null}
              </li>
            );
          })}
        </ol>
      )}

      {full ? (
        <Hint testId="inspector-table-columns-full">
          {t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMNS_FULL', { max: MAX_TABLE_COLUMNS })}
        </Hint>
      ) : (
        <>
          {addItems.length > 0 ? (
            <Field testId="inspector-table-column-add">
              {/* A command, not a value: picking appends a column and the control goes back
                  to empty, so `selectedKey` stays uncontrolled (same as `FieldRowList`). */}
              <Select
                label={t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_ADD')}
                items={addItems}
                selectedKey={undefined}
                onSelectionChange={(key) => {
                  if (key != null) addByKey(String(key));
                }}
              >
                {(item: { id: string; label: string }) => (
                  <SelectItem id={item.id}>{item.label}</SelectItem>
                )}
              </Select>
            </Field>
          ) : null}
          {targetOptions === null ? (
            <Hint testId="inspector-table-columns-target-unknown">
              {t('VIEW_BUILDER.INSPECTOR.TARGET_FIELDS_UNKNOWN')}
            </Hint>
          ) : targetOptions.length > 0 ? (
            <LengthColumnAdder
              options={targetOptions}
              onAdd={(start, end) =>
                write(addColumn(columns, { source: 'length', fields: [start], endFields: [end] }))
              }
            />
          ) : null}
          {edgeOptions === null ? (
            <EdgeNameAdder
              onAdd={(field) => write(addColumn(columns, { source: 'edge', fields: [field] }))}
            />
          ) : null}
        </>
      )}
    </div>
  );
}

/** The findings the server addressed to one column's field list. */
function findingsAt(
  findings: readonly AnchoredFinding[],
  index: number,
  key: 'fields' | 'endFields'
): AnchoredFinding[] {
  const path = `relationshipProfile.tableColumns.${index}.${key}`;
  return findings.filter((finding) => inspectorPathForFinding(finding) === path);
}

/**
 * Findings beside the list they are about. A warning (the list names nothing any INSTALLED
 * linked type declares, `ENTITYVIEW-050`) uses the warning tokens and never disables
 * anything: it is an advisory, so Publish stays available. A blocking finding
 * (`ENTITYVIEW-049`) uses the error tokens. The text is the server's, as in the issues list.
 */
function ColumnFindings({
  findings,
  index,
  end = false,
}: {
  findings: readonly AnchoredFinding[];
  index: number;
  end?: boolean;
}) {
  if (findings.length === 0) return null;
  return (
    <ul
      className="space-y-1"
      data-testid={`inspector-table-column-${end ? 'end-' : ''}findings-${index}`}
    >
      {findings.map((finding) => (
        <li
          key={`${finding.code}-${finding.field}-${finding.rule}`}
          role="note"
          className={
            finding.severity === 'blocking'
              ? 'rounded border border-status-error-text bg-status-error-bg p-1 text-micro-1 text-status-error-text'
              : 'rounded border border-status-warning-text bg-status-warning-bg p-1 text-micro-1 text-status-warning-text'
          }
          data-testid={`inspector-table-column-finding-${finding.code}`}
          data-severity={finding.severity}
        >
          {finding.message}
        </li>
      ))}
    </ul>
  );
}

/** The two pickers a length needs. Nothing is written until both are chosen. */
function LengthColumnAdder({
  options,
  onAdd,
}: {
  options: FieldOption[];
  onAdd: (start: string, end: string) => void;
}) {
  const { t } = useI18n('entities');
  const [start, setStart] = useState<string | null>(null);
  const [end, setEnd] = useState<string | null>(null);
  return (
    <div className="space-y-1.5" data-testid="inspector-table-column-length">
      <FieldPicker
        label={t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_LENGTH_START')}
        options={options}
        value={start}
        onChange={setStart}
        testId="inspector-table-column-length-start"
      />
      <FieldPicker
        label={t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_LENGTH_END')}
        options={options}
        value={end}
        onChange={setEnd}
        testId="inspector-table-column-length-end"
      />
      <Button
        variant="ghost"
        isDisabled={start === null || end === null || start === end}
        onPress={() => {
          if (start === null || end === null) return;
          onAdd(start, end);
          setStart(null);
          setEnd(null);
        }}
        data-testid="inspector-table-column-length-add"
      >
        {t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_LENGTH_ADD')}
      </Button>
      <Hint testId="inspector-table-column-length-hint">
        {t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_LENGTH_HINT')}
      </Hint>
    </div>
  );
}

/**
 * A typed link-field name, for a relationship whose catalog entry lists no fields. A name
 * the link does not carry is refused at save (`ENTITYVIEW-028`), as it is for `edgeFields`.
 */
function EdgeNameAdder({ onAdd }: { onAdd: (field: string) => void }) {
  const { t } = useI18n('entities');
  const [name, setName] = useState('');
  return (
    <div className="space-y-1.5" data-testid="inspector-table-column-edge-name">
      <Input
        label={t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_EDGE_NAME')}
        value={name}
        onChange={(value: string) => setName(value)}
        data-testid="inspector-table-column-edge-name-input"
      />
      <Button
        variant="ghost"
        isDisabled={name.trim() === ''}
        onPress={() => {
          onAdd(name.trim());
          setName('');
        }}
        data-testid="inspector-table-column-edge-name-add"
      >
        {t('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_EDGE_ADD')}
      </Button>
      <Hint testId="inspector-table-column-edge-name-hint">
        {t('VIEW_BUILDER.INSPECTOR.EDGE_FIELDS_HINT')}
      </Hint>
    </div>
  );
}
