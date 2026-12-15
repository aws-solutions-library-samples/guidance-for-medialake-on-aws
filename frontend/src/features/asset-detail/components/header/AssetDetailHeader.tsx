/**
 * AssetDetailHeader Component
 *
 * Main header composing Breadcrumb, HistoryDropdown, AssetNavigation, and HeaderActions.
 *
 * @requirements 2.1, 2.10, 16.7
 */

import { memo, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Loader2, AlertCircle } from 'lucide-react';
import { Breadcrumb } from './Breadcrumb';
import { HistoryDropdown } from './HistoryDropdown';
import { AssetNavigation } from './AssetNavigation';
import { HeaderActions } from './HeaderActions';
import { LiveAnalysisChip } from './LiveAnalysisChip';
import { BinToggleButton } from '@/features/asset-bin';
import type { Asset, NavigationContext, ViewHistoryItem } from '../../types';

export interface AssetDetailHeaderProps {
  /** Asset data */
  asset: Asset;
  /** Navigation context */
  navigationContext?: NavigationContext | null;
  /** View history */
  viewHistory: ViewHistoryItem[];
  /** Back button handler */
  onBack?: () => void;
  /** In-app navigation for breadcrumb links. */
  onBreadcrumbNavigate?: (href: string) => void;
  /** Navigate to previous asset */
  onPrevious?: () => void;
  /** Navigate to next asset */
  onNext?: () => void;
  /** Navigate to asset from history */
  onNavigateToAsset?: (assetId: string) => void;
  /** Share handler */
  onShare?: () => void;
  /** Delete handler */
  onDelete?: () => void;
  /** Move handler */
  onMove?: () => void;
  /** Duplicate handler */
  onDuplicate?: () => void;
  /** Thumbnail art-direction handler (image assets only). */
  onSetThumbnail?: () => void;
  /** Merge this asset into another as its next version. */
  onLinkAsVersion?: () => void;
  /** Upscale this asset (image and video assets only). */
  onUpscale?: () => void;
  /** Open the video editor (video assets only). */
  onOpenEditor?: () => void;
  /** Toggle Reframe mode (video assets only). */
  onToggleReframe?: () => void;
  reframeOpen?: boolean;
  /** Use compact mode (icon-only buttons) */
  compact?: boolean;
  /** Truncate breadcrumb */
  truncateBreadcrumb?: boolean;
  /**
   * Phone widths: the actions move to their own row under the breadcrumb. In one
   * row they overflowed the column, and focusing an action scrolled the whole
   * page grid sideways, hiding the player and the Reframe editor.
   */
  wrapActions?: boolean;
  /**
   * Layout-preset switcher, rendered in the actions row.
   *
   * Injected rather than built here so the header stays a presentational shell —
   * the switcher needs the store and the measured row width, neither of which the
   * header has any other reason to know about.
   */
  layoutSwitcher?: ReactNode;
  /** Optional className */
  className?: string;
}

/**
 * Status badge component
 */
function StatusBadge({ status, t }: { status: Asset['status']; t: (key: string) => string }) {
  if (status === 'active') return null;

  const statusConfig = {
    processing: {
      icon: Loader2,
      labelKey: 'ASSETS.STATUS.PROCESSING',
      className: 'text-primary bg-primary/10',
      animate: true,
    },
    error: {
      icon: AlertCircle,
      labelKey: 'ASSETS.STATUS.ERROR',
      className: 'text-status-error-text bg-status-error-bg',
      animate: false,
    },
    draft: {
      icon: null,
      labelKey: 'ASSETS.STATUS.DRAFT',
      className: 'text-text-secondary bg-surface',
      animate: false,
    },
  };

  const config = statusConfig[status as keyof typeof statusConfig];
  if (!config) return null;
  const Icon = config.icon;

  return (
    <span
      className={clsx(
        'inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium',
        config.className
      )}
    >
      {Icon && <Icon className={clsx('w-3 h-3', config.animate && 'animate-spin')} />}
      {t(config.labelKey)}
    </span>
  );
}

/**
 * AssetDetailHeader component
 */
