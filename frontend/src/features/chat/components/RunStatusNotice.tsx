/**
 * RunStatusNotice — the silence states and the run error notice.
 *
 * While a run streams, 15 s with no new content shows "Still working…", and
 * 60 s shows "This answer has stalled" with Stop, after which the message's
 * own Retry (the action bar) sends it again. A failed run says so; Retry is on
 * the message.
 */
import { useEffect, useRef, useState } from 'react';
import { ComposerPrimitive, useAuiState } from '@assistant-ui/react';
import { useI18n } from '@/i18n';

import { silenceState } from './silence';

interface LastMessageView {
  signature: string;
  failed: boolean;
  error: string;
}

function lastMessageView(messages: readonly unknown[]): LastMessageView {
  const last = messages[messages.length - 1] as
    | {
        id?: string;
        content?: unknown;
        status?: { type?: string; reason?: string; error?: unknown };
      }
    | undefined;
  if (!last) return { signature: '', failed: false, error: '' };
  const failed = last.status?.type === 'incomplete' && last.status.reason === 'error';
  const error =
    last.status?.error instanceof Error
      ? last.status.error.message
      : String(last.status?.error ?? '');
  return {
    signature: `${last.id}:${JSON.stringify(last.content ?? '').length}`,
    failed,
    error: failed ? error : '',
  };
}

export function RunStatusNotice() {
  const { t } = useI18n(['chat']);
  const running = useAuiState((s) => s.thread.isRunning);
  const signature = useAuiState((s) => lastMessageView(s.thread.messages).signature);
  const failed = useAuiState((s) => lastMessageView(s.thread.messages).failed);
  const error = useAuiState((s) => lastMessageView(s.thread.messages).error);
  // Silence since the last streamed change. The interval records it against
  // the answer's current signature, so a new change reads as zero at once.
  const key = `${signature}|${running}`;
  const [tick, setTick] = useState<{ key: string; ms: number }>({ key: '', ms: 0 });
  const lastChange = useRef(0);

  useEffect(() => {
    lastChange.current = Date.now();
  }, [key]);

  useEffect(() => {
    if (!running) return undefined;
    const id = setInterval(() => setTick({ key, ms: Date.now() - lastChange.current }), 1_000);
    return () => clearInterval(id);
  }, [running, key]);

  const silentMs = tick.key === key ? tick.ms : 0;

  if (failed && !running) {
    return (
      <p role="alert" className="px-3 py-1 text-xs">
        {t('chat:RUN.FAILED', {
          defaultValue: "The answer couldn't finish. Use Retry on the message to try again.",
        })}
        {error ? ` (${error})` : ''}
      </p>
    );
  }
  const state = silenceState(running, silentMs);
  if (state === 'none') return null;
  return (
    <div role="status" className="flex items-center gap-2 px-3 py-1 text-xs opacity-80">
      {state === 'still-working' ? (
        <span>{t('chat:RUN.STILL_WORKING', { defaultValue: 'Still working…' })}</span>
      ) : (
        <>
          <span>{t('chat:RUN.STALLED', { defaultValue: 'This answer has stalled.' })}</span>
          <ComposerPrimitive.Cancel className="rounded px-2 py-0.5 underline">
            {t('chat:ACTIONS.STOP', { defaultValue: 'Stop' })}
          </ComposerPrimitive.Cancel>
        </>
      )}
    </div>
  );
}
