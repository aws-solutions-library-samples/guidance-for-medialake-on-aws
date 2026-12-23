import { memo, useEffect, useMemo } from 'react';
import { clsx } from 'clsx';
import { AlertTriangle, Check, Lock, Pencil, X } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  Button,
  Input,
  Select,
  SelectItem,
  Switch,
  TextArea,
  toast,
} from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import type {
  MarkerBar,
  MarkerEditabilityState,
  MarkerFieldDescriptor,
  SegmentItem,
} from '../../../api/segments';
import {
  asStaleBase,
  segmentFieldErrors,
  useSaveMarkerEdit,
  type SegmentDestination,
  type SegmentFieldValue,
} from '../../../api/segment-write';
import type { MarkerSelection } from '../../../store/assetDetailStore';
import { useSegmentEditorGuard } from '../../../context/SegmentEditorGuardContext';
import { fieldLabel, fmtMs, humanizeFieldKey, type RowDisplay } from './segment-model';
import { useNamespaceFieldDisplay } from '../../../api/namespace-catalog';
import { useAssetTimeFormat } from '../../../hooks/useAssetTimeFormat';
import { useMarkerEditorSession, type MarkerEditorSession } from './useMarkerEditorSession';

const SUPPORTED_TYPES = new Set([
  'string',
  'text',
  'number',
  'integer',
  'boolean',
  'select',
  'enum',
]);

type Draft = Record<string, SegmentFieldValue>;

function compatibilityDescriptors(bar: MarkerBar): MarkerFieldDescriptor[] {
  return bar.editableFields.map((name) => ({
    name,
    displayName: humanizeFieldKey(name),
    type: 'string',
    required: false,
    // No descriptor names the field's catalog type here, so no field is drawn multiline: the
    // service marks `text` fields multiline in the descriptors it sends.
    multiline: false,
    constraints: {},
  }));
}

function markerFieldDescriptors(bar: MarkerBar): MarkerFieldDescriptor[] {
  return bar.editability?.fields?.length ? bar.editability.fields : compatibilityDescriptors(bar);
}

function markerEditabilityState(bar: MarkerBar): MarkerEditabilityState {
  if (bar.editability?.state) return bar.editability.state;
  return bar.editable && bar.editableFields.length > 0 ? 'editable' : 'schema_readonly';
}

function supportsField(field: MarkerFieldDescriptor): boolean {
  if (field.supported === false || field.readOnly === true) return false;
  const type = field.type.toLowerCase();
  return (
    SUPPORTED_TYPES.has(type) ||
    !!field.enum ||
    !!field.constraints?.enum ||
    !!field.constraints?.options
  );
}

const REASON_KEYS: Record<Exclude<MarkerEditabilityState, 'editable'>, string> = {
  no_grant: 'DETAIL.SHELL.SEGMENTS.EDIT_REASON_NO_GRANT',
  schema_readonly: 'DETAIL.SHELL.SEGMENTS.EDIT_REASON_SCHEMA_READONLY',
  schema_unavailable: 'DETAIL.SHELL.SEGMENTS.EDIT_REASON_SCHEMA_UNAVAILABLE',
  unsupported_controls: 'DETAIL.SHELL.SEGMENTS.EDIT_REASON_UNSUPPORTED',
};

export function MarkerInspection({
  bar,
  selection,
  onEdit,
}: {
  bar: MarkerBar;
  selection: MarkerSelection;
  onEdit: () => void;
}) {
  const { t } = useI18n(['assets']);
  const formatTime = useAssetTimeFormat(selection.assetId, fmtMs);
  const descriptors = markerFieldDescriptors(bar);
  const projectedState = markerEditabilityState(bar);
  const state =
    projectedState === 'editable' && !descriptors.some(supportsField)
      ? 'unsupported_controls'
      : projectedState;
  const canEdit = state === 'editable';

  return (
    <div
      className="mx-1 mb-1 flex items-center justify-between gap-2 rounded-md border border-border bg-surface/60 p-2"
      data-testid="marker-inspection"
    >
      <div className="min-w-0">
        <p className="truncate text-[10px] font-semibold text-text">
          {t('DETAIL.SHELL.SEGMENTS.INSPECTING_SEGMENT', { time: formatTime(selection.startMs) })}
        </p>
        <p className="text-[9px] text-text-tertiary">
          {bar.alias === 'candidate'
            ? t('DETAIL.SHELL.SEGMENTS.EDIT_BASE_CANDIDATE', { version: bar.version })
            : t('DETAIL.SHELL.SEGMENTS.EDIT_BASE_PRODUCTION', { version: bar.version })}
        </p>
      </div>
      {canEdit ? (
        <Button
          variant="ghost"
          size="sm"
          onPress={onEdit}
          className="h-7 min-w-0 shrink-0 gap-1 px-2 text-[10px]"
          data-testid="marker-edit-open"
        >
          <Pencil size={11} aria-hidden="true" />
          {t('DETAIL.SHELL.SEGMENTS.EDIT_ACTION')}
        </Button>
      ) : (
        <p
          className="flex max-w-[60%] items-center justify-end gap-1 text-right text-[9px] text-text-tertiary"
          data-testid="marker-edit-lock"
          title={bar.editability?.reason ?? undefined}
        >
          <Lock size={10} className="shrink-0" aria-hidden="true" />
          {t(REASON_KEYS[state])}
        </p>
      )}
    </div>
  );
}

