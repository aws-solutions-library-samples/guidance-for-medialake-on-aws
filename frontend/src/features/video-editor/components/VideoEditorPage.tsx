/**
 * VideoEditorPage: the MediaLake shell around the headless editor.
 *
 * Layout: the page's existing left and right sidebars stay visible
 * and unchanged; the central column stacks player → transport → timeline with
 * fixed page height, so nothing — including the timeline — requires scrolling.
 *
 * Presentation-only: the timeline lives in memory, no backend writes are made,
 * and leaving the page discards the session (engines disposed by the runtime
 * hook's effect cleanup).
 */

import { clsx } from 'clsx';
import { AlertCircle, ArrowLeft, Loader2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { AssetDetailLayout, RightMetadataPanel, useAsset } from '@/features/asset-detail';
import { LeftObjectPanel } from '@/features/asset-detail/components/panels/LeftObjectPanel';
import { EditorRuntimeProvider, useMediaLakeEditorRuntime } from '../hooks/EditorRuntimeContext';
import { EditorStage } from './EditorStage';

export interface VideoEditorPageProps {
  /** Asset ID from route params. */
  assetId: string;
  /** Navigate back to the asset detail view. */
  onBack: () => void;
}

function CenteredNotice({ icon, message }: { icon: React.ReactNode; message: string }) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-3 p-8">
      {icon}
      <p className="max-w-md text-center text-sm text-text-secondary">{message}</p>
    </div>
  );
}

export function VideoEditorPage({ assetId, onBack }: VideoEditorPageProps) {
  const { t } = useI18n(['assets', 'common']);
  const { data: asset, isLoading } = useAsset(assetId);
  const runtime = useMediaLakeEditorRuntime(asset);

  const header = (
    <header
      className={clsx(
        'flex h-14 items-center gap-3 px-4',
        'rounded-xl',
        'bg-[var(--surface-bg)] surface-backdrop surface-noise',
        'border border-[var(--surface-border)]'
      )}
      role="banner"
    >
      <button
        type="button"
        onClick={onBack}
        className={clsx(
          'flex items-center gap-2 rounded-lg px-3 py-1.5 text-sm',
          'transition-colors duration-150',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
          'text-text-secondary hover:bg-surface hover:text-text'
        )}
        aria-label={t('EDITOR.BACK')}
        title={t('EDITOR.BACK')}
      >
        <ArrowLeft className="h-4 w-4" />
        <span className="hidden sm:inline">{t('EDITOR.BACK')}</span>
      </button>
      <span className="truncate text-sm font-medium text-text">{asset?.name ?? ''}</span>
      <span className="rounded-full bg-primary/10 px-2 py-0.5 text-xs text-primary">
        {t('EDITOR.TITLE')}
      </span>
    </header>
  );

  let centerContent: React.ReactNode;
  if (isLoading) {
    centerContent = (
      <CenteredNotice
        icon={<Loader2 className="h-10 w-10 animate-spin text-text-secondary" />}
        message={t('EDITOR.LOADING')}
      />
    );
  } else if (!asset || asset.type !== 'video') {
    centerContent = (
      <CenteredNotice
        icon={<AlertCircle className="h-10 w-10 text-status-error-text" />}
        message={t('EDITOR.VIDEO_ONLY')}
      />
    );
  } else if (!runtime) {
    centerContent = (
      <CenteredNotice
        icon={<Loader2 className="h-10 w-10 animate-spin text-text-secondary" />}
        message={t('EDITOR.PREPARING')}
      />
    );
  } else {
    centerContent = (
      <EditorRuntimeProvider runtime={runtime}>
        <EditorStage />
      </EditorRuntimeProvider>
    );
  }

  return (
    // Same fixed height math as the asset detail page: viewport height minus
    // topbar (80px) and page padding (32px). Nothing overflows the page.
    <div className="h-[calc(100vh-5rem-2rem)] overflow-hidden">
      <AssetDetailLayout
        header={header}
        leftPanel={asset ? <LeftObjectPanel asset={asset} /> : undefined}
        centerContent={centerContent}
        rightPanel={
          asset ? (
            <RightMetadataPanel asset={asset} onSeek={(seconds) => runtime?.seek(seconds * 1000)} />
          ) : undefined
        }
      />
    </div>
  );
}
