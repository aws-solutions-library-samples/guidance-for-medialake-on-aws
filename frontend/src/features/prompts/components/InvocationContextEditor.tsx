/**
 * InvocationContextEditor — how the prompt expects to be invoked.
 *
 * This block is what the Models Service's *integration* gate reads: a prompt that
 * declares tool bindings will not route to a destination that cannot expose tools,
 * and a `windowed` history policy without a window is a render-time failure. So the
 * two coupled fields are coupled here too — `window` only appears for `windowed`,
 * where the backend requires `>= 1`.
 *
 * Tool bindings mirror the output contract's XOR: a binding's input schema is either
 * a pinned `schemaRef` or an inline `inputSchema`, never both, for the same
 * drift reason.
 */

import { useI18n } from '@/i18n';
import { Button, Input, Radio, RadioGroup, Surface } from '@/shared/components/ui/primitives';
import type { HistoryPolicyKind, InvocationMode, ToolBinding } from '../types';
import {
  HISTORY_POLICY_KINDS,
  historyPolicyLabelKey,
  INVOCATION_MODES,
  invocationModeLabelKey,
} from '../utils/labels';
import { appendRow, blankToolBinding, type EditorInvocationContext } from '../utils/editorModel';
import { EnumSelect } from './EnumSelect';
import { JsonField } from './JsonField';
import { NumberField } from './SlotsEditor';
import { SchemaRefPicker } from './SchemaRefPicker';

const MAX_TOOL_BINDINGS = 50;

interface InvocationContextEditorProps {
  invocationContext: EditorInvocationContext;
  onChange: (invocationContext: EditorInvocationContext) => void;
  onJsonValidityChange: (fieldKey: string, isValid: boolean) => void;
  isDisabled?: boolean;
}

export function InvocationContextEditor({
  invocationContext,
  onChange,
  onJsonValidityChange,
  isDisabled = false,
}: InvocationContextEditorProps) {
  const { t } = useI18n('prompts');
  const { historyPolicy, toolBindings } = invocationContext;

  const patch = (next: Partial<EditorInvocationContext>) =>
    onChange({ ...invocationContext, ...next });

  /**
   * Leaving `windowed` clears the window.
   *
   * The backend only accepts `window >= 1` and only reads it for `windowed`, so a
   * value left behind on `full` is dead weight that reappears the moment someone
   * switches back and assumes it was deliberate.
   */
  const handleHistoryKind = (kind: HistoryPolicyKind) =>
    patch({
      historyPolicy: { kind, window: kind === 'windowed' ? (historyPolicy.window ?? 10) : null },
    });

  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-sm font-semibold text-text">{t('EDITOR.INVOCATION_CONTEXT')}</h3>
        <p className="text-xs text-text-secondary">{t('EDITOR.INVOCATION_CONTEXT_HINT')}</p>
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <EnumSelect<InvocationMode>
          label={t('EDITOR.INVOCATION_MODE')}
          value={invocationContext.invocationMode}
          options={INVOCATION_MODES}
          labelKey={invocationModeLabelKey}
          onChange={(invocationMode) => patch({ invocationMode })}
          isDisabled={isDisabled}
        />
        <EnumSelect<HistoryPolicyKind>
          label={t('EDITOR.HISTORY_POLICY')}
          value={historyPolicy.kind}
          options={HISTORY_POLICY_KINDS}
          labelKey={historyPolicyLabelKey}
          onChange={handleHistoryKind}
          isDisabled={isDisabled}
        />
        {historyPolicy.kind === 'windowed' ? (
          <NumberField
            label={t('EDITOR.HISTORY_WINDOW')}
            value={historyPolicy.window}
            min={1}
            onChange={(window) =>
              patch({ historyPolicy: { ...historyPolicy, window: window ?? 1 } })
            }
            isDisabled={isDisabled}
          />
        ) : null}
      </div>

      <Input
        label={t('EDITOR.GUARDRAIL_REF')}
        size="sm"
        value={invocationContext.guardrailRef ?? ''}
        onChange={(text) => patch({ guardrailRef: text.trim() ? text : null })}
        isDisabled={isDisabled}
        maxLength={200}
        placeholder="bedrock-guardrail-id"
      />
      <p className="text-xs text-text-secondary">{t('EDITOR.GUARDRAIL_REF_HINT')}</p>

      {/* --- tool bindings -------------------------------------------------- */}
      <div className="space-y-3">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h4 className="text-sm font-semibold text-text">{t('EDITOR.TOOL_BINDINGS')}</h4>
            <p className="text-xs text-text-secondary">{t('EDITOR.TOOL_BINDINGS_HINT')}</p>
          </div>
          <Button
            variant="secondary"
            size="sm"
            isDisabled={isDisabled || toolBindings.length >= MAX_TOOL_BINDINGS}
            onPress={() =>
              patch({ toolBindings: appendRow(toolBindings, blankToolBinding(), 'tool') })
            }
          >
            {t('EDITOR.ADD_TOOL_BINDING')}
          </Button>
        </div>

        {toolBindings.length === 0 ? (
          <p className="rounded-lg border border-dashed border-border px-4 py-4 text-center text-xs text-text-secondary">
            {t('EDITOR.NO_TOOL_BINDINGS')}
          </p>
        ) : (
          toolBindings.map((row) => (
            <ToolBindingRow
              key={row.key}
              rowKey={row.key}
              binding={row.value}
              isDisabled={isDisabled}
              onJsonValidityChange={onJsonValidityChange}
              onPatch={(next) =>
                patch({
                  toolBindings: toolBindings.map((item) =>
                    item.key === row.key ? { ...item, value: { ...item.value, ...next } } : item
                  ),
                })
              }
              onRemove={() =>
                patch({ toolBindings: toolBindings.filter((item) => item.key !== row.key) })
              }
            />
          ))
        )}
      </div>
    </div>
  );
}

