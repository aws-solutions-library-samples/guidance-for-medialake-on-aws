/**
 * EditorViewport: mounts the preview engine's media element. Transport state
 * comes from the preview controller, never from a video element directly.
 */

import { useEffect, useRef } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { useEditorRuntime, useEditorState, usePreviewState } from '../hooks/EditorRuntimeContext';
import { formatTimecode } from './format';

export function EditorViewport() {
  const runtime = useEditorRuntime();
  const { doc, playheadMs } = useEditorState();
  const preview = usePreviewState();
  const hostRef = useRef<HTMLDivElement>(null);
  const { t } = useI18n(['assets']);

  useEffect(() => {
    // The runtime owns the controller lifecycle; the viewport only attaches
    // the host element. Re-attaching (e.g. StrictMode re-mount) is safe: the
    // controller disposes any previous engine on load.
    if (hostRef.current) runtime.attachPreview(hostRef.current);
  }, [runtime]);

  const busy = preview.status === 'loading' || preview.status === 'seeking';
  const max = Math.max(doc.durationMs, 1);

  return (
    <div
      className={clsx(
        'flex h-full min-h-0 flex-col overflow-hidden',
        'rounded-xl bg-surface border border-border'
      )}
      data-onboarding="editor-viewport"
    >
      <div className="relative flex-1 min-h-0 bg-black">
        <div ref={hostRef} className="absolute inset-0" />
        {busy && (
          <span className="absolute top-2 left-2 rounded bg-surface px-2 py-0.5 text-xs text-text-secondary">
            {t('EDITOR.LOADING')}
          </span>
        )}
        {preview.status === 'error' && (
          <span className="absolute top-2 left-2 rounded bg-status-error-bg px-2 py-0.5 text-xs text-status-error-text">
            {t('EDITOR.PREVIEW_ERROR')}
          </span>
        )}
        {preview.strategy === 'direct-clip' && preview.status !== 'error' && (
          <span
            className="absolute top-2 right-2 rounded bg-surface px-2 py-0.5 text-xs text-text-secondary"
            title={t('EDITOR.DIRECT_PREVIEW_HINT')}
          >
            {t('EDITOR.DIRECT_PREVIEW')}
          </span>
        )}
      </div>
      <input
        type="range"
        aria-label={t('EDITOR.SEEK')}
        min={0}
        max={max}
        step={10}
        value={Math.min(playheadMs, max)}
        onChange={(e) => runtime.seek(Number(e.target.value))}
        className="m-0 w-full accent-primary"
      />
      <div className="flex justify-between px-3 py-1 text-xs text-text-secondary tabular-nums">
        <span>{formatTimecode(playheadMs)}</span>
        <span>{formatTimecode(doc.durationMs)}</span>
      </div>
    </div>
  );
}
