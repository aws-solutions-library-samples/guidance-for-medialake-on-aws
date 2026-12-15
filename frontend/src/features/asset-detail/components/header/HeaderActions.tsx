/**
 * HeaderActions Component
 *
 * Header action buttons: Share, Download, and More menu.
 *
 * @requirements 2.9
 */

import { useState, useRef, useEffect } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import {
  Share2,
  Download,
  MoreHorizontal,
  Trash2,
  FolderInput,
  Copy,
  ExternalLink,
  ImageIcon,
  Scissors,
  Crop,
  GitMerge,
  Wand2,
} from 'lucide-react';
import type { AssetPermissions } from '../../types';
import { useAssetPermissions } from '@/authorization';
import { useInPlayerDownload } from '../../hooks/useInPlayerDownload';

export interface HeaderActionsProps {
  /** Asset permissions */
  permissions: AssetPermissions;
  /** The asset the Download button downloads (what its player is showing). */
  assetId: string;
  /** The viewing URL, for "Open in new tab". */
  assetUrl: string;
  /** Share handler */
  onShare?: () => void;
  /** Download handler */
  onDownload?: () => void;
  /**
   * Open the video editor (video assets only — the caller decides). When
   * absent the Edit button is not rendered.
   */
  onOpenEditor?: () => void;
  /** Toggle Reframe mode (video assets only). */
  onToggleReframe?: () => void;
  /** Whether Reframe mode is open, for the pressed state. */
  reframeOpen?: boolean;
  /** Delete handler */
  onDelete?: () => void;
  /** Move handler */
  onMove?: () => void;
  /** Duplicate handler */
  onDuplicate?: () => void;
  /** Thumbnail art-direction handler (image assets only). */
  onSetThumbnail?: () => void;
  /**
   * Merge this asset into another as its next version. Shown
   * only with edit AND delete: the merge deletes this asset.
   */
  onLinkAsVersion?: () => void;
  /**
   * Upscale this asset with a self-hosted model (image and video assets only, the
   * caller decides). When absent the menu item is not rendered.
   */
  onUpscale?: () => void;
  /** Compact mode (icons only) */
  compact?: boolean;
  /** Optional className */
  className?: string;
}

/**
 * HeaderActions component
 */
