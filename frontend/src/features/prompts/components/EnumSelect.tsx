/**
 * EnumSelect — a `Select` over a string-union option list.
 *
 * The v2 content model is mostly closed enums (role, contentType, renderAs,
 * slot type, sourceBinding, piiPolicy, enforcementMode, onUnsupported,
 * invocationMode, historyPolicy.kind), and the primitive `Select` wants
 * `T extends object` with an `id`. Rather than hand-building the same
 * `items.map(v => ({id: v}))` wrapper at each of those call sites, this adapts
 * the union to the primitive once and keeps the `onChange` callback typed as the
 * union — so `onSelectionChange` handing back a widened `string` can't leak an
 * unrepresentable value into the draft.
 */

import { useI18n } from '@/i18n';
import { Select, SelectItem } from '@/shared/components/ui/primitives';

interface EnumSelectProps<T extends string> {
  label?: string;
  'aria-label'?: string;
  value: T;
  options: readonly T[];
  /** Maps an option to its i18n key (the `*LabelKey` helpers in `../utils/labels`). */
  labelKey: (value: T) => string;
  onChange: (value: T) => void;
  /** Read-only editors disable the control like every sibling Input/Switch. */
  isDisabled?: boolean;
  className?: string;
}

export function EnumSelect<T extends string>({
  label,
  'aria-label': ariaLabel,
  value,
  options,
  labelKey,
  onChange,
  isDisabled,
  className,
}: EnumSelectProps<T>) {
  const { t } = useI18n('prompts');
  const items = options.map((option) => ({ id: option }));

  return (
    <Select
      label={label}
      aria-label={ariaLabel}
      items={items}
      selectedKey={value}
      isDisabled={isDisabled}
      // The primitive widens the key to `string`; narrow it back by looking the
      // value up in the option list so an unknown key is dropped rather than
      // written into the draft.
      onSelectionChange={(key) => {
        const match = options.find((option) => option === key);
        if (match !== undefined) onChange(match);
      }}
      className={className}
    >
      {(item) => <SelectItem id={item.id}>{t(labelKey(item.id))}</SelectItem>}
    </Select>
  );
}
