/**
 * HistoryDropdown Component
 *
 * Dropdown showing recently viewed assets with thumbnails and relative time.
 * Refactored to use ControlDropdown base component for consistent behavior.
 *
 * @requirements 2.4, 2.5
 */

import { useMemo } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { History, FileVideo, FileAudio, FileImage, File } from 'lucide-react';
import { ControlDropdown, type DropdownItem } from '@/shared/components/ui/ControlDropdown';
import type { ViewHistoryItem, AssetType } from '../../types';

export interface HistoryDropdownProps {
  /** View history items */
  history: ViewHistoryItem[];
  /** Current asset ID to exclude from list */
  currentAssetId?: string;
  /** Navigate to asset handler */
  onNavigate: (assetId: string) => void;
  /** Optional className */
  className?: string;
}

/** Format relative time through i18n so the menu follows the active locale. */
function formatRelativeTime(
  timestamp: string,
  t: (key: string, vars?: Record<string, unknown>) => string
): string {
  const diff = Math.max(0, Date.now() - new Date(timestamp).getTime());
  const minutes = Math.floor(diff / 60_000);
  const hours = Math.floor(minutes / 60);
  const days = Math.floor(hours / 24);

  if (days > 0) return t('DETAIL.RECENT_TIME_DAYS', { count: days });
  if (hours > 0) return t('DETAIL.RECENT_TIME_HOURS', { count: hours });
  if (minutes > 0) return t('DETAIL.RECENT_TIME_MINUTES', { count: minutes });
  return t('DETAIL.RECENT_TIME_NOW');
}

/**
 * Get icon element for asset type
 */
function getAssetTypeIcon(type: AssetType) {
  const iconClass = 'w-4 h-4 text-text-secondary';
  switch (type) {
    case 'video':
      return <FileVideo className={iconClass} />;
    case 'audio':
      return <FileAudio className={iconClass} />;
    case 'image':
      return <FileImage className={iconClass} />;
    default:
      return <File className={iconClass} />;
  }
}

/**
 * HistoryDropdown component
 *
 * Uses ControlDropdown for consistent keyboard navigation, click-outside handling,
 * and accessibility features. Reduces duplicate code by ~100 lines.
 */
export function HistoryDropdown({
  history,
  currentAssetId,
  onNavigate,
  className,
}: HistoryDropdownProps) {
  const { t } = useI18n(['assets', 'common']);

  // Filter out current asset and convert to dropdown items
  const items: DropdownItem[] = useMemo(() => {
    const filteredHistory = history.filter((item) => item.assetId !== currentAssetId);

    return filteredHistory.map((item) => ({
      key: item.assetId,
      label: item.assetName,
      description: formatRelativeTime(item.viewedAt, t),
      icon: item.thumbnail ? (
        <img src={item.thumbnail} alt="" className="w-8 h-8 rounded object-cover" />
      ) : (
        <div className="w-8 h-8 rounded flex items-center justify-center bg-surface">
          {getAssetTypeIcon(item.assetType)}
        </div>
      ),
    }));
  }, [history, currentAssetId, t]);

  const handleSelect = (key: string) => {
    onNavigate(key);
  };

  // If no history items, render disabled state
  if (items.length === 0) {
    return (
      <div className={clsx('relative', className)}>
        <button
          type="button"
          disabled
          className={clsx(
            'flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm',
            'cursor-not-allowed opacity-50',
            'text-text-secondary'
          )}
          aria-label={t('DETAIL.HISTORY')}
          title={t('DETAIL.HISTORY')}
        >
          <History className="w-4 h-4" />
          <span className="hidden sm:inline">{t('DETAIL.HISTORY')}</span>
        </button>
      </div>
    );
  }

  return (
    <ControlDropdown
      icon={<History className="w-4 h-4" />}
      label={t('DETAIL.HISTORY')}
      items={items}
      onSelect={handleSelect}
      placement="bottom-start"
      className={className}
      aria-label={t('DETAIL.HISTORY')}
    />
  );
}
