/**
 * NodeFaceParams — face parameters as compact editable chips.
 *
 * Renders the manifest-declared `face: true` fields as compact
 * value chips on the node face (`res 1024 · style cinematic`) — never
 * full-height Label+input forms. Clicking (or keyboard-activating) a chip
 * opens a popover with the field's proper editor; commits validate through
 * the existing config validation (jsonSchemaToZod) and flow through the SAME
 * write path as the settings panel (updateNodeData via onCommit).
 *
 * `face: false` fields stay in the config panel, unchanged. Reference-typed
 * fields (model/prompt/integration) reuse the existing picker components.
 */

import { memo, useCallback, useMemo, useState } from 'react';
import { clsx } from 'clsx';
import {
  Button,
  Checkbox,
  Input,
  Popover,
  Select,
  SelectItem,
  Slider,
  TextArea,
} from '@/shared/components/ui/primitives';
import { Label } from '@/config/design-system';
import { useI18n } from '@/i18n';
import { jsonSchemaToZod } from '../utils/jsonSchemaToZod';
import { isFaceField } from '../utils/faceFields';
import { ModelReferenceField } from './fields/ModelReferenceField';
import { modelReferenceDisplayName } from './fields/modelReference';
import { PromptReferenceField } from './fields/PromptReferenceField';
import { IntegrationReferenceField } from './fields/IntegrationReferenceField';
import { ApiOptionsField } from './fields/ApiOptionsField';
import { useApiFieldOptions } from './fields/useApiFieldOptions';
import type {
  IntegrationReferenceFieldDescriptor,
  NodeFieldDescriptor,
  SelectFieldDescriptor,
  SliderFieldDescriptor,
} from '../api/nodeTypes';
import type { Capability } from '@/features/ai/models/types';
import { useSelectable } from '@/features/ai/models/api/aliasHooks';

// Value display helpers

const MAX_CHIP_VALUE_LENGTH = 18;

/** Truncate a chip value to the face's budget. */
function truncate(text: string): string {
  return text.length > MAX_CHIP_VALUE_LENGTH ? `${text.slice(0, MAX_CHIP_VALUE_LENGTH)}…` : text;
}

/** Human-compact rendering of a field value for the chip face. */
export function chipValueLabel(field: NodeFieldDescriptor, value: unknown): string | null {
  if (value === undefined || value === null || value === '') return null;
  // Resolve a select's friendly option label FIRST. Select values are strings
  // (and the API stringifies numeric option values), so leaving this after the
  // primitive branches made it unreachable and showed operators the raw enum —
  // `proxy/viewing` instead of `Viewing / listening proxy (audio + video)`.
  // Compared loosely for the same stringification reason.
  if (field.type === 'select') {
    const opt = (field as SelectFieldDescriptor).options?.find(
      (o) => String(o.value) === String(value)
    );
    if (opt) return truncate(opt.label);
  }
  if (typeof value === 'boolean') return value ? 'on' : 'off';
  if (typeof value === 'number') return String(value);
  if (typeof value === 'string') {
    // A reference reads as the field it takes, not as template syntax; the step it
    // comes from is in the chip's title (the panel shows "Step › field").
    const ref = /^\{\{\s*nodes\.[A-Za-z0-9_-]+\.output\.([A-Za-z0-9_.[\]]+?)\s*\}\}$/.exec(
      value.trim()
    );
    if (ref) return truncate(`↳ ${ref[1]}`);
    return truncate(value);
  }
  if (typeof value === 'object') {
    // Tagged references (model/prompt/integration) — show the friendliest id.
    const v = value as Record<string, unknown>;
    const label = v.displayName ?? v.aliasId ?? v.providerModelId ?? v.alias ?? v.promptId;
    if (typeof label === 'string') {
      return truncate(label);
    }
    return '…';
  }
  return String(value);
}

/** Full (untruncated) value string for hover/focus title text. */
function fullValueTitle(value: unknown): string | undefined {
  if (value === undefined || value === null) return undefined;
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  try {
    return JSON.stringify(value);
  } catch {
    return undefined;
  }
}

/** Face chips a card shows before the rest fold into "+N". */
const MAX_FACE_CHIPS = 4;

/** Whether a face field has a value worth a chip: an unset field is the panel's to show. */
function hasFaceValue(value: unknown): boolean {
  if (value === undefined || value === null) return false;
  if (typeof value === 'string') return value.trim() !== '';
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === 'object') return Object.keys(value as object).length > 0;
  return true;
}

// Props

