/**
 * ConditionalBranchRulesField
 *
 * Custom field renderer for the `conditional-branch` node's `branches` field.
 * Provides structured CRUD UI instead of raw JSON textarea editing.
 *
 * Each branch has: id (slug), label, field (dot-path), operator (1 of 13),
 * value (hidden for exists/notExists), value_type (optional).
 *
 * Rules:
 * - Duplicate `label` is blocked at save time (real-time indicator).
 * - Branch `id` must match `^[a-z0-9_-]{1,57}$`.
 * - Numeric operators (gt/gte/lt/lte) require a numeric value.
 * - `regex` operator is gated behind an "advanced" toggle and validated via
 *   `new RegExp(value)` on entry.
 * - The `default` output is non-deletable — it lives outside this array in
 *   the manifest's static outputs.
 *
 * @see extensions/nodes/conditional-branch/1.0.0/node-manifest.json
 */

import { useCallback, useMemo, useState } from 'react';
import {
  Plus,
  Trash2,
  ChevronUp,
  ChevronDown,
  AlertCircle,
  AlertTriangle,
  FlaskConical,
} from 'lucide-react';
import {
  Button,
  Input,
  Select,
  SelectItem,
  Switch,
  TextArea,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { detectShadows } from '../../utils/conditionalBranchShadow';
import { simulate, type SimulateResult } from '../../utils/conditionalBranchSimulator';

// Types

/** All 13 supported comparison operators. */
export type BranchOperator =
  | 'eq'
  | 'ne'
  | 'gt'
  | 'gte'
  | 'lt'
  | 'lte'
  | 'exists'
  | 'notExists'
  | 'contains'
  | 'startsWith'
  | 'endsWith'
  | 'in'
  | 'regex';

export type BranchValueType = 'string' | 'number' | 'boolean';

export interface BranchRule {
  id: string;
  label: string;
  field: string;
  operator: BranchOperator;
  /** Not required for exists/notExists. */
  value?: string;
  /** Optional coercion hint. */
  value_type?: BranchValueType;
}

// Constants

/** Operators that do NOT require a right-hand value. */
const VALUE_LESS_OPERATORS: BranchOperator[] = ['exists', 'notExists'];

/** Operators that require the value to be parseable as a number. */
const NUMERIC_OPERATORS: BranchOperator[] = ['gt', 'gte', 'lt', 'lte'];

const SLUG_PATTERN = /^[a-z0-9_-]{1,57}$/;

const MAX_BRANCHES = 20;

// Validation helpers

/** Returns an error string if the branch id is invalid, else null. */
function validateBranchId(id: string): string | null {
  if (!id) return 'CONDITIONAL_BRANCH.VALIDATION.ID_REQUIRED';
  if (!SLUG_PATTERN.test(id)) return 'CONDITIONAL_BRANCH.VALIDATION.ID_INVALID';
  return null;
}

/** Returns an error string if the operator+value combination is invalid, else null. */
function validateOperatorValue(operator: BranchOperator, value: string | undefined): string | null {
  if (VALUE_LESS_OPERATORS.includes(operator)) return null;
  if (!value || value.trim() === '') {
    return 'CONDITIONAL_BRANCH.VALIDATION.VALUE_REQUIRED';
  }
  if (NUMERIC_OPERATORS.includes(operator)) {
    if (isNaN(Number(value))) {
      return 'CONDITIONAL_BRANCH.VALIDATION.NUMERIC_VALUE_REQUIRED';
    }
  }
  if (operator === 'regex') {
    try {
      new RegExp(value);
    } catch {
      return 'CONDITIONAL_BRANCH.VALIDATION.INVALID_REGEX';
    }
  }
  return null;
}

/** Returns field-level errors for a branch rule. */
function validateBranch(
  branch: BranchRule,
  allBranches: BranchRule[],
  index: number
): BranchErrors {
  const errors: BranchErrors = {};

  const idError = validateBranchId(branch.id);
  if (idError) errors.id = idError;

  if (!branch.label || branch.label.trim() === '') {
    errors.label = 'CONDITIONAL_BRANCH.VALIDATION.LABEL_REQUIRED';
  } else {
    const duplicate = allBranches.some(
      (b, i) => i !== index && b.label.trim() === branch.label.trim()
    );
    if (duplicate) errors.label = 'CONDITIONAL_BRANCH.VALIDATION.LABEL_DUPLICATE';
  }

  if (!branch.field || branch.field.trim() === '') {
    errors.field = 'CONDITIONAL_BRANCH.VALIDATION.FIELD_REQUIRED';
  }

  const valueError = validateOperatorValue(branch.operator, branch.value);
  if (valueError) errors.value = valueError;

  return errors;
}

interface BranchErrors {
  id?: string;
  label?: string;
  field?: string;
  value?: string;
}

// Default branch factory

/**
 * The branch id names the output handle (`branch_{id}`) that edges attach to, so
 * it must be stable once an edge exists and unique within the node. It is
 * assigned here — `branch_1`, `branch_2`, … skipping any id the node already
 * holds (a loaded pipeline, a hand-authored template body) — and never asked
 * for. A module-wide counter was not enough: it restarted at 1 for a pipeline
 * whose saved branches were already `branch_1`, and two handles with one name
 * is an edge that points at both.
 */
function nextBranchId(existing: readonly BranchRule[]): string {
  const taken = new Set(existing.map((b) => b.id));
  for (let n = 1; ; n += 1) {
    const candidate = `branch_${n}`;
    if (!taken.has(candidate)) return candidate;
  }
}

function createDefaultBranch(existing: readonly BranchRule[]): BranchRule {
  return {
    id: nextBranchId(existing),
    label: '',
    field: '',
    operator: 'eq',
    value: '',
  };
}

/**
 * Stable client-side identity for a rendered branch row. Not the branch `id`:
 * that is user-editable, so keying on it would remount the row (and drop focus)
 * on every keystroke in the ID field. Not the array index: rows can be
 * reordered and removed, and per-row UI state keyed by index would stay at the
 * POSITION instead of following the branch.
 */
let _rowKeyCounter = 0;
function newRowKey(): string {
  _rowKeyCounter += 1;
  return `branch-row-${_rowKeyCounter}`;
}

// Props

export interface ConditionalBranchRulesFieldProps {
  /** Current array of branch rules (from fieldValues.branches). */
  value: BranchRule[];
  /** Called whenever the branch list changes (triggers dynamic handle recompute). */
  onChange: (branches: BranchRule[]) => void;
  /** Whether the field is disabled (form submitting). */
  disabled?: boolean;
  /** Whether the form was submitted (show all errors). */
  submitted?: boolean;
}

// Component

export function ConditionalBranchRulesField({
  value: branches,
  onChange,
  disabled = false,
  submitted = false,
}: ConditionalBranchRulesFieldProps) {
  const { t } = useI18n('workflows');

  /**
   * Row keys parallel to `branches`, permuted together with them by the
   * add/remove/move handlers. Any length mismatch from an external value
   * change falls back to fresh per-position keys.
   */
  const [rowKeyState, setRowKeyState] = useState<string[]>(() => branches.map(newRowKey));
  const rowKeys = branches.map((_, i) => rowKeyState[i] ?? `branch-row-ext-${i}`);

  /** Per-branch "show advanced" toggle (local UI state, not persisted), by row key. */
  const [advancedOpen, setAdvancedOpen] = useState<Record<string, boolean>>({});

  /** Per-branch "touched" map — show errors once user has interacted — by row key. */
  const [touchedMap, setTouchedMap] = useState<Record<string, Record<string, boolean>>>({});

  /** Conservative shadow / ordering warnings (recomputed when branches change). */
  const shadowWarnings = useMemo(() => detectShadows(branches), [branches]);

  // --- Test-payload simulator (client-side; no backend call) -----------------
  const [simOpen, setSimOpen] = useState(false);
  const [simInput, setSimInput] = useState('');
  const [simResult, setSimResult] = useState<SimulateResult | null>(null);
  const [simError, setSimError] = useState<string | null>(null);

  const handleSimulate = useCallback(() => {
    if (branches.length === 0) {
      setSimResult(null);
      setSimError('CONDITIONAL_BRANCH.SIMULATOR.NO_BRANCHES');
      return;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(simInput);
    } catch {
      setSimResult(null);
      setSimError('CONDITIONAL_BRANCH.SIMULATOR.INVALID_JSON');
      return;
    }
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
      setSimResult(null);
      setSimError('CONDITIONAL_BRANCH.SIMULATOR.INVALID_JSON');
      return;
    }
    setSimError(null);
    setSimResult(simulate(parsed as Record<string, unknown>, branches));
    logger.debug('[ConditionalBranchRulesField] Ran simulation', {
      branches: branches.length,
    });
  }, [branches, simInput]);

  // Mutations

  const handleAdd = useCallback(() => {
    if (branches.length >= MAX_BRANCHES) return;
    onChange([...branches, createDefaultBranch(branches)]);
    setRowKeyState([...rowKeys, newRowKey()]);
    logger.debug('[ConditionalBranchRulesField] Added branch', {
      total: branches.length + 1,
    });
  }, [branches, rowKeys, onChange]);

  const handleRemove = useCallback(
    (index: number) => {
      const next = branches.filter((_, i) => i !== index);
      onChange(next);
      const removedKey = rowKeys[index];
      setRowKeyState(rowKeys.filter((_, i) => i !== index));
      // Clean up local state for the removed row only; the remaining rows keep
      // theirs because it is keyed by row, not by position.
      setAdvancedOpen((prev) => {
        const copy = { ...prev };
        delete copy[removedKey];
        return copy;
      });
      setTouchedMap((prev) => {
        const copy = { ...prev };
        delete copy[removedKey];
        return copy;
      });
      logger.debug('[ConditionalBranchRulesField] Removed branch', { index });
    },
    [branches, rowKeys, onChange]
  );

  const handleMoveUp = useCallback(
    (index: number) => {
      if (index === 0) return;
      const next = [...branches];
      [next[index - 1], next[index]] = [next[index], next[index - 1]];
      onChange(next);
      const keys = [...rowKeys];
      [keys[index - 1], keys[index]] = [keys[index], keys[index - 1]];
      setRowKeyState(keys);
    },
    [branches, rowKeys, onChange]
  );

  const handleMoveDown = useCallback(
    (index: number) => {
      if (index === branches.length - 1) return;
      const next = [...branches];
      [next[index], next[index + 1]] = [next[index + 1], next[index]];
      onChange(next);
      const keys = [...rowKeys];
      [keys[index], keys[index + 1]] = [keys[index + 1], keys[index]];
      setRowKeyState(keys);
    },
    [branches, rowKeys, onChange]
  );

  const handleFieldChange = useCallback(
    (index: number, field: keyof BranchRule, val: string) => {
      const next = branches.map((b, i) => {
        if (i !== index) return b;
        const updated = { ...b, [field]: val };
        // Auto-clear value when switching to a value-less operator
        if (field === 'operator' && VALUE_LESS_OPERATORS.includes(val as BranchOperator)) {
          updated.value = undefined;
        }
        return updated;
      });
      onChange(next);
      // Mark this field as touched
      const rowKey = rowKeys[index];
      setTouchedMap((prev) => ({
        ...prev,
        [rowKey]: { ...(prev[rowKey] ?? {}), [field]: true },
      }));
    },
    [branches, rowKeys, onChange]
  );

  const toggleAdvanced = useCallback((rowKey: string) => {
    setAdvancedOpen((prev) => ({ ...prev, [rowKey]: !prev[rowKey] }));
  }, []);

  // Operator options (built from translation keys)

  const operatorOptions: { id: BranchOperator; name: string }[] = [
    { id: 'eq', name: t('CONDITIONAL_BRANCH.OPERATORS.EQ') },
    { id: 'ne', name: t('CONDITIONAL_BRANCH.OPERATORS.NE') },
    { id: 'gt', name: t('CONDITIONAL_BRANCH.OPERATORS.GT') },
    { id: 'gte', name: t('CONDITIONAL_BRANCH.OPERATORS.GTE') },
    { id: 'lt', name: t('CONDITIONAL_BRANCH.OPERATORS.LT') },
    { id: 'lte', name: t('CONDITIONAL_BRANCH.OPERATORS.LTE') },
    { id: 'exists', name: t('CONDITIONAL_BRANCH.OPERATORS.EXISTS') },
    { id: 'notExists', name: t('CONDITIONAL_BRANCH.OPERATORS.NOT_EXISTS') },
    { id: 'contains', name: t('CONDITIONAL_BRANCH.OPERATORS.CONTAINS') },
    { id: 'startsWith', name: t('CONDITIONAL_BRANCH.OPERATORS.STARTS_WITH') },
    { id: 'endsWith', name: t('CONDITIONAL_BRANCH.OPERATORS.ENDS_WITH') },
    { id: 'in', name: t('CONDITIONAL_BRANCH.OPERATORS.IN') },
    { id: 'regex', name: t('CONDITIONAL_BRANCH.OPERATORS.REGEX') },
  ];

  const valueTypeOptions: { id: BranchValueType; name: string }[] = [
    { id: 'string', name: t('CONDITIONAL_BRANCH.VALUE_TYPES.STRING') },
    { id: 'number', name: t('CONDITIONAL_BRANCH.VALUE_TYPES.NUMBER') },
    { id: 'boolean', name: t('CONDITIONAL_BRANCH.VALUE_TYPES.BOOLEAN') },
  ];

  const canAdd = branches.length < MAX_BRANCHES;

  // Render

  return (
    <div className="flex flex-col gap-3">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div className="flex flex-col gap-0.5">
          <span className="text-sm font-medium text-[var(--color-text)]">
            {t('CONDITIONAL_BRANCH.FIELD.LABEL')}
          </span>
          <span className="text-xs text-[var(--color-text-secondary)]">
            {t('CONDITIONAL_BRANCH.FIELD.DESCRIPTION')}
          </span>
        </div>
        <span className="text-xs text-[var(--color-text-secondary)]">
          {branches.length} / {MAX_BRANCHES}
        </span>
      </div>

      {/* Branch list */}
      <div className="flex flex-col gap-2">
        {branches.length === 0 && (
          <p className="text-xs text-[var(--color-text-secondary)] py-2 text-center">
            {t('CONDITIONAL_BRANCH.FIELD.EMPTY_HINT')}
          </p>
        )}

        {branches.map((branch, index) => {
          const errors = validateBranch(branch, branches, index);
          const rowKey = rowKeys[index];
          const touched = touchedMap[rowKey] ?? {};
          const showAllErrors = submitted;
          const isAdvanced = !!advancedOpen[rowKey];
          const needsValue = !VALUE_LESS_OPERATORS.includes(branch.operator);
          const isRegex = branch.operator === 'regex';

          return (
            <div
              key={rowKey}
              className="border border-[var(--surface-border)] rounded-lg bg-[var(--surface-bg)] p-3 flex flex-col gap-2"
            >
              {/* Row: reorder + label + id + delete */}
              <div className="flex items-start gap-2">
                {/* Reorder */}
                <div className="flex flex-col gap-0.5 pt-1 shrink-0">
                  <Button
                    size="sm"
                    variant="ghost"
                    isDisabled={disabled || index === 0}
                    onPress={() => handleMoveUp(index)}
                    aria-label={t('FORM.MOVE_UP')}
                    className="p-0.5 h-5 w-5 min-w-0"
                  >
                    <ChevronUp className="w-3 h-3" />
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    isDisabled={disabled || index === branches.length - 1}
                    onPress={() => handleMoveDown(index)}
                    aria-label={t('FORM.MOVE_DOWN')}
                    className="p-0.5 h-5 w-5 min-w-0"
                  >
                    <ChevronDown className="w-3 h-3" />
                  </Button>
                </div>

                {/* Label + ID */}
                <div className="flex-1 flex flex-col gap-2 min-w-0">
                  {/* Branch label */}
                  <div className="flex flex-col gap-0.5">
                    <label className="text-xs font-medium text-[var(--color-text)]">
                      {t('CONDITIONAL_BRANCH.BRANCH.LABEL')}
                      <span className="text-danger ml-1">*</span>
                    </label>
                    <Input
                      value={branch.label}
                      onChange={(val) => handleFieldChange(index, 'label', val)}
                      placeholder={t('CONDITIONAL_BRANCH.BRANCH.LABEL_PLACEHOLDER')}
                      disabled={disabled}
                      className={
                        (touched.label || showAllErrors) && errors.label ? 'border-danger' : ''
                      }
                      aria-label={t('CONDITIONAL_BRANCH.BRANCH.LABEL')}
                    />
                    {(touched.label || showAllErrors) && errors.label && (
                      <p className="text-xs text-danger flex items-center gap-1">
                        <AlertCircle className="w-3 h-3 shrink-0" />
                        {t(errors.label)}
                      </p>
                    )}
                  </div>

                  {/* Output handle — derived, not asked. The id is assigned on add
                      and names the handle edges attach to; showing it tells the
                      author which handle this branch is without inviting a rename
                      that would detach every connected edge. An invalid id can only
                      arrive from a hand-authored body, so it is still reported. */}
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    {t('CONDITIONAL_BRANCH.BRANCH.HANDLE_IS', { id: branch.id })}
                  </p>
                  {errors.id && (
                    <p className="text-xs text-danger flex items-center gap-1" role="alert">
                      <AlertCircle className="w-3 h-3 shrink-0" />
                      {t(errors.id)}
                    </p>
                  )}
                </div>

                {/* Delete button */}
                <Button
                  size="sm"
                  variant="danger"
                  isDisabled={disabled}
                  onPress={() => handleRemove(index)}
                  aria-label={t('CONDITIONAL_BRANCH.BRANCH.REMOVE')}
                  className="shrink-0 mt-5"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </Button>
              </div>

              {/* Field path */}
              <div className="flex flex-col gap-0.5">
                <label className="text-xs font-medium text-[var(--color-text)]">
                  {t('CONDITIONAL_BRANCH.BRANCH.FIELD_PATH')}
                  <span className="text-danger ml-1">*</span>
                </label>
                <Input
                  value={branch.field}
                  onChange={(val) => handleFieldChange(index, 'field', val)}
                  placeholder={t('CONDITIONAL_BRANCH.BRANCH.FIELD_PATH_PLACEHOLDER')}
                  disabled={disabled}
                  className={
                    (touched.field || showAllErrors) && errors.field ? 'border-danger' : ''
                  }
                  aria-label={t('CONDITIONAL_BRANCH.BRANCH.FIELD_PATH')}
                />
                {(touched.field || showAllErrors) && errors.field && (
                  <p className="text-xs text-danger flex items-center gap-1">
                    <AlertCircle className="w-3 h-3 shrink-0" />
                    {t(errors.field)}
                  </p>
                )}
              </div>

              {/* Operator + value row */}
              <div className="flex flex-col gap-2 sm:flex-row sm:items-start">
                {/* Operator */}
                <div className="flex flex-col gap-0.5 sm:w-44 shrink-0">
                  <label className="text-xs font-medium text-[var(--color-text)]">
                    {t('CONDITIONAL_BRANCH.BRANCH.OPERATOR')}
                  </label>
                  <Select
                    items={operatorOptions}
                    selectedKey={branch.operator}
                    onSelectionChange={(key) =>
                      handleFieldChange(index, 'operator', String(key ?? 'eq'))
                    }
                    aria-label={t('CONDITIONAL_BRANCH.BRANCH.OPERATOR')}
                  >
                    {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
                  </Select>
                </div>

                {/* Value — hidden for exists/notExists */}
                {needsValue && (
                  <div className="flex-1 flex flex-col gap-0.5">
                    <label className="text-xs font-medium text-[var(--color-text)]">
                      {t('CONDITIONAL_BRANCH.BRANCH.VALUE')}
                      <span className="text-danger ml-1">*</span>
                    </label>
                    <Input
                      value={branch.value ?? ''}
                      onChange={(val) => handleFieldChange(index, 'value', val)}
                      placeholder={
                        isRegex
                          ? t('CONDITIONAL_BRANCH.BRANCH.VALUE_REGEX_PLACEHOLDER')
                          : branch.operator === 'in'
                            ? t('CONDITIONAL_BRANCH.BRANCH.VALUE_IN_PLACEHOLDER')
                            : t('CONDITIONAL_BRANCH.BRANCH.VALUE_PLACEHOLDER')
                      }
                      disabled={disabled}
                      className={
                        (touched.value || showAllErrors) && errors.value ? 'border-danger' : ''
                      }
                      aria-label={t('CONDITIONAL_BRANCH.BRANCH.VALUE')}
                    />
                    {(touched.value || showAllErrors) && errors.value && (
                      <p className="text-xs text-danger flex items-center gap-1">
                        <AlertCircle className="w-3 h-3 shrink-0" />
                        {t(errors.value)}
                      </p>
                    )}
                    {isRegex && (
                      <p className="text-xs text-[var(--color-text-secondary)]">
                        {t('CONDITIONAL_BRANCH.BRANCH.REGEX_HINT')}
                      </p>
                    )}
                  </div>
                )}
              </div>

              {/* Advanced section toggle */}
              <div className="flex items-center gap-2">
                <Switch
                  isSelected={isAdvanced}
                  onChange={() => toggleAdvanced(rowKey)}
                  isDisabled={disabled}
                  aria-label={t('CONDITIONAL_BRANCH.BRANCH.ADVANCED_TOGGLE')}
                >
                  <span className="text-xs text-[var(--color-text-secondary)]">
                    {t('CONDITIONAL_BRANCH.BRANCH.ADVANCED_TOGGLE')}
                  </span>
                </Switch>
              </div>

              {/* Advanced: value_type */}
              {isAdvanced && (
                <div className="flex flex-col gap-0.5 pl-2 border-l-2 border-[var(--surface-border)]">
                  <label className="text-xs font-medium text-[var(--color-text)]">
                    {t('CONDITIONAL_BRANCH.BRANCH.VALUE_TYPE')}
                  </label>
                  <Select
                    items={[
                      { id: '__none__', name: t('CONDITIONAL_BRANCH.BRANCH.VALUE_TYPE_NONE') },
                      ...valueTypeOptions,
                    ]}
                    selectedKey={branch.value_type ?? '__none__'}
                    onSelectionChange={(key) => {
                      const val = String(key ?? '__none__');
                      handleFieldChange(index, 'value_type', val === '__none__' ? '' : val);
                    }}
                    aria-label={t('CONDITIONAL_BRANCH.BRANCH.VALUE_TYPE')}
                  >
                    {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
                  </Select>
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    {t('CONDITIONAL_BRANCH.BRANCH.VALUE_TYPE_HINT')}
                  </p>
                </div>
              )}
            </div>
          );
        })}
      </div>

      {/* Shadow / ordering warnings */}
      {shadowWarnings.length > 0 && (
        <div className="border border-warning/30 rounded-md bg-warning/10 p-2.5 flex flex-col gap-1.5">
          <div className="flex items-center gap-1.5">
            <AlertTriangle className="w-3.5 h-3.5 text-warning shrink-0" />
            <span className="text-xs font-medium text-[var(--color-text)]">
              {t('CONDITIONAL_BRANCH.SHADOW.HEADER')}
            </span>
          </div>
          <ul className="flex flex-col gap-1">
            {shadowWarnings.map((w) => {
              const earlierLabel = branches[w.earlierIndex]?.label?.trim();
              const laterLabel = branches[w.laterIndex]?.label?.trim();
              const message =
                earlierLabel && laterLabel
                  ? t('CONDITIONAL_BRANCH.SHADOW.ITEM', {
                      earlier: earlierLabel,
                      later: laterLabel,
                    })
                  : t('CONDITIONAL_BRANCH.SHADOW.ITEM_UNLABELED', {
                      earlier: w.earlierIndex + 1,
                      later: w.laterIndex + 1,
                    });
              return (
                <li
                  key={`${w.earlierIndex}-${w.laterIndex}`}
                  className="text-xs text-[var(--color-text-secondary)] pl-5"
                  title={w.reason}
                >
                  {message}
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {/* Add branch button */}
      <Button
        variant="primary"
        size="sm"
        isDisabled={disabled || !canAdd}
        onPress={handleAdd}
        className="self-start"
      >
        <Plus className="w-4 h-4" />
        {t('CONDITIONAL_BRANCH.FIELD.ADD_BRANCH')}
      </Button>

      {!canAdd && (
        <p className="text-xs text-[var(--color-text-secondary)]">
          {t('CONDITIONAL_BRANCH.FIELD.MAX_REACHED', { count: MAX_BRANCHES })}
        </p>
      )}

      {/* Default output note */}
      <div className="border border-[var(--surface-border)] rounded-md bg-[var(--surface-bg)] p-2.5 flex items-start gap-2">
        <AlertCircle className="w-3.5 h-3.5 text-[var(--color-text-secondary)] shrink-0 mt-0.5" />
        <p className="text-xs text-[var(--color-text-secondary)]">
          {t('CONDITIONAL_BRANCH.FIELD.DEFAULT_OUTPUT_NOTE')}
        </p>
      </div>

      {/* Test-payload simulator */}
      <div className="flex flex-col gap-2">
        <Switch
          isSelected={simOpen}
          onChange={() => setSimOpen((open) => !open)}
          isDisabled={disabled}
          aria-label={t('CONDITIONAL_BRANCH.SIMULATOR.TOGGLE')}
        >
          <span className="text-xs text-[var(--color-text-secondary)] flex items-center gap-1">
            <FlaskConical className="w-3.5 h-3.5" />
            {t('CONDITIONAL_BRANCH.SIMULATOR.TOGGLE')}
          </span>
        </Switch>

        {simOpen && (
          <div className="border border-[var(--surface-border)] rounded-lg bg-[var(--surface-bg)] p-3 flex flex-col gap-2">
            <div className="flex flex-col gap-0.5">
              <span className="text-xs font-medium text-[var(--color-text)]">
                {t('CONDITIONAL_BRANCH.SIMULATOR.TITLE')}
              </span>
              <span className="text-xs text-[var(--color-text-secondary)]">
                {t('CONDITIONAL_BRANCH.SIMULATOR.DESCRIPTION')}
              </span>
            </div>

            <div className="flex flex-col gap-0.5">
              <label className="text-xs font-medium text-[var(--color-text)]">
                {t('CONDITIONAL_BRANCH.SIMULATOR.PAYLOAD_LABEL')}
              </label>
              <TextArea
                value={simInput}
                onChange={setSimInput}
                placeholder={t('CONDITIONAL_BRANCH.SIMULATOR.PAYLOAD_PLACEHOLDER')}
                disabled={disabled}
                rows={4}
                aria-label={t('CONDITIONAL_BRANCH.SIMULATOR.PAYLOAD_LABEL')}
                className="font-mono"
              />
            </div>

            <Button
              variant="default"
              size="sm"
              isDisabled={disabled}
              onPress={handleSimulate}
              className="self-start"
            >
              {t('CONDITIONAL_BRANCH.SIMULATOR.RUN')}
            </Button>

            {simError && (
              <p className="text-xs text-danger flex items-center gap-1">
                <AlertCircle className="w-3 h-3 shrink-0" />
                {t(simError)}
              </p>
            )}

            {simResult && (
              <div className="flex flex-col gap-1.5">
                <p className="text-xs font-medium text-[var(--color-text)]">
                  {simResult.matched === 'default'
                    ? t('CONDITIONAL_BRANCH.SIMULATOR.RESULT_DEFAULT')
                    : t('CONDITIONAL_BRANCH.SIMULATOR.RESULT_MATCHED', {
                        branch:
                          branches
                            .find((b) => `branch_${b.id}` === simResult.matched)
                            ?.label?.trim() || simResult.matched.replace(/^branch_/, ''),
                      })}
                </p>
                <div className="flex flex-col gap-0.5">
                  <span className="text-xs text-[var(--color-text-secondary)]">
                    {t('CONDITIONAL_BRANCH.SIMULATOR.PER_BRANCH_HEADER')}
                  </span>
                  {simResult.perBranch.map((r) => {
                    const branchName = branches.find((b) => b.id === r.id)?.label?.trim() || r.id;
                    return (
                      <div key={r.id} className="text-xs flex items-center gap-1.5 pl-2">
                        <span
                          className={
                            r.matched
                              ? 'text-success font-medium'
                              : 'text-[var(--color-text-secondary)]'
                          }
                        >
                          {r.matched
                            ? t('CONDITIONAL_BRANCH.SIMULATOR.MATCHED')
                            : t('CONDITIONAL_BRANCH.SIMULATOR.NOT_MATCHED')}
                        </span>
                        <span className="text-[var(--color-text-secondary)]">{branchName}</span>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

export default ConditionalBranchRulesField;
