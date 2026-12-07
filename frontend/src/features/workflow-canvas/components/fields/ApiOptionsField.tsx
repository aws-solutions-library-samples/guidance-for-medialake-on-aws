/**
 * ApiOptionsField — select / multiselect whose options are fetched from an
 * `api:` options source declared on a field descriptor (see
 * {@link useApiFieldOptions}). Used by NodeForm for fields like the connector
 * filter and pipeline selector, and by connector settings (an S3 bucket).
 *
 * A source that carries a sibling (`{integrationId}`) waits for it: nothing is
 * fetched and the field says so until the sibling has a value. A source that
 * fills siblings (`sets=endpoint:endpoint`) reports them through `onPick`
 * together with the chosen value, so the host can set all of them at once.
 */

import { Select, SelectItem, Chip, Input, Spinner } from '@/shared/components/ui/primitives';
import { Label } from '@/config/design-system';
import { useI18n } from '@/i18n';
import {
  parseSiblingSetters,
  siblingValuesFromPick,
  useApiFieldOptions,
} from './useApiFieldOptions';

export interface ApiOptionsFieldProps {
  optionsSource: string;
  label: string;
  description?: string;
  required?: boolean;
  multiple: boolean;
  value: unknown;
  onChange: (value: unknown) => void;
  /**
   * A single option was chosen: its value, and the sibling values the source's
   * `sets=` hint fills from the chosen item (empty when it declares none). When
   * given it replaces `onChange` for a pick, so the host can commit the value and
   * the siblings in one update.
   */
  onPick?: (value: string, siblings: Record<string, unknown>) => void;
  /** The siblings' current values, substituted for `{sibling}` in the source. */
  siblingValues?: Record<string, unknown>;
  /**
   * The options are suggestions, not the complete set (`options_strict: false`):
   * when they cannot be listed, the field becomes a text input instead of a dead
   * end, so a value the list would have offered can still be entered.
   */
  allowCustomValue?: boolean;
  disabled?: boolean;
  error?: string;
  showError?: boolean;
}

export function ApiOptionsField({
  optionsSource,
  label,
  description,
  required,
  multiple,
  value,
  onChange,
  onPick,
  siblingValues,
  allowCustomValue = false,
  disabled = false,
  error,
  showError,
}: ApiOptionsFieldProps) {
  const { t } = useI18n('workflows');
  const {
    data: fetched = [],
    isLoading,
    isError,
    isWaiting,
  } = useApiFieldOptions(optionsSource, siblingValues);

  const selectedValues = multiple ? ((value as string[] | undefined) ?? []) : [];
  const selectedSingle = !multiple && value ? String(value) : null;

  // The configured value must ALWAYS be selectable/displayable, even when the
  // options list does not contain it (a value beyond the fetched page, or one
  // with no registry record — e.g. a schema-pinned namespace). Without this
  // the select renders its placeholder and a configured node looks empty.
  const options = (() => {
    const known = new Set(fetched.map((o) => o.value));
    const missing = [
      ...(selectedSingle && !known.has(selectedSingle) ? [selectedSingle] : []),
      ...selectedValues.filter((v) => !known.has(v)),
    ];
    return missing.length > 0
      ? [...missing.map((v) => ({ value: v, label: v, item: undefined })), ...fetched]
      : fetched;
  })();

  const handleSelection = (key: string | null) => {
    if (!key) return;
    const keyStr = String(key);
    if (multiple) {
      const current = new Set(selectedValues);
      if (current.has(keyStr)) {
        current.delete(keyStr);
      } else {
        current.add(keyStr);
      }
      onChange(Array.from(current));
      return;
    }
    if (onPick) {
      const picked = fetched.find((o) => o.value === keyStr);
      onPick(keyStr, siblingValuesFromPick(parseSiblingSetters(optionsSource), picked?.item));
      return;
    }
    onChange(keyStr);
  };

  // A single value that may be entered by hand, because the list could not offer it.
  const typedEntry = allowCustomValue && !multiple && !isLoading && (isError || !fetched.length);

  return (
    <div className="flex flex-col gap-1">
      <Label className="text-sm font-medium text-[var(--color-text)]">
        {label}
        {required && <span className="text-danger ml-1">*</span>}
      </Label>

      {isWaiting ? (
        <p className="text-xs text-[var(--color-text-secondary)] py-2">
          {t('FORM.SELECT_PARENT_FIRST')}
        </p>
      ) : isLoading ? (
        <div className="flex items-center gap-2 py-2">
          <Spinner size="sm" />
          <span className="text-sm text-text-secondary">{t('LABELS.LOADING')}</span>
        </div>
      ) : typedEntry ? (
        <>
          {isError && <p className="text-xs text-danger">{t('FORM.ASYNC_OPTIONS_ENTER_VALUE')}</p>}
          <Input
            aria-label={label}
            value={String(value ?? '')}
            onChange={(next) => onChange(next)}
            disabled={disabled}
          />
        </>
      ) : isError ? (
        <p className="text-xs text-danger">{t('FORM.ASYNC_OPTIONS_ERROR')}</p>
      ) : (
        <Select
          aria-label={label}
          items={options.map((o) => ({ id: o.value, name: o.label }))}
          selectedKey={multiple ? null : selectedSingle}
          onSelectionChange={handleSelection}
          isDisabled={disabled}
        >
          {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
        </Select>
      )}

      {multiple && selectedValues.length > 0 && (
        <div className="flex flex-wrap gap-1 mt-1">
          {selectedValues.map((v) => {
            const opt = options.find((o) => o.value === v);
            return (
              <Chip
                key={v}
                variant="default"
                onClose={
                  disabled ? undefined : () => onChange(selectedValues.filter((sv) => sv !== v))
                }
              >
                {opt?.label ?? v}
              </Chip>
            );
          })}
        </div>
      )}

      {description && <p className="text-xs text-[var(--color-text-secondary)]">{description}</p>}
      {showError && error && <p className="text-xs text-danger">{error}</p>}
    </div>
  );
}

export default ApiOptionsField;
