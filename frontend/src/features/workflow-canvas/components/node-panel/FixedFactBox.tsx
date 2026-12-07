/**
 * FixedFactBox — a parameter the configuration fixes.
 *
 * Not a disabled control: a read-only box with the value, the reason and "Change
 * <field>", which focuses the field that decides it. Facts are never tab stops; only
 * their link is.
 */

import { useId } from 'react';
import { Button, FieldBox, StatusChip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

export interface FixedFactBoxProps {
  /** The parameter's label, translated. */
  label: string;
  /** The value as words, or the "Not used" sentence. */
  value: string;
  /** Why it is fixed. */
  reason?: string | null;
  /** `fixed-lock` for a value nothing in the panel changes, `fixed-link` for one another field decides. */
  kind?: 'fixed-lock' | 'fixed-link';
  /** The deciding field's label, translated, with the jump to it. */
  change?: { field: string; onPress: () => void };
  /** For scrolling and the error summary. */
  name?: string;
}

export function FixedFactBox({
  label,
  value,
  reason,
  kind = 'fixed-link',
  change,
  name,
}: FixedFactBoxProps) {
  const { t } = useI18n('workflows');
  const labelId = useId();
  return (
    <FieldBox
      data-param={name}
      data-fact=""
      role="group"
      aria-labelledby={labelId}
      label={
        <>
          <span id={labelId} className="text-sm font-medium text-[var(--color-text)]">
            {label}
          </span>
          <StatusChip kind={kind}>{t('NODE_PANEL.CHIP.FIXED')}</StatusChip>
        </>
      }
      help={
        <span className="flex flex-wrap items-center gap-x-2">
          <span className="text-[var(--color-text)]">{value}</span>
          {reason && <span>· {reason}</span>}
          {change && (
            <Button
              variant="ghost"
              size="sm"
              className="h-auto px-1 py-0 text-xs"
              onPress={change.onPress}
            >
              {t('NODE_PANEL.FIELD.CHANGE_FIELD', { field: change.field })}
            </Button>
          )}
        </span>
      }
    />
  );
}
