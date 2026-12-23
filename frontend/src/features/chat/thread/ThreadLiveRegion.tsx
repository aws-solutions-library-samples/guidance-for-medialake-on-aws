/**
 * One polite live region for the thread: "Reply finished", "Needs your input",
 * "Reply failed". It says what changed, never the token stream.
 *
 * Plain `aria-live`, not `role="status"`: the composer's own notes and the silence line
 * are status regions, and a second one would read twice.
 */
import { useEffect, useRef, useState } from 'react';
import { useAuiState } from '@assistant-ui/react';

import { useI18n } from '@/i18n';
import { useAnyPendingConfirm } from '../runtime/toolConfirm';

interface Flags {
  running: boolean;
  failed: boolean;
  needsInput: boolean;
}

function readFlags(messages: readonly unknown[], running: boolean): string {
  const last = messages[messages.length - 1] as
    { status?: { type?: string; reason?: string }; content?: unknown } | undefined;
  const failed = last?.status?.type === 'incomplete' && last.status.reason === 'error';
  // Tool parts carry no status of their own in the thread state; the message does.
  const needsInput = last?.status?.type === 'requires-action';
  return `${running ? 1 : 0}${failed ? 1 : 0}${needsInput ? 1 : 0}`;
}

export function ThreadLiveRegion() {
  const { t } = useI18n(['chat']);
  const waitingCard = useAnyPendingConfirm();
  const signature = useAuiState((s) => readFlags(s.thread.messages, s.thread.isRunning));
  const flags: Flags = {
    running: signature[0] === '1',
    failed: signature[1] === '1',
    needsInput: signature[2] === '1' || waitingCard,
  };
  const previous = useRef<Flags>({ running: false, failed: false, needsInput: false });
  const [message, setMessage] = useState('');

  useEffect(() => {
    const before = previous.current;
    previous.current = flags;
    if (flags.needsInput && !before.needsInput) {
      setMessage(t('chat:LIVE.NEEDS_INPUT', { defaultValue: 'Needs your input' }));
    } else if (before.running && !flags.running) {
      setMessage(
        flags.failed
          ? t('chat:LIVE.FAILED', { defaultValue: 'Reply failed' })
          : t('chat:LIVE.FINISHED', { defaultValue: 'Reply finished' })
      );
    } else if (flags.running && !before.running) {
      setMessage('');
    }
    // `flags` is derived from `signature` and `waitingCard`; they are the dependencies.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature, waitingCard, t]);

  return (
    <div aria-live="polite" aria-atomic="true" className="sr-only" data-testid="thread-live-region">
      {message}
    </div>
  );
}
