/**
 * LayoutPresetSwitcher — one click (or one keystroke) to a named column layout.
 *
 * Lives in the asset-detail header because that is the page's own toolbar: always
 * visible, never scrolls, and already the place you go to act on THIS asset
 * rather than on the app. The alternative — burying it in app settings — would
 * make a per-task control into a preference, and switching layouts is something
 * you do several times while working a single asset, not once a quarter.
 *
 * A segmented group rather than a dropdown, for the same reason: three options
 * that you flip between repeatedly should cost one click, not two.
 *
 * Each button carries its keyboard shortcut in the tooltip, so the icons teach
 * the shortcuts rather than the shortcuts being a hidden expert path. They are
 * also listed in the `?` overlay.
 */

import { memo, useCallback, useRef, type KeyboardEvent } from 'react';
import { clsx } from 'clsx';
import { Columns3, MonitorPlay, PanelRight } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Tooltip } from '@/shared/components/ui/primitives';
import {
  SELECTABLE_LAYOUT_PRESETS,
  type AssetLayoutPreset,
  type SelectableLayoutPreset,
} from '../../store/layout-presets';

/** Icon + i18n keys + shortcut digit per preset, in switcher order. */
const PRESET_META: Record<
  SelectableLayoutPreset,
  {
    Icon: React.ComponentType<{ className?: string; size?: number }>;
    labelKey: string;
    hintKey: string;
    shortcut: string;
  }
> = {
  // Three columns — the shape of the layout is the icon.
  balanced: {
    Icon: Columns3,
    labelKey: 'DETAIL.LAYOUT.BALANCED',
    hintKey: 'DETAIL.LAYOUT.BALANCED_HINT',
    shortcut: '1',
  },
  // Right panel emphasised — where the width goes.
  metadata: {
    Icon: PanelRight,
    labelKey: 'DETAIL.LAYOUT.METADATA',
    hintKey: 'DETAIL.LAYOUT.METADATA_HINT',
    shortcut: '2',
  },
  // A screen playing media, NOT a fullscreen arrow — fullscreen is already F and
  // means something else (the browser takes over the display).
  theater: {
    Icon: MonitorPlay,
    labelKey: 'DETAIL.LAYOUT.THEATER',
    hintKey: 'DETAIL.LAYOUT.THEATER_HINT',
    shortcut: '3',
  },
};

export interface LayoutPresetSwitcherProps {
  /** The preset currently in effect; `custom` highlights nothing. */
  activePreset: AssetLayoutPreset;
  /** Apply a preset. */
  onSelect: (preset: SelectableLayoutPreset) => void;
  /** Hidden below the xl breakpoint, where the layout is single-panel anyway. */
  className?: string;
}

export const LayoutPresetSwitcher = memo(function LayoutPresetSwitcher({
  activePreset,
  onSelect,
  className,
}: LayoutPresetSwitcherProps) {
  const { t } = useI18n(['assets', 'common']);
  const buttonRefs = useRef<Array<HTMLButtonElement | null>>([]);

  /**
   * Arrow / Home / End across the group, with selection following focus.
   *
   * A `radiogroup` is a composite widget: it is ONE tab stop and the arrows move
   * within it (WAI-ARIA radio group pattern). Without this the three buttons were
   * three separate tab stops and the arrows did nothing, which is the wrong
   * contract for the role the group already advertised.
   *
   * Selection follows focus, as it does for radios everywhere — arriving on a
   * preset applies it, so the layout previews as you arrow through rather than
   * making you commit blind.
   */
  const handleKeyDown = useCallback(
    (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
      const count = SELECTABLE_LAYOUT_PRESETS.length;
      let nextIndex: number;

      switch (event.key) {
        case 'ArrowRight':
        case 'ArrowDown':
          nextIndex = (index + 1) % count;
          break;
        case 'ArrowLeft':
        case 'ArrowUp':
          nextIndex = (index - 1 + count) % count;
          break;
        case 'Home':
          nextIndex = 0;
          break;
        case 'End':
          nextIndex = count - 1;
          break;
        default:
          return;
      }

      event.preventDefault();
      const next = SELECTABLE_LAYOUT_PRESETS[nextIndex];
      if (next) {
        onSelect(next);
        buttonRefs.current[nextIndex]?.focus();
      }
    },
    [onSelect]
  );

  // `custom` checks nothing, so without this the group would have NO tab stop
  // and become unreachable by keyboard the moment a divider was dragged.
  const activeIndex = SELECTABLE_LAYOUT_PRESETS.indexOf(activePreset as SelectableLayoutPreset);
  const focusableIndex = activeIndex >= 0 ? activeIndex : 0;

  return (
    <div
      // `group` semantics, not `tablist`: these do not switch panels of content,
      // they change the geometry of the page. A radiogroup is the honest mapping —
      // one of three mutually exclusive states, or none of them when custom.
      role="radiogroup"
      aria-label={t('DETAIL.LAYOUT.GROUP_LABEL')}
      data-testid="layout-preset-switcher"
      className={clsx(
        'flex items-center gap-0.5 rounded-lg border border-border/60 bg-surface/60 p-0.5',
        className
      )}
    >
      {SELECTABLE_LAYOUT_PRESETS.map((preset, index) => {
        const { Icon, labelKey, hintKey, shortcut } = PRESET_META[preset];
        const isActive = activePreset === preset;
        return (
          <Tooltip
            key={preset}
            content={t('DETAIL.LAYOUT.TOOLTIP', {
              label: t(labelKey),
              hint: t(hintKey),
              shortcut,
            })}
            placement="bottom"
          >
            <button
              ref={(el) => {
                buttonRefs.current[index] = el;
              }}
              type="button"
              role="radio"
              aria-checked={isActive}
              // The accessible name is the preset; the shortcut and the rationale
              // ride in `title` so AT users are not read a keyboard hint mid-label.
              aria-label={t(labelKey)}
              // ONE key with placeholders, not three translated fragments glued
              // together here: a translator needs to reorder the parts and choose
              // the separator, and neither is possible if the sentence is assembled
              // outside `t()`.
              title={t('DETAIL.LAYOUT.TOOLTIP', {
                label: t(labelKey),
                hint: t(hintKey),
                shortcut,
              })}
              data-testid={`layout-preset-${preset}`}
              tabIndex={index === focusableIndex ? 0 : -1}
              onClick={() => onSelect(preset)}
              onKeyDown={(event) => handleKeyDown(event, index)}
              className={clsx(
                'flex h-7 w-7 items-center justify-center rounded-md',
                'transition-colors duration-150',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                isActive
                  ? 'bg-primary/15 text-primary'
                  : 'text-text-secondary hover:bg-primary/10 hover:text-text'
              )}
            >
              <Icon className="h-4 w-4" aria-hidden="true" />
            </button>
          </Tooltip>
        );
      })}
    </div>
  );
});