export const AssetDetailHeader = memo(function AssetDetailHeader({
  asset,
  navigationContext,
  viewHistory,
  onBack,
  onBreadcrumbNavigate,
  onPrevious,
  onNext,
  onNavigateToAsset,
  onShare,
  onDelete,
  onMove,
  onDuplicate,
  onSetThumbnail,
  onLinkAsVersion,
  onUpscale,
  onOpenEditor,
  onToggleReframe,
  reframeOpen,
  compact = false,
  truncateBreadcrumb = false,
  wrapActions = false,
  layoutSwitcher,
  className,
}: AssetDetailHeaderProps) {
  const { t } = useI18n(['assets', 'common']);
  // Determine max breadcrumb length based on truncation setting
  const breadcrumbMaxLength = truncateBreadcrumb ? 20 : 40;

  return (
    <header
      className={clsx(
        'flex items-center justify-between px-4',
        wrapActions ? 'flex-wrap gap-x-2 gap-y-1 py-2' : 'gap-4 h-14',
        'rounded-xl',
        'bg-[var(--surface-bg)] surface-backdrop surface-noise',
        'border border-[var(--surface-border)]',
        className
      )}
      aria-label={t('DETAIL.HEADER_LABEL', { name: asset.name })}
    >
      {/* Left section: Breadcrumb and status */}
      {/* `@container`: the Live analysis chip shows its label only when this section has
        room for it beside the asset name. */}
      <div className="@container flex items-center gap-3 min-w-0 flex-1 overflow-hidden">
        <Breadcrumb
          context={navigationContext}
          assetName={asset.name}
          collectionName={asset.collectionName}
          onBack={onBack}
          onNavigate={onBreadcrumbNavigate}
          maxLength={breadcrumbMaxLength}
        />

        <StatusBadge status={asset.status} t={t} />

        {/* While an interview of a live hour is still being analysed (its lane row reads
          "In progress"); the player's liveness badge says whether the media itself is. */}
        <LiveAnalysisChip asset={asset} />

        {asset.version && (
          <span className="text-xs text-text-secondary hidden sm:inline">
            {t('DETAIL.VERSION_DISPLAY', { version: asset.version })}
          </span>
        )}
      </div>

      {/* Center section: History and Navigation */}
      {/*
        `flex-shrink-0`: these are real actions with real hit targets, so the
        breadcrumb is what yields when the row is tight. Letting this cluster
        shrink is how the asset name ended up drawn across the Download button.
      */}
      <div className="flex flex-shrink-0 items-center gap-2">
        <HistoryDropdown
          history={viewHistory}
          currentAssetId={asset.assetId}
          onNavigate={onNavigateToAsset || (() => {})}
        />

        <AssetNavigation
          context={navigationContext}
          onPrevious={onPrevious}
          onNext={onNext}
          showHints={!compact}
        />
      </div>

      {/* Right section: Actions */}
      {/*
        Wrapped so the action cluster cannot be squeezed — see the note above.

        Layout first in the run: it acts on the PAGE, while everything after it
        acts on the asset. Grouping by target keeps the row scannable.
      */}
      <div
        className={clsx('flex flex-shrink-0 items-center', wrapActions && 'w-full justify-end')}
        data-testid="asset-header-actions"
      >
        {layoutSwitcher}
        <BinToggleButton
          asset={{
            id: asset.assetId,
            name: asset.name,
            type: asset.type,
            thumbnail: asset.thumbnailUrl,
          }}
        />
        <HeaderActions
          permissions={
            asset.permissions ?? {
              canEdit: false,
              canDelete: false,
              canShare: false,
              canDownload: false,
              editableFields: [],
            }
          }
          assetId={asset.assetId}
          assetUrl={asset.url ?? ''}
          onShare={onShare}
          onDelete={onDelete}
          onMove={onMove}
          onDuplicate={onDuplicate}
          onSetThumbnail={onSetThumbnail}
          onLinkAsVersion={onLinkAsVersion}
          onUpscale={onUpscale}
          onOpenEditor={onOpenEditor}
          onToggleReframe={onToggleReframe}
          reframeOpen={reframeOpen}
          compact={compact}
        />
      </div>
    </header>
  );
});
