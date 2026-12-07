/**
 * NodePanelHeader — the panel's header.
 *
 * Row 1: icon, the step name (2 lines, then an ellipsis; the full name is its tooltip and
 * accessible name), the version chip, then the ⋯ menu, the pin count (a pin and a number,
 * its words in the tooltip and accessible name) with its reset, and Close. Under the
 * title, only when one applies: the node's own title in muted text for a renamed step, and
 * the Update available chip, which opens Docs › Change Log. Row 2: the summary, clamped to
 * 2 lines with More, beside a fixed 208 px Preset slot (a small label and a compact select),
 * so nothing in it can widen into the summary.
 */

import type { ReactNode } from 'react';
import { MoreHorizontal, Pin, RotateCcw, X } from 'lucide-react';
import {
  Button,
  Chip,
  ClampedText,
  Menu,
  MenuItem,
  Tooltip,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { isRenamed } from './panelText';

export interface NodePanelHeaderProps {
  titleId: string;
  /** The step name (the draft's label). */
  stepName: string;
  /** The node type's title, in English as the manifest ships it: step names derive from it. */
  nodeTitle: string;
  /** The title in the reader's language, shown under a renamed step. Default: `nodeTitle`. */
  nodeTitleLabel?: string;
  icon?: string;
  version: string;
  summary: string;
  /** Fields shown on the node with the draft's pins. */
  pinCount: number;
  /** The draft has pin overrides to reset. */
  hasPinOverrides: boolean;
  onResetPins: () => void;
  onSaveAsPreset: () => void;
  onResetDefaults: () => void;
  onClose: () => void;
  /** A newer version exists. */
  updateAvailable?: boolean;
  onOpenChangeLog: () => void;
  /** Preset select and provenance chip. */
  preset?: ReactNode;
  isBusy?: boolean;
}

export function NodePanelHeader({
  titleId,
  stepName,
  nodeTitle,
  nodeTitleLabel,
  icon,
  version,
  summary,
  pinCount,
  hasPinOverrides,
  onResetPins,
  onSaveAsPreset,
  onResetDefaults,
  onClose,
  updateAvailable,
  onOpenChangeLog,
  preset,
  isBusy,
}: NodePanelHeaderProps) {
  const { t } = useI18n('workflows');
  const renamed = isRenamed(stepName, nodeTitle);
  return (
    <header className="flex flex-col gap-2 px-4 pt-3">
      <div className="flex items-start gap-2.5">
        {icon && (
          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-[var(--color-primary)]">
            <DynamicIcon icon={icon} className="h-3.5 w-3.5 text-text-on-primary" />
          </span>
        )}
        <div className="flex min-h-7 min-w-0 flex-1 flex-col justify-center gap-0.5">
          <div className="flex min-w-0 items-center gap-2">
            <Tooltip content={stepName}>
              <h2
                id={titleId}
                tabIndex={-1}
                className="line-clamp-2 min-w-0 break-words text-[15px] font-semibold leading-5 text-[var(--color-text)] outline-none"
              >
                {stepName}
              </h2>
            </Tooltip>
            <Chip
              size="sm"
              variant="default"
              className="shrink-0"
              aria-label={t('NODE_PANEL.HEADER.VERSION', { version })}
            >
              {version}
            </Chip>
          </div>
          {(renamed || updateAvailable) && (
            <div className="flex flex-wrap items-center gap-2 text-xs">
              {renamed && (
                <span className="text-[var(--color-text-secondary)]">
                  {nodeTitleLabel ?? nodeTitle}
                </span>
              )}
              {updateAvailable && (
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-auto px-1.5 py-0.5 text-xs"
                  onPress={onOpenChangeLog}
                >
                  <span
                    aria-hidden="true"
                    className="mr-1 h-1.5 w-1.5 rounded-full bg-[var(--color-primary)]"
                  />
                  {t('NODE_PANEL.HEADER.UPDATE_AVAILABLE')}
                </Button>
              )}
            </div>
          )}
        </div>
        <div className="flex h-7 shrink-0 items-center gap-0.5 whitespace-nowrap">
          <Menu
            placement="bottom end"
            onAction={(key) => {
              if (key === 'save-as-preset') onSaveAsPreset();
              if (key === 'reset-defaults') onResetDefaults();
            }}
            menuChildren={
              <>
                <MenuItem id="save-as-preset">{t('NODE_PANEL.MENU.SAVE_AS_PRESET')}</MenuItem>
                <MenuItem id="reset-defaults" textValue={t('NODE_PANEL.MENU.RESET_DEFAULTS')}>
                  <span className="flex flex-col">
                    <span>{t('NODE_PANEL.MENU.RESET_DEFAULTS')}</span>
                    <span className="text-xs text-[var(--color-text-secondary)]">
                      {t('NODE_PANEL.MENU.RESET_DEFAULTS_HINT')}
                    </span>
                  </span>
                </MenuItem>
              </>
            }
          >
            <Button
              variant="ghost"
              size="sm"
              isIconOnly
              aria-label={t('NODE_PANEL.HEADER.MENU')}
              isDisabled={isBusy}
            >
              <MoreHorizontal className="h-4 w-4" aria-hidden="true" />
            </Button>
          </Menu>
          <Tooltip content={t('NODE_PANEL.HEADER.PINS', { count: pinCount })}>
            <span
              role="img"
              tabIndex={0}
              aria-label={t('NODE_PANEL.HEADER.PINS', { count: pinCount })}
              className="inline-flex h-7 items-center gap-1 rounded-md px-1.5 text-xs tabular-nums text-[var(--color-text-secondary)] outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
            >
              <Pin className="h-3.5 w-3.5" aria-hidden="true" />
              {pinCount}
            </span>
          </Tooltip>
          {hasPinOverrides && (
            <Tooltip content={t('NODE_PANEL.HEADER.RESET_PINS')}>
              <Button
                variant="ghost"
                size="sm"
                isIconOnly
                aria-label={t('NODE_PANEL.HEADER.RESET_PINS')}
                onPress={onResetPins}
                isDisabled={isBusy}
              >
                <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
              </Button>
            </Tooltip>
          )}
          <Button
            variant="ghost"
            size="sm"
            isIconOnly
            aria-label={t('NODE_PANEL.HEADER.CLOSE')}
            onPress={onClose}
            isDisabled={isBusy}
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </Button>
        </div>
      </div>
      <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
        <div className="min-w-[200px] flex-1 text-[13px] leading-[18px] text-[var(--color-text-secondary)]">
          <ClampedText lines={2}>{summary}</ClampedText>
        </div>
        {preset && (
          <div className="flex w-[208px] shrink-0 items-start gap-2">
            <span
              aria-hidden="true"
              className="mt-[7px] text-xs text-[var(--color-text-secondary)]"
            >
              {t('NODE_PANEL.HEADER.PRESET')}
            </span>
            <div className="flex min-w-0 flex-1 flex-col gap-1">{preset}</div>
          </div>
        )}
      </div>
    </header>
  );
}
