/**
 * TemplateVariablesEditor — import-time structural substitutions.
 *
 * A template variable is not a slot. It names a JSON-pointer location in the
 * content tree (`substituteInto`) whose value is replaced when the prompt is
 * imported from a template, and at publish it is `frozen` into the version — so it
 * is a *build-time* parameter, whereas a slot is a *call-time* one. `/compile`
 * accepts slots only.
 *
 * That distinction is the reason this panel exists separately from
 * {@link ./SlotsEditor}, and the reason the copy here leads with `substituteInto`:
 * a template variable with no pointer substitutes nothing, which is silent at save
 * and inexplicable at import.
 */

import { useI18n } from '@/i18n';
import { Button, Input, Surface, Switch } from '@/shared/components/ui/primitives';
import type { TemplateVariable } from '../types';
import type { Keyed } from '../utils/editorModel';

const MAX_TEMPLATE_VARIABLES = 50;

interface TemplateVariablesEditorProps {
  templateVariables: Keyed<TemplateVariable>[];
  onPatch: (key: string, patch: Partial<TemplateVariable>) => void;
  onRemove: (key: string) => void;
  onAdd: () => void;
  isDisabled?: boolean;
}

export function TemplateVariablesEditor({
  templateVariables,
  onPatch,
  onRemove,
  onAdd,
  isDisabled = false,
}: TemplateVariablesEditorProps) {
  const { t } = useI18n('prompts');

  return (
    <div className="space-y-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-text">{t('EDITOR.TEMPLATE_VARIABLES')}</h3>
          <p className="text-xs text-text-secondary">{t('EDITOR.TEMPLATE_VARIABLES_HINT')}</p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          onPress={onAdd}
          isDisabled={isDisabled || templateVariables.length >= MAX_TEMPLATE_VARIABLES}
        >
          {t('EDITOR.ADD_TEMPLATE_VARIABLE')}
        </Button>
      </div>

      {templateVariables.length === 0 ? (
        <p className="rounded-lg border border-dashed border-border px-4 py-6 text-center text-sm text-text-secondary">
          {t('EDITOR.NO_TEMPLATE_VARIABLES')}
        </p>
      ) : (
        <div className="space-y-3">
          {templateVariables.map((row) => (
            <TemplateVariableRow
              key={row.key}
              rowKey={row.key}
              variable={row.value}
              isDisabled={isDisabled}
              onPatch={onPatch}
              onRemove={onRemove}
            />
          ))}
        </div>
      )}
    </div>
  );
}

// One template variable

interface TemplateVariableRowProps {
  rowKey: string;
  variable: TemplateVariable;
  isDisabled: boolean;
  onPatch: (key: string, patch: Partial<TemplateVariable>) => void;
  onRemove: (key: string) => void;
}

/**
 * `value` is typed `unknown` on the wire (a substitution can inject any JSON), but
 * it is edited as text and stored as a string. A structural substitution whose
 * value is an object is a template-authoring concern, not a prompt-authoring one —
 * templates supply those, and forcing a JSON editor here would make the common case
 * (a name, a tone, a label) needlessly fussy.
 */
function TemplateVariableRow({
  rowKey,
  variable,
  isDisabled,
  onPatch,
  onRemove,
}: TemplateVariableRowProps) {
  const { t } = useI18n('prompts');
  const pointerMissing = variable.name.length > 0 && !variable.substituteInto;

  return (
    <Surface variant="raised" className="space-y-3 p-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <Input
          label={t('EDITOR.VARIABLE_NAME')}
          size="sm"
          value={variable.name}
          onChange={(name) => onPatch(rowKey, { name })}
          isDisabled={isDisabled}
          maxLength={100}
          placeholder="brand_voice"
        />
        <Input
          label={t('EDITOR.SUBSTITUTE_INTO')}
          size="sm"
          value={variable.substituteInto}
          onChange={(substituteInto) => onPatch(rowKey, { substituteInto })}
          isDisabled={isDisabled}
          maxLength={200}
          placeholder="segments.0.templateBody"
        />
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <Input
          label={t('EDITOR.DEFAULT_VALUE')}
          size="sm"
          value={
            typeof variable.value === 'string' ? variable.value : stringifyValue(variable.value)
          }
          onChange={(text) => onPatch(rowKey, { value: text.length > 0 ? text : null })}
          isDisabled={isDisabled}
        />
        <Input
          label={t('EDITOR.DESCRIPTION')}
          size="sm"
          value={variable.description ?? ''}
          onChange={(description) => onPatch(rowKey, { description })}
          isDisabled={isDisabled}
          maxLength={500}
        />
      </div>

      <div className="flex flex-wrap items-center gap-4">
        <Switch
          isSelected={variable.required ?? true}
          onChange={(required) => onPatch(rowKey, { required })}
          isDisabled={isDisabled}
        >
          {t('EDITOR.REQUIRED')}
        </Switch>
        <Switch
          isSelected={variable.frozen ?? true}
          onChange={(frozen) => onPatch(rowKey, { frozen })}
          isDisabled={isDisabled}
        >
          {t('EDITOR.FROZEN')}
        </Switch>
        <Button
          variant="ghost"
          size="sm"
          className="ml-auto text-status-error-text"
          onPress={() => onRemove(rowKey)}
          isDisabled={isDisabled}
        >
          {t('EDITOR.REMOVE')}
        </Button>
      </div>

      <p className="text-xs text-text-secondary">{t('EDITOR.FROZEN_HINT')}</p>

      {pointerMissing ? (
        <p className="text-xs text-status-error-text">{t('EDITOR.SUBSTITUTE_INTO_REQUIRED')}</p>
      ) : null}
    </Surface>
  );
}

/** Render a non-string wire value for display without throwing on a cycle. */
function stringifyValue(value: unknown): string {
  if (value === null || value === undefined) return '';
  try {
    return JSON.stringify(value) ?? '';
  } catch {
    return '';
  }
}