export interface NodeFaceParamsProps {
  /** Manifest field descriptors — only `face: true` entries render. */
  fields: NodeFieldDescriptor[];
  /** JSON Schema for the node config (existing validation path). */
  configSchema?: Record<string, unknown>;
  /** Current field values (the node's single source of truth). */
  fieldValues: Record<string, unknown>;
  /**
   * Per-instance "show on node" overrides. An entry wins over the manifest's
   * `face` flag for THIS node only, so an operator can promote the field they
   * tune (ComfyUI-style) without editing the shipped manifest.
   */
  faceOverrides?: Record<string, boolean>;
  /**
   * Commit a single field edit. Same write path as the settings panel —
   * the parent routes this through updateNodeData(fieldValues).
   */
  onCommit: (fieldName: string, value: unknown) => void;
  /** Fallback for fields without a compact editor: open node settings. */
  onOpenSettings?: () => void;
}

// NodeFaceParams

export const NodeFaceParams = memo(
  ({
    fields,
    configSchema,
    fieldValues,
    faceOverrides,
    onCommit,
    onOpenSettings,
  }: NodeFaceParamsProps) => {
    const { t } = useI18n('workflows');

    // Only fields with a value become chips: a card of "not set" chips said nothing the
    // user could act on. After MAX_FACE_CHIPS the rest fold into one "+N" chip that
    // opens the panel.
    const faceFields = useMemo(
      () =>
        fields.filter(
          (f) => isFaceField(f, faceOverrides) && hasFaceValue(fieldValues[f.name] ?? f.default)
        ),
      [fields, faceOverrides, fieldValues]
    );
    const shown = faceFields.slice(0, MAX_FACE_CHIPS);
    const more = faceFields.length - shown.length;
    const zodSchema = useMemo(() => jsonSchemaToZod(configSchema ?? {}), [configSchema]);

    /** Validate a single-field edit against the whole config schema. */
    const validateField = useCallback(
      (fieldName: string, value: unknown): string | null => {
        const merged = { ...fieldValues, [fieldName]: value };
        const result = zodSchema.safeParse(merged);
        if (result.success) return null;
        const issue = result.error.issues.find((i) => i.path[0] === fieldName);
        return issue ? issue.message : null;
      },
      [fieldValues, zodSchema]
    );

    if (faceFields.length === 0) return null;

    return (
      <div
        // NOTE: no `nodrag` here. The individual chips carry it (so pressing a
        // chip opens its editor instead of dragging), but putting it on the
        // CONTAINER made the whole region undraggable — and on a chip-heavy node
        // (the representation-register nodes are four chips tall) that is nearly
        // the entire node, so it could only be moved by a thin header strip and
        // read as "this node cannot be moved" (found live).
        className="flex flex-wrap items-center gap-1 px-2 pb-1.5 pt-0.5"
        role="group"
        aria-label={t('CANVAS.FACE_PARAMS')}
      >
        {shown.map((field) => (
          <FaceParamChip
            key={field.name}
            field={field}
            value={fieldValues[field.name] ?? field.default}
            validateField={validateField}
            onCommit={onCommit}
            onOpenSettings={onOpenSettings}
          />
        ))}
        {more > 0 && (
          <Button
            variant="unstyled"
            className={clsx(
              'nodrag inline-flex items-center rounded-full border border-border px-1.5 py-0.5',
              'bg-[var(--surface-bg)] text-[10px] leading-tight text-wf-text-muted',
              'hover:opacity-80 focus-visible:outline-none focus-visible:ring-2',
              'focus-visible:ring-[var(--color-primary)]'
            )}
            aria-label={t('CANVAS.FACE_PARAM_MORE_LABEL', { count: more })}
            onPress={() => onOpenSettings?.()}
          >
            {t('CANVAS.FACE_PARAM_MORE', { count: more })}
          </Button>
        )}
      </div>
    );
  }
);

NodeFaceParams.displayName = 'NodeFaceParams';

// FaceParamChip — one chip + click-to-edit popover

/** Field types with a compact in-popover editor. */
const COMPACT_EDITOR_TYPES = new Set([
  'text',
  'textarea',
  'number',
  'select',
  'slider',
  'checkbox',
  'model_reference',
  'prompt_reference',
  'integration_reference',
]);

interface FaceParamChipProps {
  field: NodeFieldDescriptor;
  value: unknown;
  validateField: (fieldName: string, value: unknown) => string | null;
  onCommit: (fieldName: string, value: unknown) => void;
  onOpenSettings?: () => void;
}

