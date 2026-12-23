/**
 * One run's result: the rendered prompt as readable text, the answer (text,
 * JSON, segments, or a media player for a generation), tokens with the cache split,
 * cost and duration — with the IR one toggle away.
 */

import { useI18n } from '@/i18n';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import type { IrPart, PlaygroundRun } from '../../types';

export interface ResultPaneProps {
  run: PlaygroundRun;
  showIr: boolean;
  onSave?: () => void;
  saving?: boolean;
}

function partText(part: IrPart): string {
  if (part.type === 'text') return part.text ?? '';
  if (part.library) return `[${part.type} ${part.name ?? ''} ← ${part.library.kind} library]`;
  return `[${part.type} ${part.name ?? ''}${part.purpose ? ` (${part.purpose})` : ''}]`;
}

export function ResultPane({ run, showIr, onSave, saving }: ResultPaneProps) {
  const { t } = useI18n(['prompts']);
  const rendered =
    run.compiled?.ir.messages
      .map((m) => `${m.role}: ${m.parts.map(partText).join(' ')}`)
      .join('\n\n') ?? '';
  const output = (run.result?.output ?? run.result) as Record<string, unknown> | undefined;
  const messages = output?.messages as { role: string; content: string }[] | undefined;
  const object = output?.object;
  const segments = output?.segments as Record<string, unknown>[] | undefined;
  const media = (run.result?.mediaOutputs ?? output?.mediaOutputs) as
    { url?: string; contentType?: string; kind?: string }[] | undefined;
  const usage = run.usage ?? (run.result?.usage as Record<string, number> | undefined);

  return (
    <div
      className="flex flex-col gap-3 rounded-lg border border-border bg-surface p-3"
      data-testid={`playground-result-${run.status}`}
    >
      <div className="flex items-center justify-between text-sm">
        <span className="font-medium text-text">{run.model.label}</span>
        <span className="text-text-secondary">{t(`RUN_STATUS.${run.status.toUpperCase()}`)}</span>
      </div>

      <details open={showIr}>
        <summary className="cursor-pointer text-sm text-text-secondary">
          {showIr ? t('PLAYGROUND.IR') : t('PLAYGROUND.RENDERED_PROMPT')}
        </summary>
        <pre className="mt-1 max-h-60 overflow-auto whitespace-pre-wrap rounded bg-surface-elevated-bg p-2 font-mono text-xs text-text">
          {showIr ? JSON.stringify(run.compiled?.ir ?? {}, null, 2) : rendered}
        </pre>
        {run.compiled && (
          <p className="mt-1 text-xs text-text-secondary">
            {t('PLAYGROUND.ESTIMATED_TOKENS', { count: run.compiled.estimatedTokens })}
          </p>
        )}
      </details>

      {(run.status === 'running' || run.status === 'queued') && (
        <div className="flex items-center gap-2 text-sm text-text-secondary">
          <Spinner size="sm" />
          {run.status === 'queued'
            ? t('PLAYGROUND.QUEUED', { jobId: run.jobId ?? '' })
            : t('PLAYGROUND.RUNNING')}
        </div>
      )}
      {run.status === 'failed' && (
        <p className="text-sm text-status-error-text">{run.error ?? t('PLAYGROUND.FAILED')}</p>
      )}

      {run.status === 'succeeded' && (
        <div className="flex flex-col gap-2">
          {media?.map((m, i) => (
            <div key={i}>
              {m.contentType?.startsWith('image/') || m.kind === 'image' ? (
                <img
                  src={m.url}
                  alt={t('PLAYGROUND.GENERATED_IMAGE')}
                  className="max-h-80 rounded"
                />
              ) : m.contentType?.startsWith('video/') || m.kind === 'video' ? (
                <video src={m.url} controls className="max-h-80 rounded" />
              ) : m.contentType?.startsWith('audio/') || m.kind === 'audio' ? (
                <audio src={m.url} controls />
              ) : (
                <a href={m.url} className="text-primary underline" target="_blank" rel="noreferrer">
                  {m.url}
                </a>
              )}
            </div>
          ))}
          {segments && segments.length > 0 && (
            <pre className="max-h-80 overflow-auto rounded bg-surface-elevated-bg p-2 font-mono text-xs text-text">
              {JSON.stringify(segments, null, 2)}
            </pre>
          )}
          {object !== undefined && object !== null && (
            <pre className="max-h-80 overflow-auto rounded bg-surface-elevated-bg p-2 font-mono text-xs text-text">
              {JSON.stringify(object, null, 2)}
            </pre>
          )}
          {messages?.map((m, i) => (
            <p key={i} className="whitespace-pre-wrap text-sm text-text">
              {m.content}
            </p>
          ))}
          {onSave && (
            <Button
              size="sm"
              variant="secondary"
              onPress={onSave}
              isDisabled={saving}
              data-testid="playground-save"
            >
              {t('PLAYGROUND.SAVE_AS_ASSET')}
            </Button>
          )}
        </div>
      )}

      {(usage || run.cost || run.latencyMs) && (
        <p className="text-xs text-text-secondary" data-testid="playground-usage">
          {usage?.inputTokens != null &&
            t('PLAYGROUND.TOKENS', { input: usage.inputTokens, output: usage.outputTokens ?? 0 })}
          {usage?.cacheReadTokens != null &&
            ` · ${t('PLAYGROUND.CACHE_TOKENS', { read: usage.cacheReadTokens, write: usage.cacheWriteTokens ?? 0 })}`}
          {run.cost?.totalCost != null && ` · $${run.cost.totalCost.toFixed(4)}`}
          {run.latencyMs != null && ` · ${(run.latencyMs / 1000).toFixed(1)}s`}
        </p>
      )}
    </div>
  );
}
