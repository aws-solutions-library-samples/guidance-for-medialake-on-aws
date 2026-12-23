/**
 * The start screen: what shows when no conversation is open. A heading, the chat's own
 * message box (`ComposerBox`, the same one the thread uses) and four starter prompts.
 *
 * It only draws and asks. What a send does (a new session, never an old one; the tenant checks;
 * a message that could not be sent coming back as "not sent") is `AgentsWorkspace`'s start
 * logic, untouched. A starter fills the box and moves focus there: it never sends.
 */
import { useRef, type ReactNode } from 'react';
import { Folder, X } from 'lucide-react';
import { ComposerBox } from '@/features/chat/composer/ComposerBox';
import type { ResolvedReference } from '@/features/chat/mentions/types';
import { useSpaceT } from '@/features/spaces/useSpaceT';

const STARTER_KEYS = ['FIND', 'RECENT', 'TAGS', 'SUMMARY'] as const;

export function StartScreen({
  value,
  onValueChange,
  send,
  busy,
  notice,
  folderName,
  onClearFolder,
}: {
  value: string;
  onValueChange: (value: string) => void;
  send: (text: string, mentions: ResolvedReference[]) => void;
  /** A first message is being sent: the text stays and a second send is refused. */
  busy: boolean;
  /** The failed or not-sent line, drawn above the box. */
  notice?: ReactNode;
  /** The folder the conversation will be put in; drawn as a chip with an X (`onClearFolder`). */
  folderName?: string;
  onClearFolder?: () => void;
}) {
  const st = useSpaceT();
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const fill = (text: string) => {
    onValueChange(text);
    requestAnimationFrame(() => {
      const el = inputRef.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(text.length, text.length);
    });
  };
  return (
    <div className="flex min-h-0 flex-1 flex-col items-center justify-center overflow-y-auto px-4 py-8">
      <div className="flex w-full max-w-[760px] flex-col gap-4">
        <h2 className="text-center text-xl font-semibold text-[var(--color-text)]">
          {st('START.HEADING')}
        </h2>
        {notice}
        {folderName !== undefined && (
          <div className="flex justify-center">
            <span className="inline-flex max-w-full items-center gap-1.5 rounded-full bg-[var(--color-primary)]/15 py-1 pl-3 pr-1.5 text-xs text-[var(--color-text)]">
              <Folder className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span className="truncate">{st('START.IN_FOLDER', { name: folderName })}</span>
              <button
                type="button"
                disabled={busy}
                aria-label={st('START.IN_FOLDER_CLEAR')}
                onClick={onClearFolder}
                className="grid h-5 w-5 shrink-0 place-items-center rounded-full outline-none hover:bg-[var(--surface-bg-hover)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-50"
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </span>
          </div>
        )}
        <ComposerBox
          value={value}
          onValueChange={onValueChange}
          send={send}
          busy={busy}
          placeholder={st('START.PLACEHOLDER')}
          inputRef={inputRef}
          autoFocus
        />
        <ul aria-label={st('START.STARTERS')} className="grid gap-2 sm:grid-cols-2">
          {STARTER_KEYS.map((key) => (
            <li key={key}>
              <button
                type="button"
                disabled={busy}
                onClick={() => fill(st(`START.STARTER_${key}`))}
                className="w-full rounded-xl border border-[var(--surface-border)] px-3 py-2 text-left text-sm text-[var(--color-text-secondary)] outline-none transition-colors duration-150 hover:bg-[var(--surface-bg-hover)] hover:text-[var(--color-text)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-50 motion-reduce:transition-none"
              >
                {st(`START.STARTER_${key}`)}
              </button>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
