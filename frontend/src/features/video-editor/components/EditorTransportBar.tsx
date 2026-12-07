/**
 * EditorTransportBar: play/pause, go to start/end, shuttle rate (preview
 * only), split-at-playhead, delete selection, undo/redo. Talks to the preview
 * controller and dispatches semantic commands — never touches a video element.
 */

import { clsx } from 'clsx';
import { Pause, Play, Redo2, Scissors, SkipBack, SkipForward, Trash2, Undo2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { getActiveVideoClipAt } from '../lib';
import { useEditorRuntime, useEditorState, usePreviewState } from '../hooks/EditorRuntimeContext';
import { formatTimecode } from './format';

const buttonClass = clsx(
  'flex items-center gap-1.5 rounded-lg p-2 text-sm',
  'transition-colors duration-150',
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
  'text-text-secondary hover:text-text hover:bg-surface',
  'disabled:opacity-40 disabled:pointer-events-none'
);

const RATES = [0.5, 1, 1.5, 2];

export function EditorTransportBar() {
  const runtime = useEditorRuntime();
  const { doc, playheadMs, selection } = useEditorState();
  const preview = usePreviewState();
  const { t } = useI18n(['assets']);

  const playing = preview.status === 'playing';
  const clipAtPlayhead = getActiveVideoClipAt(doc, playheadMs);
  const hasSelection = selection.some((id) => doc.clips[id]);

  const splitAtPlayhead = () => {
    if (clipAtPlayhead)
      runtime.store.dispatch({ type: 'split-clip', clipId: clipAtPlayhead.id, atMs: playheadMs });
  };

  const deleteSelection = () => {
    for (const id of selection) {
      if (doc.clips[id]) runtime.store.dispatch({ type: 'delete-clip', clipId: id, ripple: false });
    }
    runtime.store.dispatch({ type: 'set-selection', ids: [] });
  };

  return (
    <div
      className={clsx(
        'flex flex-shrink-0 items-center gap-1 rounded-xl px-2 py-1',
        'bg-surface border border-border'
      )}
      data-onboarding="editor-transport"
    >
      <button
        type="button"
        className={buttonClass}
        onClick={() => runtime.seek(0)}
        aria-label={t('EDITOR.GO_TO_START')}
        title={t('EDITOR.GO_TO_START')}
      >
        <SkipBack className="h-4 w-4" />
      </button>
      <button
        type="button"
        className={buttonClass}
        onClick={() => (playing ? runtime.preview.pause() : void runtime.preview.play())}
        aria-label={playing ? t('EDITOR.PAUSE') : t('EDITOR.PLAY')}
        title={playing ? t('EDITOR.PAUSE') : t('EDITOR.PLAY')}
      >
        {playing ? <Pause className="h-4 w-4" /> : <Play className="h-4 w-4" />}
      </button>
      <button
        type="button"
        className={buttonClass}
        onClick={() => runtime.seek(doc.durationMs)}
        aria-label={t('EDITOR.GO_TO_END')}
        title={t('EDITOR.GO_TO_END')}
      >
        <SkipForward className="h-4 w-4" />
      </button>

      <span className="min-w-[70px] px-1 text-sm text-text tabular-nums">
        {formatTimecode(playheadMs)}
      </span>

      <select
        aria-label={t('EDITOR.PLAYBACK_RATE')}
        value={preview.playbackRate}
        onChange={(e) => runtime.preview.setPlaybackRate(Number(e.target.value))}
        className={clsx(
          'rounded-lg border border-border bg-surface px-1.5 py-1 text-xs text-text-secondary',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
        )}
      >
        {RATES.map((r) => (
          <option key={r} value={r}>
            {t('EDITOR.RATE_VALUE', { rate: r })}
          </option>
        ))}
      </select>

      <div className="mx-1 h-5 w-px bg-border" />

      <button
        type="button"
        className={buttonClass}
        onClick={splitAtPlayhead}
        disabled={!clipAtPlayhead}
        aria-label={t('EDITOR.SPLIT')}
        title={t('EDITOR.SPLIT')}
      >
        <Scissors className="h-4 w-4" />
      </button>
      <button
        type="button"
        className={buttonClass}
        onClick={deleteSelection}
        disabled={!hasSelection}
        aria-label={t('EDITOR.DELETE_CLIP')}
        title={t('EDITOR.DELETE_CLIP')}
      >
        <Trash2 className="h-4 w-4" />
      </button>

      <div className="flex-1" />

      <span className="hidden text-xs text-text-secondary md:inline">{t('EDITOR.KEY_HINTS')}</span>

      <button
        type="button"
        className={buttonClass}
        onClick={() => runtime.store.undo()}
        disabled={!runtime.store.canUndo()}
        aria-label={t('EDITOR.UNDO')}
        title={t('EDITOR.UNDO')}
      >
        <Undo2 className="h-4 w-4" />
      </button>
      <button
        type="button"
        className={buttonClass}
        onClick={() => runtime.store.redo()}
        disabled={!runtime.store.canRedo()}
        aria-label={t('EDITOR.REDO')}
        title={t('EDITOR.REDO')}
      >
        <Redo2 className="h-4 w-4" />
      </button>
    </div>
  );
}
