/**
 * ComposerBox: THE message box of the chat. One controlled box, no runtime dependency.
 *
 * The thread wraps it for follow-up messages, and the start screen can wrap it for the
 * first one. It is the mention engine (`MentionComposer`, `#type:key:value`) in its box
 * layout: text grows 1 to 8 lines, the bottom row holds the host's controls (the + menu,
 * Tools, Model) and the send button, which becomes Stop while a reply runs.
 *
 * Esc closes the mention list first (the engine does that), then stops a running reply.
 */
import { useMemo, useRef, type KeyboardEvent, type ReactNode, type RefObject } from 'react';
import { Plus } from 'lucide-react';

import { useI18n } from '@/i18n';

import { MentionComposer } from '../components/MentionComposer';
import { declinePendingToolActions } from '../runtime/toolConfirm';
import { MENTION_SIGIL } from '../mentions/grammar';
import type { ResolvedReference } from '../mentions/types';

export interface ComposerBoxProps {
  value: string;
  onValueChange: (value: string) => void;
  /** The trimmed text and the `#` mentions that resolved. */
  send: (text: string, mentions: ResolvedReference[]) => void;
  /** A reply is running: the send button is Stop. */
  running?: boolean;
  onStop?: () => void;
  /** Set when no model is allowed: the box is disabled and the note is shown above it. */
  blockedReason?: string;
  /** Bottom row, left of the send button. */
  toolbar?: ReactNode;
  placeholder?: string;
  density?: 'comfortable' | 'compact';
  /** Sending is in progress elsewhere: keep the text, refuse another send. */
  busy?: boolean;
  autoFocus?: boolean;
  inputRef?: RefObject<HTMLTextAreaElement | null>;
  inputId?: string;
  /** Runs before the box's own keys; `preventDefault()` claims the key (e.g. `/prompt` + Enter). */
  onKeyDown?: (e: KeyboardEvent<HTMLTextAreaElement>) => void;
}

export function ComposerBox({
  value,
  onValueChange,
  send,
  running = false,
  onStop,
  blockedReason,
  toolbar,
  placeholder,
  density = 'comfortable',
  busy,
  autoFocus,
  inputRef,
  inputId,
  onKeyDown,
}: ComposerBoxProps) {
  const { t } = useI18n(['chat']);
  const blocked = Boolean(blockedReason);
  const innerRef = useRef<HTMLTextAreaElement | null>(null);
  // The engine writes the textarea into the ref it is given; the host's ref follows it.
  const refs = useMemo<RefObject<HTMLTextAreaElement | null>>(
    () => ({
      get current() {
        return innerRef.current;
      },
      set current(el: HTMLTextAreaElement | null) {
        innerRef.current = el;
        if (inputRef) inputRef.current = el;
      },
    }),
    [inputRef]
  );

  /** The + button: add a `#` at the end of the text so the mention list opens. */
  const startMention = () => {
    const el = innerRef.current;
    if (!el || blocked) return;
    const lead = value && !/\s$/.test(value) ? ' ' : '';
    const next = `${value}${lead}${MENTION_SIGIL}`;
    onValueChange(next);
    requestAnimationFrame(() => {
      el.focus();
      el.setSelectionRange(next.length, next.length);
      // The engine reads the caret on key up: tell it the caret moved.
      el.dispatchEvent(new Event('keyup', { bubbles: true }));
    });
  };

  return (
    <div data-density={density} className="flex flex-col gap-1.5">
      {blockedReason ? (
        <p role="status" className="px-1 text-xs text-[var(--color-text-secondary)]">
          {blockedReason}
        </p>
      ) : null}
      <MentionComposer
        variant="box"
        value={value}
        onValueChange={onValueChange}
        onSend={send}
        onKeyDown={onKeyDown}
        isLoading={running}
        onStop={onStop}
        onEscape={
          running
            ? () => {
                // Same as the Stop button: a waiting save/deploy/run card is declined.
                declinePendingToolActions();
                onStop?.();
              }
            : undefined
        }
        toolbar={
          <>
            <button
              type="button"
              onClick={startMention}
              disabled={blocked}
              aria-label={t('chat:COMPOSER.MENTION', {
                defaultValue: 'Mention an asset or collection',
              })}
              title={t('chat:COMPOSER.MENTION', { defaultValue: 'Mention an asset or collection' })}
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-variant)] disabled:opacity-40"
            >
              <Plus aria-hidden="true" className="h-4 w-4" />
            </button>
            {toolbar}
          </>
        }
        disabled={blocked}
        busy={busy}
        autoFocus={autoFocus && !blocked}
        inputRef={refs}
        inputId={inputId}
        placeholder={
          placeholder ??
          t('chat:COMPOSER.PLACEHOLDER', {
            defaultValue: 'Message the agent, or type # to mention',
          })
        }
        sendLabel={t('chat:ACTIONS.SEND_MESSAGE', { defaultValue: 'Send message' })}
        stopLabel={t('chat:ACTIONS.STOP', { defaultValue: 'Stop' })}
      />
    </div>
  );
}