export function HeaderActions({
  permissions,
  assetId,
  assetUrl,
  onShare,
  onDownload,
  onOpenEditor,
  onToggleReframe,
  reframeOpen = false,
  onDelete,
  onMove,
  onDuplicate,
  onSetThumbnail,
  onLinkAsVersion,
  onUpscale,
  compact = false,
  className,
}: HeaderActionsProps) {
  const [isMenuOpen, setIsMenuOpen] = useState(false);
  const [copySuccess, setCopySuccess] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const { t } = useI18n(['assets', 'common']);

  // CASL-based permission checks (type-level)
  const {
    canShare: caslCanShare,
    canDownload: caslCanDownload,
    canUpdate: caslCanEdit,
    canDelete: caslCanDelete,
  } = useAssetPermissions();

  // Combine API-provided permissions with CASL checks — both must agree
  const effectivePermissions = {
    canShare: permissions.canShare && caslCanShare,
    canDownload: permissions.canDownload && caslCanDownload,
    canEdit: permissions.canEdit && caslCanEdit,
    canDelete: permissions.canDelete && caslCanDelete,
  };

  // Close menu on click outside
  useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        setIsMenuOpen(false);
      }
    }

    if (isMenuOpen) {
      document.addEventListener('mousedown', handleClickOutside);
      return () => document.removeEventListener('mousedown', handleClickOutside);
    }
  }, [isMenuOpen]);

  // Close menu on Escape
  useEffect(() => {
    function handleEscape(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        setIsMenuOpen(false);
      }
    }

    if (isMenuOpen) {
      document.addEventListener('keydown', handleEscape);
      return () => document.removeEventListener('keydown', handleEscape);
    }
  }, [isMenuOpen]);

  const handleCopyLink = async () => {
    try {
      await navigator.clipboard.writeText(window.location.href);
      setCopySuccess(true);
      setTimeout(() => setCopySuccess(false), 2000);
    } catch {
      logger.error('[HeaderActions] Failed to copy link');
    }
  };

  // Downloads what the player is showing, through POST /downloads: a presigned URL
  // with the right filename, never the CloudFront proxy URL (which a cross-origin
  // `<a download>` would open inline instead of saving).
  const { downloadInPlayer, isStarting } = useInPlayerDownload(assetId);
  const handleDownload = () => {
    if (!effectivePermissions.canDownload) return;
    if (onDownload) onDownload();
    else downloadInPlayer();
  };

  const buttonClass = clsx(
    'flex items-center gap-2 px-3 py-1.5 rounded-lg text-sm',
    'transition-colors duration-150',
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
    'text-text-secondary hover:text-text hover:bg-surface'
  );

  const iconOnlyClass = clsx(
    'p-2 rounded-lg',
    'transition-colors duration-150',
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
    'text-text-secondary hover:text-text hover:bg-surface'
  );

  return (
    <div className={clsx('flex items-center gap-1', className)}>
      {/* Share button */}
      {effectivePermissions.canShare && (
        <button
          type="button"
          onClick={onShare}
          className={compact ? iconOnlyClass : buttonClass}
          aria-label={t('ACTIONS.SHARE')}
          title={t('ACTIONS.SHARE')}
        >
          <Share2 className="w-4 h-4" />
          {!compact && <span>{t('ACTIONS.SHARE')}</span>}
        </button>
      )}

      {/* Download button — greyed out, not hidden, without assets:download */}
      <button
        type="button"
        onClick={handleDownload}
        disabled={!effectivePermissions.canDownload || isStarting}
        className={clsx(
          compact ? iconOnlyClass : buttonClass,
          'disabled:opacity-50 disabled:cursor-not-allowed'
        )}
        aria-label={t('ACTIONS.DOWNLOAD')}
        title={
          effectivePermissions.canDownload ? t('ACTIONS.DOWNLOAD') : t('DOWNLOADS.NO_PERMISSION')
        }
        data-testid="asset-header-download"
      >
        <Download className="w-4 h-4" />
        {!compact && <span>{t('ACTIONS.DOWNLOAD')}</span>}
      </button>

      {/* Edit in video editor (video assets only — presentation-only, no writes) */}
      {onOpenEditor && (
        <button
          type="button"
          onClick={onOpenEditor}
          className={compact ? iconOnlyClass : buttonClass}
          aria-label={t('EDITOR.OPEN')}
          title={t('EDITOR.OPEN')}
        >
          <Scissors className="w-4 h-4" />
          {!compact && <span>{t('EDITOR.OPEN')}</span>}
        </button>
      )}

      {/* Reframe mode: crop plans for social ratios (video assets only) */}
      {onToggleReframe && (
        <button
          type="button"
          onClick={onToggleReframe}
          className={compact ? iconOnlyClass : buttonClass}
          aria-label={t('REFRAME.OPEN')}
          aria-pressed={reframeOpen}
          title={t('REFRAME.OPEN')}
          data-testid="asset-header-reframe"
        >
          <Crop className="w-4 h-4" />
          {!compact && <span>{t('REFRAME.OPEN')}</span>}
        </button>
      )}

      {/* More menu */}
      <div ref={menuRef} className="relative">
        <button
          type="button"
          onClick={() => setIsMenuOpen(!isMenuOpen)}
          className={compact ? iconOnlyClass : buttonClass}
          aria-label={t('ACTIONS.MORE')}
          aria-expanded={isMenuOpen}
          aria-haspopup="menu"
          title={t('ACTIONS.MORE')}
        >
          <MoreHorizontal className="w-4 h-4" />
        </button>

        {/* Dropdown menu */}
        {isMenuOpen && (
          <div
            className={clsx(
              'absolute right-0 top-full mt-1 z-50',
              'min-w-[180px] py-1 rounded-lg shadow-lg',
              'bg-surface border border-border'
            )}
            role="menu"
          >
            {/* Copy link */}
            <button
              type="button"
              onClick={handleCopyLink}
              className="w-full flex items-center gap-3 px-4 py-2 text-sm text-text hover:bg-surface/80"
              role="menuitem"
            >
              <Copy className="w-4 h-4" />
              {copySuccess ? t('STATUS.SUCCESS') : t('ACTIONS.COPY_LINK')}
            </button>

            {/* Open in new tab */}
            <a
              href={assetUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="w-full flex items-center gap-3 px-4 py-2 text-sm text-text hover:bg-surface/80"
              role="menuitem"
            >
              <ExternalLink className="w-4 h-4" />
              {t('ACTIONS.OPEN_IN_NEW_TAB')}
            </a>

            {/* Divider */}
            {(effectivePermissions.canEdit || effectivePermissions.canDelete) && (
              <div className="my-1 border-t border-border" />
            )}

            {/* Edit thumbnail (image assets, assets:edit) */}
            {effectivePermissions.canEdit && onSetThumbnail && (
              <button
                type="button"
                onClick={() => {
                  setIsMenuOpen(false);
                  onSetThumbnail();
                }}
                className="w-full flex items-center gap-3 px-4 py-2 text-sm text-text hover:bg-surface/80"
                role="menuitem"
              >
                <ImageIcon className="w-4 h-4" />
                {t('THUMBNAIL_CROP.TITLE')}
              </button>
            )}

            {/* Move */}
            {effectivePermissions.canEdit && (
              <button
                type="button"
                onClick={() => {
                  setIsMenuOpen(false);
                  onMove?.();
                }}
                className="w-full flex items-center gap-3 px-4 py-2 text-sm text-text hover:bg-surface/80"
                role="menuitem"
              >
                <FolderInput className="w-4 h-4" />
                {t('ACTIONS.MOVE')}
              </button>
            )}

            {/* Duplicate */}
            {effectivePermissions.canEdit && (
              <button
                type="button"
                onClick={() => {
                  setIsMenuOpen(false);
                  onDuplicate?.();
                }}
                className="w-full flex items-center gap-3 px-4 py-2 text-sm text-text hover:bg-surface/80"
                role="menuitem"
              >
                <Copy className="w-4 h-4" />
                {t('ACTIONS.DUPLICATE')}
              </button>
            )}

            {/* Upscale (image and video assets): output is a new job, saved as a new asset.
                Gated on the role check alone: the asset payload's own `permissions` is the
                always-false DEFAULT_PERMISSIONS (transformAsset), which hid this item from
                every user on dev17. */}
            {caslCanEdit && onUpscale && (
              <button
                type="button"
                onClick={() => {
                  setIsMenuOpen(false);
                  onUpscale();
                }}
                className="w-full flex items-center gap-3 px-4 py-2 text-sm text-text hover:bg-surface/80"
                role="menuitem"
                data-testid="menu-upscale"
              >
                <Wand2 className="w-4 h-4" />
                {t('UPSCALE.MENU')}
              </button>
            )}

            {/* Link as a new version of another asset (merges, so needs delete too) */}
            {effectivePermissions.canEdit && effectivePermissions.canDelete && onLinkAsVersion && (
              <button
                type="button"
                onClick={() => {
                  setIsMenuOpen(false);
                  onLinkAsVersion();
                }}
                className="w-full flex items-center gap-3 px-4 py-2 text-sm text-text hover:bg-surface/80"
                role="menuitem"
                data-testid="menu-link-as-version"
              >
                <GitMerge className="w-4 h-4" />
                {t('LINK_AS_VERSION.MENU')}
              </button>
            )}

            {/* Delete */}
            {effectivePermissions.canDelete && (
              <>
                <div className="my-1 border-t border-border" />
                <button
                  type="button"
                  onClick={() => {
                    setIsMenuOpen(false);
                    onDelete?.();
                  }}
                  className="w-full flex items-center gap-3 px-4 py-2 text-sm text-status-error-text hover:bg-status-error-bg"
                  role="menuitem"
                >
                  <Trash2 className="w-4 h-4" />
                  {t('ACTIONS.DELETE')}
                </button>
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