// One tool binding

interface ToolBindingRowProps {
  rowKey: string;
  binding: ToolBinding;
  isDisabled: boolean;
  onJsonValidityChange: (fieldKey: string, isValid: boolean) => void;
  onPatch: (next: Partial<ToolBinding>) => void;
  onRemove: () => void;
}

function ToolBindingRow({
  rowKey,
  binding,
  isDisabled,
  onJsonValidityChange,
  onPatch,
  onRemove,
}: ToolBindingRowProps) {
  const { t } = useI18n('prompts');
  const bindingKind = binding.schemaRef ? 'schemaRef' : 'inputSchema';

  return (
    <Surface variant="raised" className="space-y-3 p-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <Input
          label={t('EDITOR.TOOL_NAME')}
          size="sm"
          value={binding.name}
          onChange={(name) => onPatch({ name })}
          isDisabled={isDisabled}
          maxLength={100}
          placeholder="search_assets"
        />
        <Input
          label={t('EDITOR.DESCRIPTION')}
          size="sm"
          value={binding.description ?? ''}
          onChange={(description) => onPatch({ description })}
          isDisabled={isDisabled}
          maxLength={1000}
        />
      </div>

      <RadioGroup
        label={t('EDITOR.SCHEMA_BINDING')}
        value={bindingKind}
        onChange={(kind) =>
          kind === 'schemaRef' ? onPatch({ inputSchema: null }) : onPatch({ schemaRef: null })
        }
        isDisabled={isDisabled}
      >
        <Radio value="schemaRef">{t('EDITOR.BINDING_SCHEMA_REF')}</Radio>
        <Radio value="inputSchema">{t('EDITOR.BINDING_INLINE')}</Radio>
      </RadioGroup>

      {bindingKind === 'schemaRef' ? (
        <SchemaRefPicker
          label={t('EDITOR.TOOL_INPUT_SCHEMA_REF')}
          value={binding.schemaRef}
          onChange={(schemaRef) => onPatch({ schemaRef, inputSchema: null })}
          isDisabled={isDisabled}
        />
      ) : (
        <JsonField
          label={t('EDITOR.TOOL_INPUT_SCHEMA')}
          value={binding.inputSchema}
          onChange={(inputSchema, isValid) => {
            onJsonValidityChange(`tool:${rowKey}:inputSchema`, isValid);
            if (isValid) onPatch({ inputSchema, schemaRef: null });
          }}
          isDisabled={isDisabled}
          rows={6}
        />
      )}

      <Button
        variant="ghost"
        size="sm"
        className="text-status-error-text"
        onPress={onRemove}
        isDisabled={isDisabled}
      >
        {t('EDITOR.REMOVE')}
      </Button>
    </Surface>
  );
}
