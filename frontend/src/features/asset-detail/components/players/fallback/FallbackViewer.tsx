/**
 * FallbackViewer Component
 *
 * Fallback viewer for unsupported file types.
 * Displays file info and prominent download button.
 *
 * @requirements 3.10
 */

import { clsx } from 'clsx';
import { FileQuestion, Download, ExternalLink, Info } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useInPlayerDownload } from '../../../hooks/useInPlayerDownload';
import { formatFileSize } from '../../../utils/metadata-formatters';
import { getAssetTypeDisplayName } from '../../../utils/player-registry';
import type { PlayerProps } from '../../../types/player.types';

/**
 * Validates that a URL is safe to use (not a javascript: or data: URL that could enable XSS)
 */
function isValidUrl(url: string): boolean {
  if (!url) return false;
  try {
    const parsed = new URL(url, window.location.origin);
    // Only allow http, https, and blob protocols
    return ['http:', 'https:', 'blob:'].includes(parsed.protocol);
  } catch {
    return false;
  }
}

export default function FallbackViewer({ asset, className }: PlayerProps) {
  const { t } = useI18n(['assets', 'common']);

  // The same download the header offers: what the player is on, presigned with the
  // asset's own filename.
  const { downloadInPlayer, canDownload, isStarting } = useInPlayerDownload(asset.assetId);

  const handleOpenInNewTab = () => {
    if (asset.url && isValidUrl(asset.url)) {
      window.open(asset.url, '_blank', 'noopener,noreferrer');
    }
  };

  return (
    <div
      className={clsx(
        'flex flex-col items-center justify-center h-full p-8',
        'rounded-b-xl',
        'bg-gradient-to-br from-surface to-background',
        className
      )}
    >
      {/* Icon */}
      <div
        className={clsx(
          'w-24 h-24 rounded-2xl flex items-center justify-center mb-6',
          'bg-[var(--surface-bg)]'
        )}
      >
        <FileQuestion className="w-12 h-12 text-text-secondary" />
      </div>

      {/* File info */}
      <h2 className="text-xl font-semibold text-text mb-2 text-center">{asset.name}</h2>

      <div className="flex items-center gap-4 mb-6">
        <span
          className={clsx('px-3 py-1 rounded-full text-sm', 'bg-overlay-light text-text-secondary')}
        >
          {getAssetTypeDisplayName(asset.type)}
        </span>
        <span className="text-sm text-text-secondary">{formatFileSize(asset.size)}</span>
        <span className="text-sm text-text-secondary">{asset.mimeType}</span>
      </div>

      {/* Info message */}
      <div
        className={clsx(
          'flex items-start gap-3 max-w-md p-4 rounded-lg mb-8',
          'bg-primary/10 border border-primary/20'
        )}
      >
        <Info className="w-5 h-5 text-primary flex-shrink-0 mt-0.5" />
        <p className="text-sm text-text-secondary">{t('PLAYER.PREVIEW_NOT_AVAILABLE')}</p>
      </div>

      {/* Actions */}
      <div className="flex items-center gap-4">
        <button
          type="button"
          onClick={downloadInPlayer}
          disabled={!canDownload || asset.permissions?.canDownload === false || isStarting}
          title={canDownload ? undefined : t('DOWNLOADS.NO_PERMISSION')}
          className={clsx(
            'flex items-center gap-2 px-6 py-3 rounded-lg',
            'bg-primary hover:bg-primary/80 text-text-on-primary',
            'transition-colors duration-150',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
            'disabled:opacity-50 disabled:cursor-not-allowed'
          )}
        >
          <Download className="w-5 h-5" />
          {t('PLAYER.DOWNLOAD_FILE')}
        </button>

        <button
          type="button"
          onClick={handleOpenInNewTab}
          className={clsx(
            'flex items-center gap-2 px-6 py-3 rounded-lg',
            'bg-overlay-light hover:bg-overlay-light text-text',
            'transition-colors duration-150',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
          )}
        >
          <ExternalLink className="w-5 h-5" />
          {t('PLAYER.OPEN_NEW_TAB')}
        </button>
      </div>

      {/* File details */}
      <div className={clsx('mt-8 p-4 rounded-lg w-full max-w-md', 'bg-[var(--surface-bg)]')}>
        <h3 className="text-sm font-medium text-text-secondary mb-3">{t('PLAYER.FILE_DETAILS')}</h3>
        <dl className="space-y-2 text-sm">
          <div className="flex justify-between">
            <dt className="text-text-secondary">{t('FIELD.NAME')}</dt>
            <dd className="text-text truncate max-w-[200px]">{asset.name}</dd>
          </div>
          <div className="flex justify-between">
            <dt className="text-text-secondary">{t('FIELD.TYPE')}</dt>
            <dd className="text-text">{asset.mimeType}</dd>
          </div>
          <div className="flex justify-between">
            <dt className="text-text-secondary">{t('FIELD.SIZE')}</dt>
            <dd className="text-text">{formatFileSize(asset.size)}</dd>
          </div>
          <div className="flex justify-between">
            <dt className="text-text-secondary">{t('FIELD.STATUS')}</dt>
            <dd className="text-text capitalize">{asset.status}</dd>
          </div>
        </dl>
      </div>
    </div>
  );
}