function optionItems(field: MarkerFieldDescriptor) {
  const configured = field.constraints?.options;
  if (configured?.length) {
    return configured.map((option) => ({
      id: String(option.value),
      value: option.value,
      label: option.label ?? String(option.value),
    }));
  }
  return (field.enum ?? field.constraints?.enum ?? []).map((value) => ({
    id: String(value),
    value,
    label: String(value),
  }));
}

function originalValue(row: SegmentItem, field: MarkerFieldDescriptor): SegmentFieldValue {
  const value = row.payload[field.name];
  return typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean'
    ? value
    : null;
}

function normalizedValue(
  field: MarkerFieldDescriptor,
  value: SegmentFieldValue
): SegmentFieldValue {
  const type = field.type.toLowerCase();
  if (type === 'number' || type === 'integer') {
    if (value === '' || value == null) return null;
    return Number(value);
  }
  if (type === 'boolean') return Boolean(value);
  if (value === '' && !field.required) return null;
  if (field.enum || field.constraints?.enum || field.constraints?.options) {
    const option = optionItems(field).find((candidate) => candidate.id === String(value ?? ''));
    return option?.value ?? value;
  }
  return value;
}

function changesFor(row: SegmentItem, fields: MarkerFieldDescriptor[], draft: Draft) {
  const changes: Record<string, SegmentFieldValue> = {};
  for (const field of fields) {
    if (!(field.name in draft) || !supportsField(field)) continue;
    const next = normalizedValue(field, draft[field.name]);
    const current = originalValue(row, field);
    if (!Object.is(next, current)) changes[field.name] = next;
  }
  return changes;
}

function validateField(field: MarkerFieldDescriptor, value: SegmentFieldValue): string | null {
  const normalized = normalizedValue(field, value);
  if (field.required && (normalized == null || normalized === '')) return 'required';
  if (normalized == null) return null;
  const type = field.type.toLowerCase();
  if (type === 'number' || type === 'integer') {
    if (typeof normalized !== 'number' || !Number.isFinite(normalized)) return 'number';
    if (type === 'integer' && !Number.isInteger(normalized)) return 'integer';
    if (field.constraints?.min != null && normalized < field.constraints.min) return 'min';
    if (field.constraints?.max != null && normalized > field.constraints.max) return 'max';
  }
  if (typeof normalized === 'string') {
    if (field.constraints?.minLength != null && normalized.length < field.constraints.minLength)
      return 'minLength';
    if (field.constraints?.maxLength != null && normalized.length > field.constraints.maxLength)
      return 'maxLength';
    if (field.constraints?.pattern) {
      try {
        if (!new RegExp(field.constraints.pattern).test(normalized)) return 'pattern';
      } catch {
        return null;
      }
    }
  }
  return null;
}