const FaceParamChip = memo(
  ({ field, value, validateField, onCommit, onOpenSettings }: FaceParamChipProps) => {
    const { t } = useI18n('workflows');
    // A manifest may give its label as a key in this namespace
    // (conditional-branch: `WORKFLOWS.CONDITIONAL_BRANCH.FIELD.LABEL`). The
    // settings form draws that field itself and translates there; the chip
    // printed the raw key on the node face.
    const chipLabel = useMemo(() => {
      const match = /^WORKFLOWS\.([A-Z0-9_.]+)$/.exec(field.label);
      if (!match) return field.label;
      const translated = t(match[1]);
      return translated && translated !== match[1] ? translated : field.label;
    }, [field.label, t]);
    // An API-sourced select (e.g. "Source Pipeline" → /pipelines) stores an id.
    // The chip must read as the thing the user chose, not its uid, so the
    // fetched option list resolves the label here; React Query shares the
    // fetch with the settings form and with every other chip on the canvas.
    // Any declared type: pipeline-event-trigger 1.0.0 declares the same source on
    // a `text` field, and instances on that version should read by name too.
    const apiSource = (field as { optionsSource?: string }).optionsSource;
    const isApiSelect = !!apiSource?.startsWith('api:');
    const { data: apiOptions } = useApiFieldOptions(isApiSelect ? apiSource : undefined);
    const apiLabel =
      isApiSelect && value != null && value !== ''
        ? apiOptions?.find((o) => o.value === String(value))?.label
        : undefined;
    // A model reference stores ids; the chip must show the model's catalog name
    // ("SOUL V2 (Standard)"), not `higgsfield-ai/soul/v2/standard` (observed on
    // a test deployment). Same capability-filtered list the picker uses, so React Query shares
    // the fetch; disabled for every other field type.
    const isModelRef = field.type === 'model_reference';
    const { data: selectable } = useSelectable(
      ((field as unknown as Record<string, unknown>).capability as Capability) || undefined,
      { enabled: isModelRef && value != null }
    );
    const modelLabel = isModelRef
      ? (modelReferenceDisplayName(value, selectable) ?? undefined)
      : undefined;
    const valueLabel =
      apiLabel ?? (modelLabel ? truncate(modelLabel) : null) ?? chipValueLabel(field, value);
    const hasCompactEditor = COMPACT_EDITOR_TYPES.has(field.type as string);

    const chipClasses = clsx(
      'nodrag inline-flex max-w-full items-center gap-1 rounded-full border px-1.5 py-0.5',
      'border-border bg-[var(--surface-bg)] text-[10px] leading-tight',
      'transition-opacity duration-150 hover:opacity-80',
      'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
      'cursor-pointer'
    );

    // Full values on hover/focus via native title.
    const chipBody = (
      <span className="flex min-w-0 items-center gap-1" title={fullValueTitle(value)}>
        <span className="shrink-0 text-wf-text-muted">{chipLabel}</span>
        <span className="truncate text-wf-text-primary">{valueLabel ?? '…'}</span>
      </span>
    );

    // Fields without a compact editor route to the settings panel (its home).
    if (!hasCompactEditor) {
      return (
        <Button
          variant="unstyled"
          className={chipClasses}
          aria-label={t('CANVAS.FACE_PARAM_OPEN_SETTINGS', { label: chipLabel })}
          onPress={() => onOpenSettings?.()}
        >
          {chipBody}
        </Button>
      );
    }

    return (
      <Popover
        placement="bottom start"
        // Padding lives on the editor body (the primitive's own p-1 stays;
        // stacking a second padding utility here would leave the winner to
        // stylesheet order).
        className="nodrag nopan w-64"
        aria-label={t('CANVAS.FACE_PARAM_EDIT', { label: field.label })}
        trigger={
          <Button
            variant="unstyled"
            className={chipClasses}
            aria-label={t('CANVAS.FACE_PARAM_EDIT', { label: field.label })}
          >
            {chipBody}
          </Button>
        }
      >
        {({ close }) => (
          <FaceParamEditor
            field={field}
            initialValue={value}
            validateField={validateField}
            onCommit={(v) => {
              onCommit(field.name, v);
              close();
            }}
            onCancel={close}
          />
        )}
      </Popover>
    );
  }
);

FaceParamChip.displayName = 'FaceParamChip';

// FaceParamEditor — the field's proper editor inside the popover

interface FaceParamEditorProps {
  field: NodeFieldDescriptor;
  initialValue: unknown;
  validateField: (fieldName: string, value: unknown) => string | null;
  onCommit: (value: unknown) => void;
  onCancel: () => void;
}

