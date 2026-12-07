/**
 * StandaloneVideoEditorPage: a blank video editor reached from the main
 * sidebar (editors/admins), independent of any asset-detail page.
 *
 * Differences from the asset-detail editor (VideoEditorPage):
 * - Starts blank — no asset is loaded; the timeline has one empty video track.
 * - No asset-detail side panels (object/metadata) — the editing surface spans
 *   the full content width.
 * - Videos are added by dragging them from the asset bin onto the timeline.
 *
 * Presentation-only: everything lives in memory, no backend writes are made,
 * and leaving the page discards the session (engines disposed by the runtime
 * hook's effect cleanup).
 */

import { clsx } from 'clsx';
import { Loader2, Scissors } from 'lucide-react';
import { useI18n } from '@/i18n';
import { EditorRuntimeProvider, useBlankEditorRuntime } from '../hooks/EditorRuntimeContext';
import { EditorStage } from './EditorStage';

export function StandaloneVideoEditorPage() {
  const { t } = useI18n(['assets']);
  const runtime = useBlankEditorRuntime();

  const header = (
    <header
      className={clsx(
        'flex h-14 items-center gap-3 px-4',
        'rounded-xl',
        'bg-[var(--surface-bg)] surface-backdrop surface-noise',
        'border border-[var(--surface-border)]'
      )}
      role="banner"
      data-onboarding="editor-header"
    >
      <span className="flex items-center gap-2 text-sm font-medium text-text">
        <Scissors className="h-4 w-4 text-primary" />
        {t('EDITOR.TITLE')}
      </span>
      <span className="rounded-full bg-primary/10 px-2 py-0.5 text-xs text-primary">
        {t('EDITOR.STANDALONE_BADGE')}
      </span>
      <span className="ml-auto hidden truncate text-xs text-text-secondary sm:inline">
        {t('EDITOR.STANDALONE_SUBTITLE')}
      </span>
    </header>
  );

  return (
    // Same fixed height math as the asset detail page: viewport height minus
    // topbar (80px) and page padding (32px). Nothing overflows the page.
    <div className="flex h-[calc(100vh-5rem-2rem)] flex-col gap-2 overflow-hidden">
      {header}
      <div className="min-h-0 flex-1">
        {runtime ? (
          <EditorRuntimeProvider runtime={runtime}>
            <EditorStage />
          </EditorRuntimeProvider>
        ) : (
          <div className="flex h-full flex-col items-center justify-center gap-3 p-8">
            <Loader2 className="h-10 w-10 animate-spin text-text-secondary" />
            <p className="text-sm text-text-secondary">{t('EDITOR.PREPARING')}</p>
          </div>
        )}
      </div>
    </div>
  );
}
