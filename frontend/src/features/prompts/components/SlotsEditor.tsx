/**
 * SlotsEditor — render-time value injections.
 *
 * Slots are deliberately **not** shown in the same list as template variables.
 * The two look alike (both are named placeholders) and behave nothing alike: a
 * template variable is substituted into the content tree at import time and frozen
 * into the published version, while a slot is filled per invocation and is the only
 * thing `/compile` accepts. Presenting them together is what made v1's single
 * `variables` list ambiguous, and an author who confuses them ships a prompt that
 * either cannot be reused or cannot be parameterised.
 *
 * Bounds are per-type on purpose: `maxLength` on a number and `minItems` on a
 * string are inert, so offering them invites values that never take effect.
 */

import { useI18n } from '@/i18n';
import { Button, Chip, Input, Surface, Switch } from '@/shared/components/ui/primitives';
import type { PiiPolicy, PromptSlot, SlotSourceBinding, SlotType } from '../types';
import {
  PII_POLICIES,
  piiPolicyLabelKey,
  SLOT_SOURCE_BINDINGS,
  SLOT_TYPES,
  slotTypeLabelKey,
  sourceBindingLabelKey,
} from '../utils/labels';
import type { Keyed } from '../utils/editorModel';
import { EnumSelect } from './EnumSelect';

const MAX_SLOTS = 50;
/** `^[a-zA-Z_][a-zA-Z0-9_]*$` — a slot name has to be a `{{...}}`-safe identifier. */
const SLOT_NAME_PATTERN = /^[a-zA-Z_][a-zA-Z0-9_]*$/;

interface SlotsEditorProps {
  slots: Keyed<PromptSlot>[];
  /** Slot names referenced by `{{...}}` in a segment body, for the unused/undeclared hints. */
  referencedNames: ReadonlySet<string>;
  onPatch: (key: string, patch: Partial<PromptSlot>) => void;
  onRemove: (key: string) => void;
  onAdd: () => void;
  isDisabled?: boolean;
}