function FaceParamEditor({
  field,
  initialValue,
  validateField,
  onCommit,
  onCancel,
}: FaceParamEditorProps) {
  const { t } = useI18n(['workflows', 'common']);
  const [draft, setDraft] = useState<unknown>(initialValue);
  const [error, setError] = useState<string | null>(null);

  const commit = useCallback(() => {
    const validationError = validateField(field.name, draft);
    if (validationError) {
      setError(validationError);
      return;
    }
    onCommit(draft);
  }, [draft, field.name, onCommit, validateField]);

  const onKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      // Enter commits (textarea keeps Enter for newlines); Escape is RAC's.
      if (e.key === 'Enter' && field.type !== 'textarea') {
        e.preventDefault();
        commit();
      }
    },
    [commit, field.type]
  );

  return (
    <div className="flex flex-col gap-2 p-2" onKeyDown={onKeyDown}>
      <FaceParamInput field={field} value={draft} onChange={setDraft} />
      {error && <p className="text-xs text-danger">{error}</p>}
      <div className="flex justify-end gap-1.5">
        <Button size="sm" variant="ghost" onPress={onCancel}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button size="sm" variant="primary" onPress={commit}>
          {t('CANVAS.FACE_PARAM_APPLY')}
        </Button>
      </div>
    </div>
  );
}

// FaceParamInput — per-type editor (existing field-type renderers)

interface FaceParamInputProps {
  field: NodeFieldDescriptor;
  value: unknown;
  onChange: (value: unknown) => void;
}

function FaceParamInput({ field, value, onChange }: FaceParamInputProps) {
  switch (field.type as string) {
    case 'text': {
      const textSource = (field as { optionsSource?: string }).optionsSource;
      if (textSource?.startsWith('api:')) {
        // A text field with an API source is a select in all but declared type.
        return (
          <ApiOptionsField
            optionsSource={textSource}
            label={field.label}
            required={field.required}
            multiple={false}
            value={value}
            onChange={onChange}
          />
        );
      }
      return (
        <LabeledEditor label={field.label}>
          <Input
            autoFocus
            size="sm"
            aria-label={field.label}
            value={String(value ?? '')}
            placeholder={field.placeholder ?? undefined}
            onChange={(val) => onChange(val)}
          />
        </LabeledEditor>
      );
    }

    case 'textarea':
      return (
        <LabeledEditor label={field.label}>
          <TextArea
            autoFocus
            aria-label={field.label}
            value={String(value ?? '')}
            placeholder={field.placeholder ?? undefined}
            onChange={(val) => onChange(val)}
            rows={4}
          />
        </LabeledEditor>
      );

    case 'number':
      return (
        <LabeledEditor label={field.label}>
          <Input
            autoFocus
            size="sm"
            type="number"
            aria-label={field.label}
            value={value === undefined || value === null ? '' : String(value)}
            onChange={(val) => onChange(val === '' ? undefined : Number(val))}
          />
        </LabeledEditor>
      );

    case 'select': {
      const source = (field as { optionsSource?: string }).optionsSource;
      if (source?.startsWith('api:')) {
        return (
          <ApiOptionsField
            optionsSource={source}
            label={field.label}
            required={field.required}
            multiple={false}
            value={value}
            onChange={onChange}
          />
        );
      }
      const options = (field as SelectFieldDescriptor).options ?? [];
      return (
        <Select
          label={field.label}
          items={options.map((o) => ({ id: o.value, name: o.label }))}
          selectedKey={value !== undefined && value !== null ? String(value) : undefined}
          onSelectionChange={(key) => {
            if (key !== null) onChange(key);
          }}
        >
          {(item: { id: string; name: string }) => (
            <SelectItem id={item.id}>{item.name}</SelectItem>
          )}
        </Select>
      );
    }

    case 'slider': {
      const sliderField = field as SliderFieldDescriptor;
      const numeric = typeof value === 'number' ? value : Number(value ?? sliderField.min);
      return (
        <Slider
          label={`${field.label}: ${numeric}`}
          minValue={sliderField.min}
          maxValue={sliderField.max}
          step={sliderField.step}
          value={numeric}
          onChange={(v) => onChange(v)}
        />
      );
    }

    case 'boolean':
      return (
        <Checkbox isSelected={Boolean(value)} onChange={(isSelected) => onChange(isSelected)}>
          {field.label}
        </Checkbox>
      );

    case 'model_reference':
      return (
        <ModelReferenceField
          capability={
            ((field as unknown as Record<string, unknown>).capability as Capability) || undefined
          }
          label={field.label}
          required={field.required}
          value={value}
          onChange={onChange}
        />
      );

    case 'prompt_reference':
      return (
        <PromptReferenceField
          label={field.label}
          required={field.required}
          value={value}
          onChange={onChange}
        />
      );

    case 'integration_reference': {
      const integrationField = field as IntegrationReferenceFieldDescriptor;
      return (
        <IntegrationReferenceField
          integrationType={integrationField.integrationType}
          provider={integrationField.provider}
          authMethods={integrationField.authMethods}
          helpUrl={integrationField.helpUrl}
          label={field.label}
          required={field.required}
          value={value}
          onChange={onChange}
        />
      );
    }

    default:
      return null;
  }
}

function LabeledEditor({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <Label className="text-xs font-medium text-text">{label}</Label>
      {children}
    </div>
  );
}

export default NodeFaceParams;
