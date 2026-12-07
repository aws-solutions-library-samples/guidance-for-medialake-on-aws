/**
 * WidgetHeader Component
 *
 * Common header component for dashboard widgets with title, icon, and action buttons.
 */

import { Button, Spinner, Tooltip } from '@/shared/components/ui/primitives';
import { RefreshCw, Maximize2, X } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import type { WidgetHeaderProps } from '../types';

export function WidgetHeader({
  title,
  icon,
  onExpand,
  onRefresh,
  onRemove,
  isLoading = false,
  isDraggable = true,
  filterSlot,
  className,
}: WidgetHeaderProps) {
  const { t } = useI18n(['common']);

  return (
    <div
      className={clsx(
        'flex items-center justify-between px-3 py-2',
        // Themed hairline — border-white/10 was invisible on light themes.
        'border-b border-[var(--surface-border)]',
        isDraggable && 'cursor-move',
        className
      )}
    >
      {/* Title and Icon */}
      <div className="flex items-center gap-2 min-w-0">
        <span className="text-text-secondary flex-shrink-0">{icon}</span>
        <h3 className="text-sm font-semibold text-text truncate">{title}</h3>
        {isLoading && <Spinner size="sm" className="ml-2" />}
      </div>

      {/* Filter slot */}
      {filterSlot && <div className="flex items-center gap-1 ml-2">{filterSlot}</div>}

      {/* Action Buttons */}
      <div className="flex items-center gap-0.5 flex-shrink-0 ml-auto opacity-40 transition-opacity duration-200 group-hover/widget:opacity-100">
        {/* Refresh Button */}
        {onRefresh && (
          <Tooltip content={t('TOOLTIPS.REFRESH')}>
            <Button
              isIconOnly
              size="sm"
              variant="ghost"
              onPress={onRefresh}
              isDisabled={isLoading}
              aria-label={t('ACCESSIBILITY.REFRESH_WIDGET')}
              className="min-w-unit-7 h-7 w-7"
            >
              <RefreshCw
                className={clsx(
                  'w-4 h-4 text-text-secondary hover:text-text',
                  isLoading && 'animate-spin'
                )}
              />
            </Button>
          </Tooltip>
        )}

        {/* Expand Button */}
        {onExpand && (
          <Tooltip content={t('TOOLTIPS.EXPAND')}>
            <Button
              isIconOnly
              size="sm"
              variant="ghost"
              onPress={onExpand}
              aria-label={t('ACCESSIBILITY.EXPAND_WIDGET')}
              className="min-w-unit-7 h-7 w-7"
            >
              <Maximize2 className="w-4 h-4 text-text-secondary hover:text-text" />
            </Button>
          </Tooltip>
        )}

        {/* Remove Button */}
        {onRemove && (
          <Tooltip content={t('TOOLTIPS.REMOVE')}>
            <Button
              isIconOnly
              size="sm"
              variant="ghost"
              onPress={onRemove}
              aria-label={t('ACCESSIBILITY.REMOVE_WIDGET')}
              className="min-w-unit-7 h-7 w-7 hover:bg-danger/10"
            >
              <X className="w-4 h-4 text-text-secondary hover:text-danger" />
            </Button>
          </Tooltip>
        )}
      </div>
    </div>
  );
}
