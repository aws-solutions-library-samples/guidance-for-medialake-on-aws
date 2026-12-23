/**
 * FieldControl — the control for one node parameter, by type.
 *
 * Extracted from the old NodeForm's FieldRenderer. The node settings panel's parameter
 * boxes and the preset editor render every field type through it.
 */

import { useId, useImperativeHandle, useRef, type Ref } from 'react';
import {
  Chip,
  Input,
  TextArea,
  Select,
  SelectItem,
  Checkbox,
  Slider,
  Label,
} from '@/shared/components/ui/primitives';

import { clsx } from 'clsx';
import { CodeEditor } from '@/shared/components/editor';

import { manifestAwareT } from '../utils/manifestText';
import { firstFocusable } from '../utils/firstFocusable';
import { applyFieldUpdates } from '../utils/formValues';

import type {
  NodeFieldDescriptor,
  SliderFieldDescriptor,
  SelectFieldDescriptor,
  MultiselectFieldDescriptor,
  IntegrationReferenceFieldDescriptor,
  ArrayFieldDescriptor,
  SelectOption,
} from '../api/nodeTypes';
import { SERVICE_EVENT_CATALOG } from '../config/eventCatalog';
import { AgentReferenceField } from './fields/AgentReferenceField';
import { ApiOptionsField } from './fields/ApiOptionsField';
import { ReferenceControl, type UpstreamNode } from './ReferencePicker';
import { IntegrationReferenceField } from './fields/IntegrationReferenceField';
import { isFieldVisible } from '../utils/fieldVisibility';
import { JsonEditorField } from './fields/JsonEditorField';
import { KeyValueField } from './fields/KeyValueField';
import { TextListField } from './fields/TextListField';
import { PromptSlotsField } from './fields/PromptSlotsField';
import { FileNameField } from './fields/FileNameField';
import { ConditionalBranchRulesField } from './fields/ConditionalBranchRulesField';
import type { BranchRule } from './fields/ConditionalBranchRulesField';
import { ModelReferenceField } from './fields/ModelReferenceField';
import { CanvasNodeReferenceField } from './fields/CanvasNodeReferenceField';
import { PromptReferenceField } from './fields/PromptReferenceField';
import { RepresentationTypeField } from './fields/RepresentationTypeField';
import type { Capability } from '@/features/ai/models/types';

// Multiselect options resolution

/**
 * Resolves multiselect options based on the field's options_source and depends_on.
 *
 * - `options_source: "catalog"` + `depends_on: "service"` → look up SERVICE_EVENT_CATALOG
 * - `options_source: "api:/path"` → API-sourced, returns empty (wired later)
 * - `options_source: "dynamic:fieldName"` → depends on another field, returns empty if parent not selected
 * - No options_source → use static options from the field descriptor
 */
function resolveMultiselectOptions(
  field: MultiselectFieldDescriptor,
  allValues: Record<string, unknown>
): SelectOption[] {
  const source = field.optionsSource;

  if (!source) {
    // Static options from the manifest
    return field.options ?? [];
  }

  if (source === 'catalog' && field.dependsOn) {
    const parentValue = allValues[field.dependsOn];
    if (!parentValue || typeof parentValue !== 'string') {
      return [];
    }
    const catalogEntries = SERVICE_EVENT_CATALOG[parentValue];
    if (!catalogEntries) {
      return [];
    }
    return catalogEntries.map((entry) => ({
      value: entry.value,
      label: entry.label,
    }));
  }

  if (source.startsWith('api:')) {
    // API-sourced options — will be wired to an API call later
    return [];
  }

  if (source.startsWith('dynamic:')) {
    // Dynamic options depend on another field's value
    const parentFieldName = field.dependsOn;
    if (!parentFieldName) return [];
    const parentValue = allValues[parentFieldName];
    if (!parentValue || (Array.isArray(parentValue) && parentValue.length === 0)) {
      return [];
    }
    // For now, return empty — specific dynamic resolution can be added per use case
    return [];
  }

  return field.options ?? [];
}

// Field visibility

