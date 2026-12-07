/**
 * NodeForm — a whole settings form rendered from declared field descriptors.
 *
 * The node settings panel renders its parameters through `node-panel/ParameterForm`;
 * this form stays for the surfaces that edit a declared-settings record outside the
 * canvas (a connector's settings, a watched source's settings). Each field renders
 * through {@link FieldControl}, the control the panel uses, so a field type looks and
 * validates the same in both. Validates via jsonSchemaToZod(configSchema) and
 * populates defaults from default_values.
 */

import { useState, useCallback, useEffect, useMemo } from 'react';
import { Button, Separator, Spinner } from '@/shared/components/ui/primitives';
import { clsx } from 'clsx';
import { Save, RotateCcw, AlertCircle, CheckCircle } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { jsonSchemaToZod } from '../utils/jsonSchemaToZod';
import { schemaIssueMessage } from '../utils/schemaIssueMessage';
import { crossFieldConstraintErrors, CONSTRAINT_FIELDS } from '../utils/nodeFieldConstraints';
import { unboundRequiredIntegrationFields } from '../utils/integrationReference';
import {
  applyFieldUpdates,
  compactFormValues,
  pruneEmptyOptionalGroups,
} from '../utils/formValues';
import type { NodeFieldDescriptor } from '../api/nodeTypes';
import type { UpstreamNode } from './ReferencePicker';
import { isFieldVisible } from '../utils/fieldVisibility';
import { FieldControl } from './FieldControl';
import type { z } from 'zod';

// Props

export interface NodeFormProps {
  /**
   * Upstream nodes and their declared output fields, for the reference picker.
   *
   * A parameter is very often not a literal but a `{{nodes.<alias>.output.<path>}}`
   * reference — 2,646 of them across the shipped pipelines. Passing the upstream
   * contract in lets the form offer those fields instead of leaving the author to
   * read prose and hand-type a path. Omitted (or empty) simply hides the affordance.
   */
  upstream?: UpstreamNode[];
  /** Field descriptors from the API response */
  fields: NodeFieldDescriptor[];
  /** JSON Schema (draft-07) for validation. Defaults to `{}` (validates as `z.any()`). */
  configSchema?: Record<string, unknown>;
  /** Default values from the API response */
  defaultValues: Record<string, unknown>;
  /** Callback when form is submitted with validated values */
  onSubmit: (values: Record<string, unknown>) => void;
  /** Callback when form is reset */
  onReset?: () => void;
  /**
   * Live values, emitted on every field change.
   *
   * OPT-IN and deliberately not a controlled-component conversion: the form owns
   * its state (validation, touched, cross-field errors) and this is a read-only
   * mirror for surfaces that need the CURRENT values without a submit. "Save as
   * preset" is the case that forced it — it used to be handed the merged defaults,
   * so editing a field and saving a preset without submitting the form first
   * captured the pre-edit config.
   */
  onValuesChange?: (values: Record<string, unknown>) => void;
  /** Whether the form is in a loading state */
  isLoading?: boolean;
  /**
   * Hide the form's own Reset/Submit footer.
   *
   * For hosts that own the commit action — a dialog with its own Cancel/Save pair,
   * where a second submit button inside the form would be ambiguous about which
   * one saves. Such a host reads values through {@link onValuesChange} and is
   * responsible for its own validation gate (the per-field errors below still
   * render as the user types, so the feedback is not lost).
   */
  hideActions?: boolean;
  /**
   * Instance id of the node being configured. Only needed by fields that
   * reference OTHER nodes on the canvas (see CanvasNodeReferenceField) so the
   * node cannot reference itself.
   */
  ownInstanceId?: string;
  /**
   * Top-level fields shown but not editable — settings fixed once their record
   * exists (a connector's bucket or Source). Rendered through each control's
   * own disabled state, so they still read as the value they hold.
   */
  readOnlyFields?: readonly string[];
  /**
   * Errors from outside the form — a server's refusal — keyed by dotted field path
   * (`prefixFilter.include`). Each is shown beside its field whether or not the
   * field was touched. The host clears them when they no longer apply.
   */
  errors?: Record<string, string>;
  /**
   * Validate against `configSchema` on every change, not only on submit.
   *
   * For hosts that hide the footer ({@link hideActions}) and gate their own commit
   * on the schema: without it a field the person got wrong is never marked, and the
   * host's disabled Save says nothing about why. Errors still show only for fields
   * the person has touched. An empty value is judged as absent, as the host sends it.
   */
  validateOnChange?: boolean;
  /**
   * Node type (catalog id) being configured. A credential field scoped by node type
   * (`credentialScope: 'node_type'`) lists only integrations classified for it.
   */
  ownNodeType?: string;
  /** Custom class name */
  className?: string;
}

