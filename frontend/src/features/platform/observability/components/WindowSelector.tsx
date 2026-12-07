/**
 * WindowSelector — the time range every panel on the page is brushed to.
 *
 * A button group rather than a dropdown: there are five options, switching between
 * them is the main interaction on this page during an incident, and a dropdown would
 * cost two clicks and hide the current value behind a label.
 */

import { useI18n } from '@/i18n';
import { ToggleButton, ToggleButtonGroup } from '@/shared/components/ui/primitives';
import { OBSERVABILITY_WINDOWS, type ObservabilityWindow } from '../types';

export interface WindowSelectorProps {
  /** Undefined while zoomed into a custom range: no label is what the page shows. */
  value: ObservabilityWindow | undefined;
  onChange: (window: ObservabilityWindow) => void;
  disabled?: boolean;
}

export function WindowSelector({ value, onChange, disabled = false }: WindowSelectorProps) {
  const { t } = useI18n('settings');

  // ToggleButton rather than a styled Button: selection is real component state
  // there, announced by React Aria (`aria-pressed`) without being hand-rolled, and
  // the pressed visual comes from the primitive so it matches every other toggle in
  // the app. The group primitive is presentational only, so the accessible grouping
  // still goes on a wrapper — without a group name a screen reader reads five bare
  // durations with no indication of what they select.
  return (
    <div role="group" aria-label={t('PLATFORM_OBSERVABILITY.WINDOW.LABEL')}>
      <ToggleButtonGroup>
        {OBSERVABILITY_WINDOWS.map((window) => (
          <ToggleButton
            key={window}
            size="sm"
            isSelected={window === value}
            isDisabled={disabled}
            onChange={(selected) => {
              // Single-select semantics over independent toggles: selecting is the
              // only action, so deselecting the active window is a no-op rather
              // than a state with no window at all.
              if (selected) onChange(window);
            }}
          >
            {t(`PLATFORM_OBSERVABILITY.WINDOW.${window.toUpperCase()}`)}
          </ToggleButton>
        ))}
      </ToggleButtonGroup>
    </div>
  );
}