/**
 * Evaluate a `conditional` field's condition against the current values.
 *
 * The manifest contract is a flat equality map — `{ mode: "advanced" }` means
 * "render thenFields when `mode` is `advanced`" — and EVERY entry must hold, so
 * adding a key narrows rather than widens. An absent or empty condition is
 * treated as holding, so a malformed descriptor shows its primary branch instead
 * of hiding both and leaving a blank panel.
 */
function evaluateFieldCondition(
  condition: Record<string, unknown> | undefined,
  values: Record<string, unknown>
): boolean {
  if (!condition || Object.keys(condition).length === 0) return true;
  return Object.entries(condition).every(([key, expected]) => values[key] === expected);
}

// FieldRenderer

export interface FieldControlProps {
  field: NodeFieldDescriptor;
  value: unknown;
  onChange: (value: unknown) => void;
  /** Set a sibling field by name (used by custom fields like representation_type). */
  onSetField: (name: string, value: unknown) => void;
  /**
   * Set several sibling fields in ONE update — a picked option that also fills
   * siblings (`sets=`). Two `onSetField` calls in a row would each start from the
   * same stale group object inside a group, and the second would undo the first.
   * Defaults to one `onSetField` call per field.
   */
  onSetFields?: (updates: Record<string, unknown>) => void;
  allValues: Record<string, unknown>;
  error?: string;
  /**
   * Dotted path of this field within the form (`processor.node_instance_id`),
   * used to look its own error out of `errorsByPath`. Defaults to `field.name`
   * for a top-level field.
   */
  fieldPath?: string;
  /**
   * Every validation error keyed by dotted path. Zod reports a group child's
   * issue under the JOINED path, so a child error is unreachable from the
   * top-level `errors[field.name]` lookup — without this a required child left
   * empty raised the submit error count with no field marked.
   */
  errorsByPath?: Record<string, string>;
  touched?: boolean;
  disabled?: boolean;
  /** Owning node instance id — forwarded to canvas-node reference fields. */
  ownInstanceId?: string;
  /** Owning node type — forwarded to node-type-scoped credential pickers. */
  ownNodeType?: string;
  /** Upstream contract, for the reference picker on text-like fields. */
  upstream?: UpstreamNode[];
  /** Variables the node fills itself. */
  suppliedVariables?: string[];
  t: (key: string, opts?: Record<string, unknown>) => string;
  /**
   * `false` inside a node settings panel parameter box, whose label row, help line and
   * error chip already say what this would: the field's own label is then visually
   * hidden but stays its accessible name, and its description and error text are not
   * rendered. Defaults to `true`: a group's children, and a field outside a box.
   */
  renderLabel?: boolean;
  /** Extra element ids appended to the control's `aria-describedby` (the box's status and help). */
  describedBy?: string;
  /** Imperative handle: `focus()` moves focus to the field's first focusable element. */
  controlRef?: Ref<FieldControlHandle>;
}

/** What `controlRef` exposes. */
export interface FieldControlHandle {
  focus: () => void;
}

export function FieldControl(props: FieldControlProps) {
  const { controlRef, renderLabel = true, field, fieldPath } = props;
  const rootRef = useRef<HTMLDivElement>(null);
  useImperativeHandle(
    controlRef,
    () => ({ focus: () => firstFocusable(rootRef.current)?.focus() }),
    []
  );
  return (
    <div
      ref={rootRef}
      data-field-control={fieldPath ?? field.name}
      // `contents`: the wrapper adds no box of its own. Without
      // a label of its own, every label that does not wrap its input is visually hidden
      // (a checkbox's label wraps its input, and hiding it would hide the checkbox).
      // A nested FieldControl (a group's children) keeps its own labels.
      className={clsx(
        'contents',
        !renderLabel &&
          '[&_label:not(:has(input)):not([data-field-control]_[data-field-control]_label)]:sr-only'
      )}
    >
      <FieldControlBody {...props} />
    </div>
  );
}

