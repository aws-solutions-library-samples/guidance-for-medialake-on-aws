/**
 * The two inputs of a catalog field that the create dialog and the detail dialog share:
 *
 * * the unit, one of the closed set (`FIELD_UNITS`), for a `number` or `integer` field only.
 *   There is no free text: the screens format a number from its unit and cannot format a unit
 *   they cannot parse. Once a published version references the field the unit is frozen and is
 *   drawn as read-only text.
 * * the translated display names, one row per language the app ships besides the default. The
 *   field's own display name is the default and the English text.
 */

import { supportedLanguages, useI18n } from '@/i18n';
import { Input, Select, SelectItem } from '@/shared/components/ui/primitives';
import { FIELD_UNITS, type FieldUnit } from '../domain';

/** The default language: its text is the field's `displayName`, so it has no row. */
const DEFAULT_LANGUAGE = 'en';

interface UnitSelectProps {
  value: FieldUnit | null;
  /** A published version references the field: the unit is shown, not offered. */
  frozen?: boolean;
  isDisabled?: boolean;
  onChange: (unit: FieldUnit | null) => void;
}

export function UnitSelect({
  value,
  frozen = false,
  isDisabled = false,
  onChange,
}: UnitSelectProps) {
  const { t } = useI18n(['schema']);
  if (frozen) {
    return (
      <div data-testid="field-unit-readonly">
        <p className="text-sm font-medium text-text">{t('FIELDS.FIELD_UNIT')}</p>
        <p className="text-sm text-text-secondary">
          {value ? t(`FIELDS.UNITS.${value.toUpperCase()}`) : t('FIELDS.UNIT_NONE')}
        </p>
        <p className="text-[11px] text-text-secondary">{t('FIELDS.UNIT_FROZEN')}</p>
      </div>
    );
  }
  const items = FIELD_UNITS.map((id) => ({ id, label: t(`FIELDS.UNITS.${id.toUpperCase()}`) }));
  return (
    <div className="space-y-1">
      <Select
        label={t('FIELDS.FIELD_UNIT')}
        data-testid="field-unit-select"
        items={items}
        selectedKey={value}
        isDisabled={isDisabled}
        placeholder={t('FIELDS.UNIT_NONE')}
        clearAction={{ label: t('FIELDS.UNIT_CLEAR') }}
        onSelectionChange={(key) => onChange(key === null ? null : (String(key) as FieldUnit))}
      >
        {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
      </Select>
      {value && (
        <p className="text-[11px] text-text-secondary">
          {t(`FIELDS.UNIT_DESCRIPTIONS.${value.toUpperCase()}`)}
        </p>
      )}
    </div>
  );
}

interface DisplayNameRowsProps {
  value: Record<string, string>;
  isDisabled?: boolean;
  onChange: (next: Record<string, string>) => void;
}

export function DisplayNameRows({ value, isDisabled = false, onChange }: DisplayNameRowsProps) {
  const { t } = useI18n(['schema']);
  const languages = supportedLanguages.filter((language) => language.code !== DEFAULT_LANGUAGE);
  if (languages.length === 0) return null;
  return (
    <fieldset className="space-y-2" data-testid="field-display-names">
      <legend className="text-sm font-medium text-text">{t('FIELDS.DISPLAY_NAMES')}</legend>
      <p className="text-[11px] text-text-secondary">{t('FIELDS.DISPLAY_NAMES_HINT')}</p>
      {languages.map((language) => (
        <Input
          key={language.code}
          label={t('FIELDS.DISPLAY_NAME_IN', { language: language.nativeName })}
          value={value[language.code] ?? ''}
          isDisabled={isDisabled}
          onChange={(text) => onChange({ ...value, [language.code]: text })}
        />
      ))}
    </fieldset>
  );
}

interface ValueNameRowsProps {
  /** The enum field's own values, in stored order: no other value gets a row. */
  values: readonly string[];
  value: Record<string, Record<string, string>>;
  isDisabled?: boolean;
  onChange: (next: Record<string, Record<string, string>>) => void;
}

/**
 * The names of an enum field's values, one row per value and language. Unlike a field's display
 * name, a value has no default text, so English has a row too: a value with no name in the
 * user's language falls back to English, then to the stored value.
 */
export function ValueNameRows({ values, value, isDisabled = false, onChange }: ValueNameRowsProps) {
  const { t } = useI18n(['schema']);
  if (values.length === 0) return null;
  return (
    <fieldset className="space-y-3" data-testid="field-value-names">
      <legend className="text-sm font-medium text-text">{t('FIELDS.VALUE_NAMES')}</legend>
      <p className="text-[11px] text-text-secondary">{t('FIELDS.VALUE_NAMES_HINT')}</p>
      {values.map((stored) => (
        <div key={stored} className="space-y-1" data-testid={`value-names-${stored}`}>
          <p className="font-mono text-xs text-text-secondary">{stored}</p>
          <div className="grid grid-cols-2 gap-2">
            {supportedLanguages.map((language) => (
              <Input
                key={language.code}
                label={t('FIELDS.VALUE_NAME_IN', { value: stored, language: language.nativeName })}
                value={value[stored]?.[language.code] ?? ''}
                isDisabled={isDisabled}
                onChange={(text) =>
                  onChange({ ...value, [stored]: { ...value[stored], [language.code]: text } })
                }
              />
            ))}
          </div>
        </div>
      ))}
    </fieldset>
  );
}