function displayValue(value: unknown): string {
  if (value == null) return '—';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function SegmentEditorFields({
  fields,
  row,
  draft,
  errors,
  disabled,
  onChange,
  display,
}: {
  /** The lane block's labels, in the user's language. */
  display?: RowDisplay;
  fields: MarkerFieldDescriptor[];
  row: SegmentItem;
  draft: Draft;
  errors: Record<string, string>;
  disabled: boolean;
  onChange: (field: string, value: SegmentFieldValue) => void;
}) {
  const { t } = useI18n(['assets']);

  return (
    <div className="flex flex-col gap-2" data-testid="segment-editor-fields">
      {fields.map((field, index) => {
        // The catalog name in the user's language, as the row labels it; the descriptor's own
        // name, then a humanized key, when the block does not name the field.
        const label =
          display?.labels.get(field.name)?.displayName ||
          field.displayName ||
          fieldLabel(field.name, display);
        const value = field.name in draft ? draft[field.name] : originalValue(row, field);
        const localError = validateField(field, value);
        const error = errors[field.name] ?? localError;
        const errorId = `marker-edit-error-${field.name}`;
        const common = {
          isDisabled: disabled,
          isInvalid: !!error,
          'aria-describedby': error ? errorId : undefined,
        };
        let control: React.ReactNode;
        const type = field.type.toLowerCase();
        const options = optionItems(field);

        if (!supportsField(field)) {
          control = (
            <div
              className="rounded-md border border-border bg-surface px-2 py-1.5"
              data-testid={`marker-edit-unsupported-${field.name}`}
            >
              <p className="text-[9px] font-semibold text-text-tertiary">{label}</p>
              <p className="break-words text-[11px] text-text-secondary">
                {displayValue(row.payload[field.name])}
              </p>
              <p className="text-[9px] text-text-tertiary">
                {t('DETAIL.SHELL.SEGMENTS.EDIT_FIELD_UNSUPPORTED')}
              </p>
            </div>
          );
        } else if (options.length > 0 || type === 'select' || type === 'enum') {
          control = (
            <Select
              label={label}
              items={options}
              selectedKey={value == null ? null : String(value)}
              onSelectionChange={(key) => onChange(field.name, key)}
              isDisabled={disabled}
              aria-describedby={error ? errorId : undefined}
              data-testid={`marker-edit-field-${field.name}`}
            >
              {(option) => <SelectItem id={option.id}>{option.label}</SelectItem>}
            </Select>
          );
        } else if (type === 'boolean') {
          control = (
            <Switch
              isSelected={Boolean(value)}
              onChange={(selected) => onChange(field.name, selected)}
              isDisabled={disabled}
              data-testid={`marker-edit-field-${field.name}`}
            >
              {label}
            </Switch>
          );
        } else if (type === 'number' || type === 'integer') {
          control = (
            <Input
              {...common}
              type="number"
              label={label}
              value={value == null ? '' : String(value)}
              onChange={(next) => onChange(field.name, next)}
              min={field.constraints?.min}
              max={field.constraints?.max}
              step={field.constraints?.step ?? (type === 'integer' ? 1 : undefined)}
              size="sm"
              autoFocus={index === 0}
              data-testid={`marker-edit-field-${field.name}`}
            />
          );
        } else if (field.multiline) {
          control = (
            <TextArea
              {...common}
              label={label}
              value={value == null ? '' : String(value)}
              onChange={(next) => onChange(field.name, next)}
              maxLength={field.constraints?.maxLength}
              size="sm"
              autoFocus={index === 0}
              rows={4}
              data-testid={`marker-edit-field-${field.name}`}
            />
          );
        } else {
          control = (
            <Input
              {...common}
              label={label}
              value={value == null ? '' : String(value)}
              onChange={(next) => onChange(field.name, next)}
              maxLength={field.constraints?.maxLength}
              pattern={field.constraints?.pattern}
              size="sm"
              autoFocus={index === 0}
              data-testid={`marker-edit-field-${field.name}`}
            />
          );
        }

        return (
          <div key={field.name}>
            {control}
            {error && (
              <p id={errorId} className="mt-0.5 text-[10px] text-danger" role="alert">
                {errors[field.name] ??
                  t('DETAIL.SHELL.SEGMENTS.EDIT_FIELD_INVALID', { field: label })}
              </p>
            )}
          </div>
        );
      })}
    </div>
  );
}

export interface MarkerEditorProps {
  assetId: string;
  selection: MarkerSelection;
  bar: MarkerBar;
  row: SegmentItem;
  onClose: () => void;
  onOpenDiff?: (namespace: string) => void;
  /** Lifted by the tab so responsive placement changes do not discard edit state. */
  session?: MarkerEditorSession;
}

export const MarkerEditor = memo(function MarkerEditor({
  assetId,
  selection,
  bar,
  row,
  onClose,
  onOpenDiff,
  session: controlledSession,
}: MarkerEditorProps) {
  const { t } = useI18n(['assets']);
  const { setDirty, requestTransition } = useSegmentEditorGuard();
  const formatTime = useAssetTimeFormat(assetId, fmtMs);
  const fields = useMemo(() => markerFieldDescriptors(bar), [bar]);
  const display = useNamespaceFieldDisplay(bar.namespace);
  const localSession = useMarkerEditorSession();
  const session = controlledSession ?? localSession;
  const { draft, outcome, stale, errors, confirming, dirty } = session.state;
  const writeMode =
    bar.editability?.writeMode === 'direct' ||
    bar.editability?.writeMode === 'gated' ||
    bar.editability?.writeMode === 'review'
      ? bar.editability.writeMode
      : 'review';
  const endpoint = bar.editability?.endpoint ?? bar.editEndpoint;
  const save = useSaveMarkerEdit(assetId, endpoint);
  const changes = changesFor(row, fields, draft);
  const hasLocalErrors = fields.some(
    (field) =>
      field.name in draft && supportsField(field) && validateField(field, draft[field.name]) != null
  );

  useEffect(() => setDirty(dirty), [dirty, setDirty]);
  useEffect(
    () => () => {
      setDirty(false);
    },
    [setDirty]
  );

  const changeField = (field: string, value: SegmentFieldValue) => {
    session.setState((current) => {
      const nextDraft = { ...current.draft, [field]: value };
      const nextErrors = { ...current.errors };
      delete nextErrors[field];
      return {
        ...current,
        draft: nextDraft,
        errors: nextErrors,
        confirming: null,
        dirty: Object.keys(changesFor(row, fields, nextDraft)).length > 0,
      };
    });
  };

  const runSave = (destination: SegmentDestination) => {
    if (!dirty || hasLocalErrors) return;
    const willDiscardCandidate =
      bar.alias === 'production' &&
      destination === 'auto' &&
      writeMode === 'direct' &&
      bar.outstandingCandidate != null;
    if (willDiscardCandidate && confirming !== destination) {
      session.setState((current) => ({ ...current, confirming: destination }));
      return;
    }

    session.setState((current) => ({
      ...current,
      stale: null,
      outcome: null,
      errors: {},
      confirming: null,
    }));
    save.mutate(
      {
        namespace: bar.namespace,
        segmentId: selection.segmentId,
        startMs: row.startMs,
        baseDigest: row.digest ?? '',
        base: { alias: bar.alias, version: bar.version },
        changes,
        destination,
      },
      {
        onSuccess: (result) => {
          session.setState((current) => ({
            ...current,
            outcome: result,
            draft: {},
            dirty: false,
          }));
          toast.success(
            result.published
              ? t('DETAIL.SHELL.SEGMENTS.EDIT_SAVED_LIVE', { version: result.version })
              : t('DETAIL.SHELL.SEGMENTS.EDIT_SAVED_DRAFT', { version: result.version })
          );
        },
        onError: (error) => {
          const conflict = asStaleBase(error, bar.version);
          if (conflict) {
            session.setState((current) => ({ ...current, stale: conflict }));
            return;
          }
          const nextErrors = segmentFieldErrors(error);
          session.setState((current) => ({ ...current, errors: nextErrors }));
          logger.error('[MarkerEditor] save failed', { error });
          toast.error(t('DETAIL.SHELL.SEGMENTS.EDIT_FAILED'));
        },
      }
    );
  };

  const primaryDestination: SegmentDestination = 'auto';
  const primaryLabel =
    bar.alias === 'candidate'
      ? t('DETAIL.SHELL.SEGMENTS.EDIT_UPDATE_DRAFT')
      : writeMode !== 'direct'
        ? t('DETAIL.SHELL.SEGMENTS.EDIT_SUBMIT_REVIEW')
        : t('DETAIL.SHELL.SEGMENTS.EDIT_PUBLISH_UPDATE');
  const publishingOverCandidate =
    bar.alias === 'production' && writeMode === 'direct' && bar.outstandingCandidate != null;

  return (
    <div
      className="flex flex-col gap-2 rounded-lg border border-border surface-elevated-backdrop bg-surface-elevated-bg p-2.5"
      data-testid="marker-editor"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5 text-[11px] font-bold text-text-primary">
            <Pencil size={11} aria-hidden="true" />
            <span className="truncate">{bar.label}</span>
            <span className="font-mono text-[10px] font-normal text-text-tertiary">
              {formatTime(selection.startMs)}
            </span>
          </div>
          <p className="mt-0.5 text-[10px] text-text-tertiary">
            {bar.alias === 'candidate'
              ? t('DETAIL.SHELL.SEGMENTS.EDIT_BASE_CANDIDATE', { version: bar.version })
              : t('DETAIL.SHELL.SEGMENTS.EDIT_BASE_PRODUCTION', { version: bar.version })}
          </p>
        </div>
        <Button
          variant="ghost"
          size="sm"
          onPress={() => void requestTransition(onClose)}
          aria-label={t('DETAIL.SHELL.SEGMENTS.EDIT_CLOSE')}
          className="h-6 min-w-0 shrink-0 px-1.5"
          data-testid="marker-editor-close"
        >
          <X size={12} aria-hidden="true" />
        </Button>
      </div>

      <SegmentEditorFields
        fields={fields}
        row={row}
        draft={draft}
        errors={errors}
        disabled={save.isPending}
        onChange={changeField}
        display={display}
      />

      {writeMode !== 'direct' && bar.alias === 'production' && (
        <p className="text-[10px] text-text-tertiary" data-testid="marker-edit-policy">
          {t('DETAIL.SHELL.SEGMENTS.EDIT_GOVERNED_POLICY')}
        </p>
      )}

      {publishingOverCandidate && (
        <p
          className="flex items-start gap-1 text-[10px] text-warning"
          data-testid="marker-edit-candidate-warning"
        >
          <AlertTriangle size={11} className="mt-px shrink-0" aria-hidden="true" />
          {t('DETAIL.SHELL.SEGMENTS.EDIT_DISCARDS_CANDIDATE', {
            version: bar.outstandingCandidate?.version,
            count: bar.outstandingCandidate?.markerCount,
          })}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-1.5">
        <Button
          variant="primary"
          size="sm"
          onPress={() => runSave(primaryDestination)}
          isDisabled={!dirty || hasLocalErrors || save.isPending}
          className="h-7 min-w-0 px-2.5 text-[10px]"
          data-testid={confirming === 'auto' ? 'marker-edit-confirm' : 'marker-edit-save'}
        >
          {save.isPending
            ? t('DETAIL.SHELL.SEGMENTS.EDIT_SAVING')
            : confirming === 'auto'
              ? t('DETAIL.SHELL.SEGMENTS.EDIT_CONFIRM_PUBLISH')
              : primaryLabel}
        </Button>
        {bar.alias === 'production' && writeMode === 'direct' && (
          <Button
            variant="default"
            size="sm"
            onPress={() => runSave('candidate')}
            isDisabled={!dirty || hasLocalErrors || save.isPending}
            className="h-7 min-w-0 px-2.5 text-[10px]"
            data-testid="marker-edit-save-draft"
          >
            {t('DETAIL.SHELL.SEGMENTS.EDIT_SAVE_AS_DRAFT_SHORT')}
          </Button>
        )}
        <Button
          variant="ghost"
          size="sm"
          onPress={() => {
            session.setState((current) => ({
              ...current,
              draft: {},
              errors: {},
              confirming: null,
              dirty: false,
            }));
          }}
          isDisabled={!dirty || save.isPending}
          className="h-7 min-w-0 px-2 text-[10px]"
          data-testid="marker-edit-revert"
        >
          {t('DETAIL.SHELL.SEGMENTS.EDIT_REVERT')}
        </Button>
      </div>

      {outcome && (
        <p
          className={clsx(
            'flex items-start gap-1 text-[10px]',
            outcome.published ? 'text-success' : 'text-warning'
          )}
          data-testid="marker-edit-outcome"
        >
          {outcome.published ? (
            <Check size={11} className="mt-px shrink-0" aria-hidden="true" />
          ) : (
            <AlertTriangle size={11} className="mt-px shrink-0" aria-hidden="true" />
          )}
          <span>
            {outcome.published
              ? t('DETAIL.SHELL.SEGMENTS.EDIT_OUTCOME_LIVE', { version: outcome.version })
              : t('DETAIL.SHELL.SEGMENTS.EDIT_OUTCOME_HELD', {
                  version: outcome.version,
                  reason: outcome.gateReason ?? 'gate_hold',
                })}
          </span>
        </p>
      )}

      {stale && (
        <div
          className="flex flex-col items-start gap-1 text-[10px] text-danger"
          data-testid="marker-edit-stale-base"
        >
          <p className="flex items-start gap-1">
            <AlertTriangle size={11} className="mt-px shrink-0" aria-hidden="true" />
            <span>
              {t('DETAIL.SHELL.SEGMENTS.EDIT_STALE_BASE', {
                base: stale.baseVersion ?? '—',
                current: stale.currentVersion ?? '—',
              })}
            </span>
          </p>
          {onOpenDiff && (
            <Button
              variant="ghost"
              size="sm"
              onPress={() => onOpenDiff(stale.namespace || bar.namespace)}
              className="h-6 min-w-0 px-2 text-[10px]"
              data-testid="marker-edit-stale-diff"
            >
              {t('DETAIL.SHELL.SEGMENTS.EDIT_STALE_SHOW_DIFF')}
            </Button>
          )}
        </div>
      )}
    </div>
  );
});