function FieldControlBody({
  field,
  value,
  onChange,
  onSetField,
  onSetFields,
  allValues,
  error,
  fieldPath,
  errorsByPath,
  touched,
  disabled,
  ownInstanceId,
  ownNodeType,
  upstream,
  suppliedVariables,
  t: rawT,
  renderLabel = true,
  describedBy,
}: FieldControlProps) {
  const showError = touched && error;
  const path = fieldPath ?? field.name;
  const setFields =
    onSetFields ??
    ((updates: Record<string, unknown>) => {
      for (const [name, fieldValue] of Object.entries(updates)) onSetField(name, fieldValue);
    });
  // Manifest text is DATA, not an i18n catalogue. Shadowing `t` here keeps every
  // `t(field.*)` call below from being truncated at the first colon by
  // i18next's default `nsSeparator` (see utils/manifestText).
  const t = manifestAwareT(rawT);
  const label = t(field.label);
  const placeholder = field.placeholder ? t(field.placeholder) : undefined;
  // The visible <Label> is a SIBLING of the control (it carries the required
  // asterisk and its own styling), so nothing associated the two: every field
  // announced as an unnamed textbox, and the JSON fields announced their `{}`
  // placeholder as their name. These ids keep the current visuals and give each
  // control a real accessible name plus its description/error.
  const fieldUid = useId();
  const labelId = `${fieldUid}-label`;
  // Reference affordance: a parameter is as likely to be a
  // `{{nodes.alias.output.path}}` reference as a literal, so the picker sits on
  // the field itself rather than making the author remember the syntax.
  const referenceControl = (
    <ReferenceControl
      upstream={upstream}
      label={rawT('CANVAS.REFERENCE_INSERT')}
      // Append rather than replace: a text field is often a template with
      // literal text around the reference.
      onInsert={(reference) => {
        const current = typeof value === 'string' ? value : '';
        onChange(current ? `${current}${reference}` : reference);
      }}
    />
  );
  const descriptionId = `${fieldUid}-description`;
  const errorId = `${fieldUid}-error`;
  // Inside a parameter box the box shows the help line and the error chip, so the
  // field renders neither and its description and error ids are not referenced.
  const showDescription = renderLabel && !!field.description;
  const showErrorText = renderLabel && !!showError;
  const describedText = showDescription ? t(field.description!) : undefined;
  const a11y = {
    'aria-labelledby': labelId,
    'aria-describedby':
      [showDescription ? descriptionId : null, showErrorText ? errorId : null, describedBy ?? null]
        .filter(Boolean)
        .join(' ') || undefined,
  };

  switch (field.type) {
    case 'text':
      return (
        <div className="flex flex-col gap-1">
          <div className="flex items-center justify-between gap-2">
            <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
              {label}
              {field.required && renderLabel && <span className="text-danger ml-1">*</span>}
            </Label>
            {renderLabel && referenceControl}
          </div>
          <Input
            {...a11y}
            placeholder={placeholder}
            value={String(value ?? '')}
            onChange={(val) => onChange(val)}
            disabled={disabled}
            className={showError ? 'border-danger' : ''}
          />
          {showDescription && (
            <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
              {describedText}
            </p>
          )}
          {showErrorText && (
            <p id={errorId} className="text-xs text-danger">
              {error}
            </p>
          )}
        </div>
      );

    case 'textarea':
      return (
        <div className="flex flex-col gap-1">
          <div className="flex items-center justify-between gap-2">
            <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
              {label}
              {field.required && renderLabel && <span className="text-danger ml-1">*</span>}
            </Label>
            {renderLabel && referenceControl}
          </div>
          <TextArea
            {...a11y}
            placeholder={placeholder}
            value={String(value ?? '')}
            onChange={(val) => onChange(val)}
            disabled={disabled}
            rows={3}
          />
          {showDescription && (
            <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
              {describedText}
            </p>
          )}
          {showErrorText && (
            <p id={errorId} className="text-xs text-danger">
              {error}
            </p>
          )}
        </div>
      );

    case 'number':
      return (
        <div className="flex flex-col gap-1">
          <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
            {label}
            {field.required && renderLabel && <span className="text-danger ml-1">*</span>}
          </Label>
          <Input
            {...a11y}
            type="number"
            placeholder={placeholder}
            value={value !== undefined && value !== null ? String(value) : ''}
            onChange={(val) => onChange(val === '' ? undefined : Number(val))}
            disabled={disabled}
            className={showError ? 'border-danger' : ''}
          />
          {showDescription && (
            <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
              {describedText}
            </p>
          )}
          {showErrorText && (
            <p id={errorId} className="text-xs text-danger">
              {error}
            </p>
          )}
        </div>
      );

    case 'select': {
      const selectField = field as SelectFieldDescriptor;
      const selectApiSource = selectField.optionsSource;
      if (selectApiSource?.startsWith('api:')) {
        return (
          <ApiOptionsField
            multiple={false}
            optionsSource={selectApiSource}
            label={label}
            description={describedText}
            required={renderLabel && field.required}
            value={value}
            onChange={onChange}
            // A pick may fill siblings (`sets=`): commit the value and them together.
            onPick={(picked, siblings) =>
              Object.keys(siblings).length > 0
                ? setFields({ [field.name]: picked, ...siblings })
                : onChange(picked)
            }
            // `{sibling}` in the source reads the sibling's current value.
            siblingValues={allValues}
            allowCustomValue={selectField.optionsStrict === false}
            disabled={disabled}
            error={error}
            showError={showErrorText}
          />
        );
      }
      const opts = selectField.options ?? [];

      // A select with exactly ONE option is not a choice — it is a fact.
      // Rendering it as a dropdown invites "where are the others?" (map-items'
      // Execution Mode offered only Inline because Distributed is not
      // implemented). Show the value statically and let the description explain.
      if (opts.length === 1) {
        const only = opts[0]!;
        return (
          <div className="flex flex-col gap-1">
            <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
              {label}
            </Label>
            <div
              aria-labelledby={labelId}
              className="flex items-center gap-2 rounded-lg border border-[var(--surface-border)] bg-[var(--surface-bg)] px-3 py-2"
            >
              <span className="text-sm text-[var(--color-text)]">{t(only.label)}</span>
              <Chip variant="default">{t('FORM.ONLY_OPTION')}</Chip>
            </div>
            {showDescription && (
              <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
                {describedText}
              </p>
            )}
          </div>
        );
      }

      return (
        <div className="flex flex-col gap-1">
          <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
            {label}
            {field.required && renderLabel && <span className="text-danger ml-1">*</span>}
          </Label>
          <Select
            aria-label={label}
            items={[
              // Option labels are manifest text: a key-shaped label (a connector declaration's
              // `CONNECTOR_PARAMETERS.…`) is translated, a literal one passes through.
              ...opts.map((o) => ({ id: o.value, name: t(o.label) })),
              // A value that is not in the list (a preset or template may set any
              // model id the catalog knows) must still show, not render blank as
              // if unset — seen live with `aws-transcribe/batch`.
              ...(value && !opts.some((o) => o.value === String(value))
                ? [{ id: String(value), name: String(value) }]
                : []),
            ]}
            selectedKey={value ? String(value) : null}
            onSelectionChange={(key) => onChange(key)}
            isDisabled={disabled}
          >
            {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
          </Select>
          {showDescription && (
            <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
              {describedText}
            </p>
          )}
          {showErrorText && (
            <p id={errorId} className="text-xs text-danger">
              {error}
            </p>
          )}
        </div>
      );
    }

    case 'boolean':
      return (
        <div className="flex flex-col gap-1">
          <Checkbox
            isSelected={!!value}
            onChange={(isSelected) => onChange(isSelected)}
            isDisabled={disabled}
            isInvalid={!!showError}
            {...(renderLabel ? {} : { 'aria-label': label })}
          >
            {renderLabel ? label : null}
          </Checkbox>
          {showDescription && (
            <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
              {describedText}
            </p>
          )}
          {showErrorText && (
            <p id={errorId} className="text-xs text-danger">
              {error}
            </p>
          )}
        </div>
      );

    case 'slider': {
      const sliderField = field as SliderFieldDescriptor;
      return (
        <div className="flex flex-col gap-1">
          <Slider
            label={label}
            minValue={sliderField.min}
            maxValue={sliderField.max}
            step={sliderField.step}
            value={typeof value === 'number' ? value : sliderField.min}
            onChange={(val) => onChange(val)}
            isDisabled={disabled}
          />
          {showDescription && (
            <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
              {describedText}
            </p>
          )}
          {showErrorText && (
            <p id={errorId} className="text-xs text-danger">
              {error}
            </p>
          )}
        </div>
      );
    }

    // Remaining field types render a placeholder with the type name
    case 'multiselect': {
      const msField = field as MultiselectFieldDescriptor;

      // API-sourced options (e.g. connectors, pipelines) are fetched live.
      if (msField.optionsSource?.startsWith('api:')) {
        return (
          <ApiOptionsField
            multiple
            optionsSource={msField.optionsSource}
            label={label}
            description={describedText}
            required={renderLabel && field.required}
            value={value}
            onChange={onChange}
            siblingValues={allValues}
            disabled={disabled}
            error={error}
            showError={showErrorText}
          />
        );
      }

      const resolvedOptions = resolveMultiselectOptions(msField, allValues);
      const selectedValues = (value as string[]) || [];
      const parentFieldName = msField.dependsOn;
      const parentValue = parentFieldName ? allValues[parentFieldName] : undefined;
      const isParentEmpty =
        parentFieldName != null &&
        (parentValue === undefined ||
          parentValue === null ||
          parentValue === '' ||
          (Array.isArray(parentValue) && parentValue.length === 0));

      return (
        <div className="flex flex-col gap-1">
          <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
            {label}
            {field.required && renderLabel && <span className="text-danger ml-1">*</span>}
          </Label>
          {isParentEmpty ? (
            <p className="text-xs text-[var(--color-text-secondary)] py-2">
              {t('FORM.SELECT_PARENT_FIRST')}
            </p>
          ) : (
            <Select
              items={resolvedOptions.map((o) => ({ id: o.value, name: o.label }))}
              selectedKey={null}
              onSelectionChange={(key) => {
                if (key) {
                  const keyStr = String(key);
                  const current = new Set(selectedValues);
                  if (current.has(keyStr)) {
                    current.delete(keyStr);
                  } else {
                    current.add(keyStr);
                  }
                  onChange(Array.from(current));
                }
              }}
            >
              {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
            </Select>
          )}
          {selectedValues.length > 0 && (
            <div className="flex flex-wrap gap-1 mt-1">
              {selectedValues.map((v) => {
                const opt = resolvedOptions.find((o) => o.value === v);
                return (
                  <Chip
                    key={v}
                    variant="default"
                    onClose={() => onChange(selectedValues.filter((sv) => sv !== v))}
                  >
                    {opt?.label ?? v}
                  </Chip>
                );
              })}
            </div>
          )}
          {showDescription && (
            <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
              {describedText}
            </p>
          )}
          {showErrorText && (
            <p id={errorId} className="text-xs text-danger">
              {error}
            </p>
          )}
        </div>
      );
    }
    case 'conditional_branch_rules':
      return (
        <ConditionalBranchRulesField
          value={Array.isArray(value) ? (value as BranchRule[]) : []}
          onChange={(branches) => onChange(branches)}
          disabled={disabled}
          submitted={touched}
        />
      );

    case 'array': {
      // A list of text gets rows of inputs; any other item type is still edited as
      // JSON, because a row control cannot represent an object or a number list
      // honestly yet.
      const arrayField = field as ArrayFieldDescriptor;
      if (arrayField.items === 'text') {
        return (
          <TextListField
            label={label}
            description={describedText}
            value={value}
            onChange={onChange}
            required={renderLabel && field.required}
            disabled={disabled}
            maxItems={arrayField.maxItems}
            placeholder={placeholder}
            error={error}
            showError={Boolean(showError)}
            labelId={labelId}
            descriptionId={descriptionId}
            errorId={errorId}
          />
        );
      }
      return (
        <JsonEditorField
          label={label}
          description={describedText}
          value={value}
          onChange={onChange}
          upstream={upstream}
          referenceLabel={rawT('CANVAS.REFERENCE_INSERT')}
          required={renderLabel && field.required}
          disabled={disabled}
          error={renderLabel ? error : undefined}
          touched={touched}
        />
      );
    }
    case 'json':
      // Monaco, and it commits the PARSED value: the textarea this replaced sent
      // its raw string to `onChange`, so the first edit turned an object-typed
      // config field into a string that neither `jsonSchemaToZod` nor the runtime
      // accepts. Kept in step with the same case in `fields/FieldRenderer`.
      return (
        <JsonEditorField
          label={label}
          description={describedText}
          value={value}
          onChange={onChange}
          upstream={upstream}
          referenceLabel={rawT('CANVAS.REFERENCE_INSERT')}
          required={renderLabel && field.required}
          disabled={disabled}
          // The JSON field keeps its own parse error: only it knows the text does not parse.
          error={renderLabel ? error : undefined}
          touched={touched}
        />
      );

    case 'model_reference':
      return (
        <ModelReferenceField
          capability={(field as unknown as { capability?: Capability }).capability}
          label={label}
          description={describedText}
          required={renderLabel && field.required}
          value={value}
          onChange={onChange}
          error={error}
          showError={showErrorText}
        />
      );

    case 'agent_reference':
      // Agent picker — fetches selectable (active, published) agents live.
      return (
        <AgentReferenceField
          label={label}
          description={describedText}
          required={renderLabel && field.required}
          value={value}
          onChange={onChange}
          error={error}
          showError={showErrorText}
        />
      );

    case 'prompt_reference':
      return (
        <PromptReferenceField
          label={label}
          description={describedText}
          required={renderLabel && field.required}
          value={value}
          onChange={onChange}
          error={error}
          showError={showErrorText}
          allValues={allValues}
          onSetField={onSetField}
          modelFieldName={(field as { modelField?: string }).modelField}
        />
      );

    case 'integration_reference': {
      // Tenant integration picker — stores the selected
      // integrationId; deploy resolves it to a secretArn (fail closed).
      const integrationField = field as IntegrationReferenceFieldDescriptor;
      return (
        <IntegrationReferenceField
          integrationType={integrationField.integrationType}
          provider={integrationField.provider}
          authMethods={integrationField.authMethods}
          nodeType={ownNodeType}
          requireNodeType={integrationField.credentialScope === 'node_type'}
          helpUrl={integrationField.helpUrl}
          label={label}
          description={describedText}
          required={renderLabel && field.required}
          value={value}
          onChange={onChange}
          disabled={disabled}
          error={error}
          showError={showErrorText}
        />
      );
    }

    case 'canvas_node_reference':
      // Pick another node on this canvas instead of typing its opaque
      // instance id (map-items' processor).
      return (
        <CanvasNodeReferenceField
          ownInstanceId={ownInstanceId}
          label={label}
          description={describedText}
          required={renderLabel && field.required}
          value={value}
          onChange={onChange}
          error={error}
          showError={showErrorText}
          labelId={labelId}
          descriptionId={descriptionId}
          errorId={errorId}
          disabled={disabled}
        />
      );

    case 'representation_type':
      return (
        <RepresentationTypeField
          label={label}
          value={value}
          onChange={onChange}
          onSetField={onSetField}
          allValues={allValues}
          error={error}
          showError={showErrorText}
          t={t}
        />
      );

    case 'group': {
      // Nested object: render each child against a keyed subtree of `value` so
      // the SUBMITTED shape stays nested, which is what the backend config
      // schemas expect. This previously rendered an "unsupported field type"
      // chip, so every node shipping a group (map-items' chunking / processor /
      // failure_policy / reduce, mediaconvert's input / output ladder) had to be
      // configured as raw JSON or not at all.
      const groupChildren =
        (field as unknown as { children?: NodeFieldDescriptor[] }).children ?? [];
      const groupValue = (value ?? {}) as Record<string, unknown>;
      // Every change inside the group goes through one update of the group's
      // object, which also clears the children that depend on a changed child.
      const setChildren = (updates: Record<string, unknown>) =>
        onChange(applyFieldUpdates(groupChildren, groupValue, updates));
      return (
        <fieldset className="flex flex-col gap-3 rounded-lg border border-[var(--surface-border)] p-3">
          <legend className="px-1 text-sm font-medium text-[var(--color-text)]">
            {label}
            {field.required && renderLabel && <span className="text-danger ml-1">*</span>}
          </legend>
          {showDescription && (
            <p className="text-xs text-[var(--color-text-secondary)]">{describedText}</p>
          )}
          {groupChildren
            .filter((child) => isFieldVisible(child, groupValue))
            .map((child) => {
              // Zod keys a child issue under the joined path, so that is where
              // the child has to read its own error from.
              const childPath = `${path}.${child.name}`;
              return (
                <FieldControl
                  key={child.name}
                  field={child}
                  value={groupValue[child.name]}
                  onChange={(childValue) => setChildren({ [child.name]: childValue })}
                  onSetField={(name, childValue) => setChildren({ [name]: childValue })}
                  onSetFields={setChildren}
                  // Children resolve their own conditions against the GROUP's
                  // object, so a rule like "chunk_size only when strategy=size"
                  // reads naturally inside the group.
                  allValues={groupValue}
                  fieldPath={childPath}
                  errorsByPath={errorsByPath}
                  error={errorsByPath?.[childPath]}
                  touched={touched}
                  disabled={disabled}
                  // Children need the owning instance too: `map-items` declares
                  // `processor` as a group, so its `canvas_node_reference` child is
                  // the one field that MUST exclude the node it belongs to. Without
                  // this the picker's self-exclusion filter saw `undefined`,
                  // excluded nothing, and a map node could select itself as its own
                  // processor — caught only at deploy.
                  ownInstanceId={ownInstanceId}
                  ownNodeType={ownNodeType}
                  upstream={upstream}
                  suppliedVariables={suppliedVariables}
                  t={rawT}
                />
              );
            })}
          {showErrorText && (
            <p id={errorId} className="text-xs text-danger">
              {error}
            </p>
          )}
        </fieldset>
      );
    }

    case 'keyvalue':
      // Five shipped nodes declare a keyvalue field (analyze-image.slots,
      // analyze-text.slots, generate-text.slots, send-email.attachments,
      // store-embeddings.metadata). Every one of them rendered an "unsupported
      // field type" chip, so those fields could only be set by hand-editing the
      // pipeline JSON.
      return (
        <KeyValueField
          label={label}
          description={describedText}
          value={value}
          onChange={onChange}
          required={renderLabel && field.required}
          disabled={disabled}
          error={error}
          showError={Boolean(showError)}
          labelId={labelId}
          descriptionId={descriptionId}
          errorId={errorId}
        />
      );

    case 'prompt_slots':
      // The prompt-running nodes' `slots`: rows come from the bound prompt's
      // declared slots (the sibling `prompt` field), not from memory — the same
      // check the pipelines save runs server-side as PIPE_018–020.
      return (
        <PromptSlotsField
          label={label}
          description={describedText}
          value={value}
          onChange={onChange}
          allValues={allValues}
          promptFieldName={(field as { promptField?: string }).promptField}
          suppliedVariables={suppliedVariables}
          required={renderLabel && field.required}
          disabled={disabled}
          error={error}
          showError={Boolean(showError)}
          labelId={labelId}
          descriptionId={descriptionId}
          errorId={errorId}
        />
      );

    case 'code': {
      // Monaco, in the language the manifest declares. `json` has its own case
      // above because it must commit a PARSED value; a code field is text.
      const language = (field as unknown as { language?: string }).language || 'plaintext';
      return (
        <div className="flex flex-col gap-1">
          <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
            {label}
            {field.required && renderLabel && <span className="text-danger ml-1">*</span>}
          </Label>
          <CodeEditor
            value={String(value ?? '')}
            onChange={(next) => onChange(next)}
            language={language}
            height={200}
            readOnly={disabled}
            ariaLabel={label}
            ariaDescribedBy={a11y['aria-describedby']}
            invalid={Boolean(showError)}
          />
          {showDescription && (
            <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
              {describedText}
            </p>
          )}
          {showErrorText && (
            <p id={errorId} className="text-xs text-danger">
              {error}
            </p>
          )}
        </div>
      );
    }

    case 'variable':
      // A payload expression. Same control as text, but the placeholder teaches
      // the syntax rather than leaving the author to guess it.
      return (
        <div className="flex flex-col gap-1">
          <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
            {label}
            {field.required && renderLabel && <span className="text-danger ml-1">*</span>}
          </Label>
          <Input
            {...a11y}
            placeholder={placeholder ?? '{{ inputs.data.detail.asset_id }}'}
            value={String(value ?? '')}
            onChange={(val) => onChange(val)}
            disabled={disabled}
            className={showError ? 'border-danger font-mono' : 'font-mono'}
          />
          {showDescription && (
            <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
              {describedText}
            </p>
          )}
          {showErrorText && (
            <p id={errorId} className="text-xs text-danger">
              {error}
            </p>
          )}
        </div>
      );

    case 'color':
      return (
        <div className="flex flex-col gap-1">
          <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
            {label}
            {field.required && renderLabel && <span className="text-danger ml-1">*</span>}
          </Label>
          <div className="flex items-center gap-2">
            {/* Native swatch: the OS picker is better than anything worth
                building here, and it is keyboard accessible. The hex input is
                the accessible-name carrier and the copy/paste path. */}
            <input
              type="color"
              aria-label={t('FORM.COLOR_SWATCH_LABEL', { label })}
              value={/^#[0-9a-fA-F]{6}$/.test(String(value ?? '')) ? String(value) : '#000000'}
              onChange={(event) => onChange(event.target.value)}
              disabled={disabled}
              className="h-9 w-10 cursor-pointer rounded border border-[var(--surface-border)] bg-transparent"
            />
            <Input
              {...a11y}
              placeholder="#000000"
              value={String(value ?? '')}
              onChange={(val) => onChange(val)}
              disabled={disabled}
              className={showError ? 'border-danger w-32 font-mono' : 'w-32 font-mono'}
            />
          </div>
          {showDescription && (
            <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
              {describedText}
            </p>
          )}
          {showErrorText && (
            <p id={errorId} className="text-xs text-danger">
              {error}
            </p>
          )}
        </div>
      );

    case 'file': {
      const fileField = field as unknown as { accept?: string | null; maxSizeMb?: number | null };
      return (
        <FileNameField
          label={label}
          description={describedText}
          value={value}
          onChange={onChange}
          required={renderLabel && field.required}
          disabled={disabled}
          accept={fileField.accept}
          maxSizeMb={fileField.maxSizeMb}
          error={error}
          showError={Boolean(showError)}
          labelId={labelId}
          descriptionId={descriptionId}
          errorId={errorId}
          ariaDescribedBy={a11y['aria-describedby']}
        />
      );
    }

    case 'conditional': {
      // A branch of child fields: whichever side of `condition` currently holds
      // is the side that renders. The children are rendered by THIS renderer, so
      // a conditional branch supports every field type without a second
      // implementation — the duplication that produced the two renderers in the
      // first place.
      const conditionalField = field as unknown as {
        condition?: Record<string, unknown>;
        thenFields?: NodeFieldDescriptor[];
        elseFields?: NodeFieldDescriptor[];
      };
      const holds = evaluateFieldCondition(conditionalField.condition, allValues);
      const branch = (holds ? conditionalField.thenFields : conditionalField.elseFields) ?? [];
      return (
        <div className="flex flex-col gap-3">
          {showDescription && (
            <p className="text-xs text-[var(--color-text-secondary)]">{describedText}</p>
          )}
          {branch
            .filter((child) => isFieldVisible(child, allValues))
            .map((child) => {
              const childPath = `${path}.${child.name}`;
              return (
                <FieldControl
                  key={child.name}
                  field={child}
                  value={allValues[child.name]}
                  onChange={(childValue) => onSetField(child.name, childValue)}
                  onSetField={onSetField}
                  onSetFields={onSetFields}
                  allValues={allValues}
                  fieldPath={childPath}
                  errorsByPath={errorsByPath}
                  error={errorsByPath?.[childPath] ?? errorsByPath?.[child.name]}
                  touched={touched}
                  disabled={disabled}
                  ownInstanceId={ownInstanceId}
                  ownNodeType={ownNodeType}
                  upstream={upstream}
                  suppliedVariables={suppliedVariables}
                  t={rawT}
                />
              );
            })}
          {showErrorText && (
            <p id={errorId} className="text-xs text-danger">
              {error}
            </p>
          )}
        </div>
      );
    }

    default:
      return null;
  }
}
