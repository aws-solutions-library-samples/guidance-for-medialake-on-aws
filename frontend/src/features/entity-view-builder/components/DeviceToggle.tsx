/**
 * The device toggle — three widths, one pressed at a time.
 *
 * `aria-pressed` rather than `radiogroup`: the `Button` primitive does not forward `role`
 * or `aria-checked` (RAC filters them), which was probed and filed
 * as a defect. `aria-pressed` DOES pass, and the `sr-only` "selected" text
 * closes WCAG 1.4.1 so the active width is never conveyed by fill colour alone.
 *
 * Sizes are inline styles for the `Button`-composes-with-clsx reason recorded in
 * `CanvasSection`'s `ControlButton`.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { DEVICE_WIDTHS, type DeviceKind } from '../store';

const GLYPHS: Record<DeviceKind, string> = { desktop: '🖥', tablet: '▯', phone: '📱' };

export function DeviceToggle({
  device,
  onChange,
}: {
  device: DeviceKind;
  onChange: (device: DeviceKind) => void;
}) {
  const { t } = useI18n('entities');
  const kinds = Object.keys(DEVICE_WIDTHS) as DeviceKind[];

  return (
    <div
      className="flex items-center gap-0.5 rounded border border-[var(--surface-border)] p-0.5"
      role="group"
      aria-label={t('VIEW_BUILDER.CANVAS.DEVICE_GROUP')}
      data-testid="builder-device-toggle"
    >
      {kinds.map((kind) => {
        const selected = kind === device;
        return (
          <Button
            key={kind}
            variant="unstyled"
            onPress={() => onChange(kind)}
            aria-pressed={selected}
            aria-label={t(`VIEW_BUILDER.CANVAS.DEVICE_${kind.toUpperCase()}`, {
              width: DEVICE_WIDTHS[kind],
            })}
            data-testid={`builder-device-${kind}`}
            className={clsx(
              'flex items-center justify-center rounded text-[11px]',
              selected
                ? 'bg-[color-mix(in_srgb,var(--color-primary)_18%,transparent)] text-text'
                : 'text-text-secondary hover:text-text'
            )}
            style={{ width: 28, height: 22, padding: 0 }}
          >
            <span aria-hidden="true">{GLYPHS[kind]}</span>
            {selected ? (
              <span className="sr-only">{t('VIEW_BUILDER.CANVAS.DEVICE_SELECTED')}</span>
            ) : null}
          </Button>
        );
      })}
    </div>
  );
}
