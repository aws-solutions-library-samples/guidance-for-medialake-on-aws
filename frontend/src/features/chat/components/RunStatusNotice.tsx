/**
 * RunStatusNotice — the silence states of a running reply.
 *
 * While a run streams, 15 s with no new content shows "Still working…", and
 * 60 s shows "This answer has stalled" with Stop, after which the message's
 * own Retry (the action bar) sends it again. A failed run is not shown here: its own
 * message carries the error row with Retry.
 */
import { useEffect, useRef, useState } from 'react';
import { ComposerPrimitive, useAuiState } from '@assistant-ui/react';
import { useI18n } from '@/i18n';

import { silenceState } from './silence';

/** What changed in the last message, as a string a selector can return (React #185). */
function lastMessageSignature(messages: readonly unknown[]): string {
  const last = messages[messages.length - 1] as { id?: string; content?: unknown } | undefined;
  if (!last) return '';
  return `${last.id}:${JSON.stringify(last.content ?? '').length}`;
}

export function RunStatusNotice() {
  const { t } = useI18n(['chat']);
  const running = useAuiState((s) => s.thread.isRunning);
  const signature = useAuiState((s) => lastMessageSignature(s.thread.messages));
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