export function SlotsEditor({
  slots,
  referencedNames,
  onPatch,
  onRemove,
  onAdd,
  isDisabled = false,
}: SlotsEditorProps) {
  const { t } = useI18n('prompts');

  const declared = new Set(slots.map((row) => row.value.name).filter(Boolean));
  const undeclared = [...referencedNames].filter((name) => !declared.has(name));

  return (
    <div className="space-y-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-text">{t('EDITOR.SLOTS')}</h3>
          <p className="text-xs text-text-secondary">{t('EDITOR.SLOTS_HINT')}</p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          onPress={onAdd}
          isDisabled={isDisabled || slots.length >= MAX_SLOTS}
        >
          {t('EDITOR.ADD_SLOT')}
        </Button>
      </div>

      {undeclared.length > 0 ? (
        <div className="rounded-lg bg-status-warning-bg px-3 py-2">
          <p className="text-xs text-status-warning-text">{t('EDITOR.UNDECLARED_SLOTS')}</p>
          <div className="mt-1 flex flex-wrap gap-1">
            {undeclared.map((name) => (
              <Chip key={name} size="sm" className="bg-surface text-text-secondary">
                {name}
              </Chip>
            ))}
          </div>
        </div>
      ) : null}

      {slots.length === 0 ? (
        <p className="rounded-lg border border-dashed border-border px-4 py-6 text-center text-sm text-text-secondary">
          {t('EDITOR.NO_SLOTS')}
        </p>
      ) : (
        <div className="space-y-3">
          {slots.map((row) => (
            <SlotRow
              key={row.key}
              rowKey={row.key}
              slot={row.value}
              isReferenced={!row.value.name || referencedNames.has(row.value.name)}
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

// One slot

interface SlotRowProps {
  rowKey: string;
  slot: PromptSlot;
  isReferenced: boolean;
  isDisabled: boolean;
  onPatch: (key: string, patch: Partial<PromptSlot>) => void;
  onRemove: (key: string) => void;
}

function SlotRow({ rowKey, slot, isReferenced, isDisabled, onPatch, onRemove }: SlotRowProps) {
  const { t } = useI18n('prompts');
  const nameInvalid = slot.name.length > 0 && !SLOT_NAME_PATTERN.test(slot.name);

  /**
   * Retyping a slot clears the bounds the new type cannot express.
   *
   * A leftover `maxItems` on a slot retyped from `array` to `string` is invisible
   * (the field is gone) but still saved, so the author later sees a constraint they
   * have no way to find in the UI.
   */
  const handleType = (type: SlotType) => {
    onPatch(rowKey, {
      type,
      maxLength: type === 'string' ? slot.maxLength : null,
      min: type === 'number' ? slot.min : null,
      max: type === 'number' ? slot.max : null,
      minItems: type === 'array' ? slot.minItems : null,
      maxItems: type === 'array' ? slot.maxItems : null,
    });
  };

  return (
    <Surface variant="raised" className="space-y-3 p-3">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Input
          label={t('EDITOR.SLOT_NAME')}
          size="sm"
          value={slot.name}
          onChange={(name) => onPatch(rowKey, { name })}
          isDisabled={isDisabled}
          maxLength={100}
          placeholder="user_question"
        />
        <EnumSelect<SlotType>
          label={t('EDITOR.SLOT_TYPE')}
          value={slot.type}
          options={SLOT_TYPES}
          labelKey={slotTypeLabelKey}
          onChange={handleType}
          isDisabled={isDisabled}
        />
        <EnumSelect<SlotSourceBinding>
          label={t('EDITOR.SOURCE_BINDING')}
          value={slot.sourceBinding}
          options={SLOT_SOURCE_BINDINGS}
          labelKey={sourceBindingLabelKey}
          onChange={(sourceBinding) => onPatch(rowKey, { sourceBinding })}
          isDisabled={isDisabled}
        />
        <EnumSelect<PiiPolicy>
          label={t('EDITOR.PII_POLICY')}
          value={slot.piiPolicy}
          options={PII_POLICIES}
          labelKey={piiPolicyLabelKey}
          onChange={(piiPolicy) => onPatch(rowKey, { piiPolicy })}
          isDisabled={isDisabled}
        />
      </div>

      <Input
        label={t('EDITOR.DESCRIPTION')}
        size="sm"
        value={slot.description ?? ''}
        onChange={(description) => onPatch(rowKey, { description })}
        isDisabled={isDisabled}
        maxLength={500}
      />

      {/* Type-specific bounds. */}
      <div className="grid gap-3 sm:grid-cols-3">
        {slot.type === 'string' ? (
          <>
            <NumberField
              label={t('EDITOR.MAX_LENGTH')}
              value={slot.maxLength}
              min={1}
              onChange={(maxLength) => onPatch(rowKey, { maxLength })}
              isDisabled={isDisabled}
            />
            <NumberField
              label={t('EDITOR.MAX_TOKENS')}
              value={slot.maxTokens}
              min={1}
              onChange={(maxTokens) => onPatch(rowKey, { maxTokens })}
              isDisabled={isDisabled}
            />
          </>
        ) : null}
        {slot.type === 'number' ? (
          <>
            <NumberField
              label={t('EDITOR.MIN')}
              value={slot.min}
              onChange={(min) => onPatch(rowKey, { min })}
              isDisabled={isDisabled}
            />
            <NumberField
              label={t('EDITOR.MAX')}
              value={slot.max}
              onChange={(max) => onPatch(rowKey, { max })}
              isDisabled={isDisabled}
            />
          </>
        ) : null}
        {slot.type === 'array' ? (
          <>
            <NumberField
              label={t('EDITOR.MIN_ITEMS')}
              value={slot.minItems}
              min={0}
              onChange={(minItems) => onPatch(rowKey, { minItems })}
              isDisabled={isDisabled}
            />
            <NumberField
              label={t('EDITOR.MAX_ITEMS')}
              value={slot.maxItems}
              min={0}
              onChange={(maxItems) => onPatch(rowKey, { maxItems })}
              isDisabled={isDisabled}
            />
          </>
        ) : null}
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <Switch
          isSelected={slot.required ?? false}
          onChange={(required) => onPatch(rowKey, { required })}
          isDisabled={isDisabled}
        >
          {t('EDITOR.REQUIRED')}
        </Switch>
        {!isReferenced ? (
          <Chip size="sm" className="bg-status-warning-bg text-status-warning-text">
            {t('EDITOR.SLOT_UNUSED')}
          </Chip>
        ) : null}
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

      {nameInvalid ? (
        <p className="text-xs text-status-error-text">{t('EDITOR.SLOT_NAME_INVALID')}</p>
      ) : null}
    </Surface>
  );
}

// NumberField

interface NumberFieldProps {
  label: string;
  value: number | null | undefined;
  min?: number;
  onChange: (value: number | null) => void;
  isDisabled?: boolean;
}

/**
 * A nullable numeric bound.
 *
 * Empty means "no bound" — distinct from `0`, which for `minItems` is a real
 * constraint. So an empty string maps to `null` rather than to `0`, and an
 * unparseable one is ignored instead of clearing the author's value.
 */
export function NumberField({ label, value, min, onChange, isDisabled }: NumberFieldProps) {
  return (
    <Input
      label={label}
      size="sm"
      type="number"
      inputMode="numeric"
      value={value === null || value === undefined ? '' : String(value)}
      onChange={(text) => {
        if (!text.trim()) {
          onChange(null);
          return;
        }
        const parsed = Number(text);
        if (!Number.isFinite(parsed)) return;
        if (min !== undefined && parsed < min) return;
        onChange(parsed);
      }}
      isDisabled={isDisabled}
    />
  );
}