// Form state

interface FormState {
  values: Record<string, unknown>;
  errors: Record<string, string>;
  touched: Record<string, boolean>;
  isSubmitting: boolean;
  submitStatus: 'idle' | 'success' | 'error';
}

// NodeForm

export function NodeForm({
  fields,
  configSchema = {},
  defaultValues,
  onSubmit,
  onReset,
  onValuesChange,
  isLoading = false,
  hideActions = false,
  ownInstanceId,
  ownNodeType,
  upstream,
  readOnlyFields,
  errors: externalErrors,
  validateOnChange = false,
  className,
}: NodeFormProps) {
  const { t } = useI18n('workflows');

  // Convert configSchema to Zod schema on mount / when schema changes
  const zodSchema = useMemo<z.ZodTypeAny>(() => jsonSchemaToZod(configSchema), [configSchema]);

  // One schema problem in words, from the value it is about (``root`` is what was
  // validated). Zod's own messages are not shown: see schemaIssueMessage.
  const issueText = useCallback(
    (issue: z.core.$ZodIssue, root: unknown): string => {
      const actual = issue.path.reduce<unknown>(
        (node, key) =>
          node && typeof node === 'object'
            ? (node as Record<string, unknown>)[String(key)]
            : undefined,
        root
      );
      const message = schemaIssueMessage(issue, actual);
      return t(message.key, message.params);
    },
    [t]
  );

  // Form state initialized from defaultValues
  const [formState, setFormState] = useState<FormState>(() => ({
    values: { ...defaultValues },
    errors: {},
    touched: {},
    isSubmitting: false,
    submitStatus: 'idle',
  }));

  // Re-apply cross-field constraint messages over an existing error map: drop
  // stale ones (the pairing was fixed), add current ones. Per-field schema errors
  // are left untouched — they are owned by `validate`.
  const nextErrors = useCallback(
    (existing: Record<string, string>, values: Record<string, unknown>) => {
      const current = crossFieldConstraintErrors(values);
      const merged: Record<string, string> = {};
      for (const [field, message] of Object.entries(existing)) {
        // Messages on constraint-owned fields are re-derived below, so a fixed
        // pairing does not leave its complaint on screen.
        if (!CONSTRAINT_FIELDS.has(field)) merged[field] = message;
      }
      for (const [field, messageKey] of Object.entries(current)) {
        merged[field] = t(messageKey);
      }
      return merged;
    },
    [t]
  );

  // Schema errors for the values as they will be sent (an empty value is absent),
  // keyed by dotted path — for live validation. Each problem is said in words (see
  // schemaIssueMessage); a missing value reads as "required".
  const liveSchemaErrors = useCallback(
    (values: Record<string, unknown>): Record<string, string> => {
      const compacted = compactFormValues(fields, values);
      const result = zodSchema.safeParse(compacted);
      if (result.success) return {};
      const out: Record<string, string> = {};
      for (const issue of result.error.issues) {
        const path = issue.path.join('.');
        if (out[path]) continue;
        out[path] = issueText(issue, compacted);
      }
      return out;
    },
    [fields, zodSchema, issueText]
  );

  // Handle field changes — one or several fields in ONE update (a picked option
  // that fills siblings), clearing the fields that depend on a changed one.
  const handleFieldsChange = useCallback(
    (updates: Record<string, unknown>) => {
      setFormState((prev) => {
        const newValues = applyFieldUpdates(fields, prev.values, updates);

        // Live validation replaces the schema errors wholesale; otherwise the
        // existing map (from the last submit) is carried and only the cross-field
        // messages are re-derived.
        const nextErrorMap = nextErrors(
          validateOnChange ? liveSchemaErrors(newValues) : prev.errors,
          newValues
        );
        // A constraint message lands on the field whose value should change,
        // which is not necessarily the field just edited (choosing modality
        // 'video' invalidates `execution`). Mark those touched so the message is
        // actually rendered — a field the author has not touched hides its error.
        const nextTouched = { ...prev.touched };
        for (const name of Object.keys(updates)) nextTouched[name] = true;
        for (const field of Object.keys(nextErrorMap)) {
          if (CONSTRAINT_FIELDS.has(field)) nextTouched[field] = true;
        }

        return {
          ...prev,
          values: newValues,
          touched: nextTouched,
          // Cross-field constraints are re-evaluated on every change so the
          // author sees an invalid PAIRING as soon as they create it, and sees it
          // clear as soon as they fix it — waiting for submit would let them
          // close the panel believing the combination is accepted.
          errors: nextErrorMap,
          submitStatus: 'idle',
        };
      });
    },
    [fields, nextErrors, validateOnChange, liveSchemaErrors]
  );

  const handleFieldChange = useCallback(
    (fieldName: string, value: unknown) => handleFieldsChange({ [fieldName]: value }),
    [handleFieldsChange]
  );

  // What the form emits: its values without the optional groups left blank, so an
  // untouched Flow-tag group is not set rather than `{key: '', value: ''}`.
  // Memoized for correctness, not speed: it is the effect dependency below, and a
  // fresh object per render would re-emit on every render of the host.
  const emittedValues = useMemo(
    () => pruneEmptyOptionalGroups(fields, formState.values),
    [fields, formState.values]
  );

  // Mirror live values outward. In an effect rather than inside the state updater
  // because the updater must stay pure — React may invoke it twice in StrictMode,
  // and calling a parent's setState from inside it would be a render-phase side
  // effect on someone else's component.
  useEffect(() => {
    onValuesChange?.(emittedValues);
  }, [emittedValues, onValuesChange]);

  // Validate the supplied values using the Zod schema
  const validate = useCallback(
    (values: Record<string, unknown>): boolean => {
      // Cross-field constraints first: a combination the runtime always refuses
      // (see nodeFieldConstraints) is invalid no matter what the per-field schema
      // says, and catching it here means the author is told at authoring time
      // instead of by a 4xx during execution.
      const crossField = crossFieldConstraintErrors(values);
      const crossFieldMessages: Record<string, string> = {};
      for (const [field, messageKey] of Object.entries(crossField)) {
        crossFieldMessages[field] = t(messageKey);
      }

      // A required integration left unbound is refused by the deploy
      // (INTEGRATION_NOT_CONFIGURED) whether or not the config schema lists it,
      // and Zod's generic "expected string" says nothing about what to do. Said
      // here, in words, and it wins over the schema message for the same field.
      const integrationMessages: Record<string, string> = {};
      for (const name of unboundRequiredIntegrationFields(fields, values, (field) =>
        isFieldVisible(field, values)
      )) {
        integrationMessages[name] = t('FORM.INTEGRATION_REFERENCE.REQUIRED');
      }

      const result = zodSchema.safeParse(values);
      if (result.success) {
        const messages = { ...crossFieldMessages, ...integrationMessages };
        setFormState((prev) => ({ ...prev, errors: messages }));
        return Object.keys(messages).length === 0;
      }
      const newErrors: Record<string, string> = {};
      for (const issue of result.error.issues) {
        const path = issue.path.join('.');
        if (!newErrors[path]) {
          newErrors[path] = issueText(issue, values);
        }
      }
      setFormState((prev) => ({
        ...prev,
        errors: { ...newErrors, ...crossFieldMessages, ...integrationMessages },
      }));
      return false;
    },
    [zodSchema, fields, t, issueText]
  );

  // Handle submit
  const handleSubmit = useCallback(() => {
    // Mark all fields as touched
    const allTouched: Record<string, boolean> = {};
    for (const field of fields) {
      allTouched[field.name] = true;
    }

    // Coerce JSON-typed fields from their edited string form into parsed
    // objects so they satisfy the (object) config schema. Invalid JSON
    // surfaces a per-field error instead of failing opaque schema validation.
    // Optional groups left blank are not submitted (see `emittedValues`).
    const coercedValues = { ...emittedValues };
    const jsonErrors: Record<string, string> = {};
    for (const field of fields) {
      if (field.type !== 'json') continue;
      const raw = coercedValues[field.name];
      if (typeof raw !== 'string') continue;
      const trimmed = raw.trim();
      if (trimmed === '') {
        coercedValues[field.name] = {};
        continue;
      }
      try {
        coercedValues[field.name] = JSON.parse(trimmed);
      } catch {
        jsonErrors[field.name] = t('PIPELINES.TRIGGERS.INVALID_JSON');
      }
    }

    if (Object.keys(jsonErrors).length > 0) {
      setFormState((prev) => ({
        ...prev,
        touched: allTouched,
        errors: { ...prev.errors, ...jsonErrors },
        submitStatus: 'error',
      }));
      return;
    }

    setFormState((prev) => ({ ...prev, touched: allTouched }));

    if (!validate(coercedValues)) {
      setFormState((prev) => ({ ...prev, submitStatus: 'error' }));
      return;
    }

    setFormState((prev) => ({ ...prev, isSubmitting: true }));
    try {
      onSubmit(coercedValues);
      setFormState((prev) => ({ ...prev, submitStatus: 'success', isSubmitting: false }));
    } catch (error) {
      logger.error('[NodeForm] Submit failed:', { error });
      setFormState((prev) => ({ ...prev, submitStatus: 'error', isSubmitting: false }));
    }
  }, [fields, validate, emittedValues, onSubmit, t]);

  // Handle reset
  const handleReset = useCallback(() => {
    setFormState({
      values: { ...defaultValues },
      errors: {},
      touched: {},
      isSubmitting: false,
      submitStatus: 'idle',
    });
    onReset?.();
  }, [defaultValues, onReset]);

  const errorCount = Object.keys(formState.errors).length;

  // The host's errors (a server's refusal) win over the form's own for the same
  // path, and are shown on untouched fields too — the person never edited the
  // field the server refused.
  const shownErrors =
    externalErrors && Object.keys(externalErrors).length > 0
      ? { ...formState.errors, ...externalErrors }
      : formState.errors;
  const hasExternalError = (name: string) =>
    Object.keys(externalErrors ?? {}).some((path) => path === name || path.startsWith(`${name}.`));
  const readOnly = new Set(readOnlyFields ?? []);

  return (
    <div className={clsx('flex w-full flex-col gap-4', className)}>
      {isLoading ? (
        <div className="flex items-center justify-center py-8">
          <Spinner size="lg" />
        </div>
      ) : (
        <div className="flex flex-col gap-4">
          {fields
            .filter((field) => isFieldVisible(field, formState.values))
            .map((field) => (
              <FieldControl
                key={field.name}
                field={field}
                value={formState.values[field.name]}
                onChange={(v) => handleFieldChange(field.name, v)}
                onSetField={(name, v) => handleFieldChange(name, v)}
                onSetFields={handleFieldsChange}
                allValues={formState.values}
                error={shownErrors[field.name]}
                errorsByPath={shownErrors}
                touched={formState.touched[field.name] || hasExternalError(field.name)}
                disabled={formState.isSubmitting || readOnly.has(field.name)}
                ownInstanceId={ownInstanceId}
                ownNodeType={ownNodeType}
                upstream={upstream}
                t={t}
              />
            ))}
        </div>
      )}

      <Separator />

      {!hideActions && (
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            {formState.submitStatus === 'success' && (
              <div className="flex items-center gap-1 text-success text-sm">
                <CheckCircle className="w-4 h-4" />
                <span>{t('FORM.SAVED')}</span>
              </div>
            )}
            {formState.submitStatus === 'error' && errorCount > 0 && (
              <div className="flex items-center gap-1 text-danger text-sm">
                <AlertCircle className="w-4 h-4" />
                <span>{t('FORM.VALIDATION_ERRORS', { count: errorCount })}</span>
              </div>
            )}
          </div>

          <div className="flex items-center gap-2">
            <Button
              variant="ghost"
              onPress={handleReset}
              isDisabled={formState.isSubmitting || isLoading}
            >
              <RotateCcw className="w-4 h-4" />
              {t('FORM.RESET')}
            </Button>
            <Button
              variant="primary"
              onPress={handleSubmit}
              isPending={formState.isSubmitting}
              isDisabled={isLoading}
            >
              <Save className="w-4 h-4" />
              {t('FORM.SUBMIT')}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

export default NodeForm;
