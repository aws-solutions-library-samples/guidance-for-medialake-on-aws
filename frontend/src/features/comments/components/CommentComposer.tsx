/**
 * CommentComposer — a mention-aware comment/reply composer.
 *
 * Typing `@` opens a suggestion popover backed by the shared mentionable
 * directory (`useMentionable`); selecting a person inserts a visible `@Name`
 * token and records a resolved `{kind:'user', id}` mention. On submit the
 * callback receives `(body, mentions)`. Mentions are tracked structurally by id
 * so the persisted list never depends on parsing the display text.
 *
 * v1 resolves users only; the directory accepts teams for the fast-follow.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { Send } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import { useMentionable } from '../api/commentHooks';
import type { MentionCandidate, MentionTarget } from '../types';

export interface CommentComposerProps {
  onSubmit: (body: string, mentions: MentionTarget[]) => void;
  isSubmitting?: boolean;
  placeholder?: string;
  autoFocus?: boolean;
  /** Compact styling for inline reply composers. */
  compact?: boolean;
}

/** How many suggestions to show at once. */
const MAX_SUGGESTIONS = 8;

/** The active `@query` at the caret, or null when not mentioning. */
function activeMention(text: string, caret: number): { query: string; start: number } | null {
  const upto = text.slice(0, caret);
  const at = upto.lastIndexOf('@');
  if (at < 0) return null;
  // Only trigger when @ starts a token (start of text or after whitespace).
  if (at > 0 && !/\s/.test(upto[at - 1])) return null;
  const query = upto.slice(at + 1);
  if (/\s/.test(query)) return null; // whitespace closes the mention
  return { query, start: at };
}

export function CommentComposer({
  onSubmit,
  isSubmitting = false,
  placeholder,
  autoFocus = false,
  compact = false,
}: CommentComposerProps) {
  const { t } = useI18n(['assets']);
  const [text, setText] = useState('');
  const [caret, setCaret] = useState(0);
  const [mentions, setMentions] = useState<Map<string, MentionTarget & { label: string }>>(
    new Map()
  );
  const [activeIndex, setActiveIndex] = useState(0);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const listRef = useRef<HTMLUListElement>(null);

  const mention = useMemo(() => activeMention(text, caret), [text, caret]);

  /**
   * The directory is fetched EAGERLY (on mount, `enabled: true`) with an empty
   * query, and filtered locally as the user types. Previously the query only
   * fired once `@` was typed, so the popover appeared a request late — the user
   * saw a visible pause before any names showed. One cached list up front means
   * the popover is instant, and `staleTime` keeps it warm across composers.
   */
  const { data: candidates = [], isLoading: candidatesLoading } = useMentionable('', true);

  const suggestions = useMemo(() => {
    if (!mention) return [];
    const q = mention.query.trim().toLowerCase();
    const pool = q
      ? candidates.filter(
          (c) =>
            c.displayName.toLowerCase().includes(q) || (c.secondary ?? '').toLowerCase().includes(q)
        )
      : candidates;
    return pool.slice(0, MAX_SUGGESTIONS);
  }, [mention, candidates]);

  const open = mention !== null && suggestions.length > 0;

  // Reset the highlight whenever the active query changes. Done during render
  // (React's sanctioned "adjust state on prop/derived change") rather than in an
  // effect, which would trigger a cascading re-render.
  const activeQuery = mention?.query ?? null;
  const [seenQuery, setSeenQuery] = useState<string | null>(activeQuery);
  if (seenQuery !== activeQuery) {
    setSeenQuery(activeQuery);
    setActiveIndex(0);
  }

  // Keep the highlighted row scrolled into view during keyboard navigation.
  // `scrollIntoView` is optional-called: it is absent in jsdom and in some
  // embedded webviews, and a missing scroll must never break the popover.
  useEffect(() => {
    if (!open) return;
    const el = listRef.current?.querySelector<HTMLElement>('[data-active="true"]');
    el?.scrollIntoView?.({ block: 'nearest' });
  }, [activeIndex, open]);

  const insertMention = (c: MentionCandidate) => {
    if (!mention) return;
    const before = text.slice(0, mention.start);
    const after = text.slice(caret);
    const token = `@${c.displayName}`;
    const next = `${before}${token} ${after}`;
    setText(next);
    setMentions((prev) =>
      new Map(prev).set(c.id, { kind: c.kind, id: c.id, label: c.displayName })
    );
    // Restore focus; caret lands after the inserted token.
    requestAnimationFrame(() => {
      const pos = (before + token + ' ').length;
      textareaRef.current?.focus();
      textareaRef.current?.setSelectionRange(pos, pos);
      setCaret(pos);
    });
  };

  const submit = () => {
    const body = text.trim();
    if (!body) return;
    /**
     * Only send mentions whose token is STILL in the body.
     *
     * The map accumulates as you pick from the popover, so without this a
     * mention you inserted and then deleted from the text would still be
     * submitted — notifying someone who is not mentioned in the comment anyone
     * can see. The visible text is the contract.
     */
    const kept = [...mentions.values()]
      .filter((m) => body.includes(`@${m.label}`))
      .map(({ kind, id }) => ({ kind, id }));
    onSubmit(body, kept);
    setText('');
    setMentions(new Map());
  };

  /**
   * Keyboard model while the suggestion popover is open: ArrowDown/ArrowUp move
   * the highlight, Enter/Tab accept it, Escape closes. These are intercepted
   * BEFORE the textarea sees them so Enter never inserts a newline mid-mention
   * and ArrowDown never just moves the caret.
   */
  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (open) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setActiveIndex((i) => (i + 1) % suggestions.length);
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        setActiveIndex((i) => (i - 1 + suggestions.length) % suggestions.length);
        return;
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault();
        insertMention(suggestions[activeIndex]);
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        // Close the popover without losing the typed text: nudge the caret so
        // `activeMention` no longer matches.
        setCaret(text.length);
        setText((prev) => prev);
        textareaRef.current?.setSelectionRange(text.length, text.length);
        return;
      }
    }
    // Submit with Cmd/Ctrl+Enter when the popover is closed.
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      submit();
    }
  };

  const listboxId = 'comment-mention-listbox';

  return (
    <div className="relative flex flex-col gap-1.5" data-testid="comment-composer">
      <textarea
        ref={textareaRef}
        className={
          'w-full resize-none rounded-md border border-border bg-surface px-2 py-1.5 ' +
          'text-xs text-text placeholder:text-text-tertiary focus:border-primary'
        }
        rows={compact ? 2 : 3}
        value={text}
        autoFocus={autoFocus}
        placeholder={placeholder ?? t('DETAIL.COMMENTS.COMPOSER_PLACEHOLDER')}
        onChange={(e) => {
          setText(e.target.value);
          setCaret(e.target.selectionStart ?? e.target.value.length);
        }}
        onKeyDown={onKeyDown}
        onKeyUp={(e) => setCaret((e.target as HTMLTextAreaElement).selectionStart ?? 0)}
        onClick={(e) => setCaret((e.target as HTMLTextAreaElement).selectionStart ?? 0)}
        aria-label={t('DETAIL.COMMENTS.COMPOSER_PLACEHOLDER')}
        // Deliberately NOT role="combobox": that would override the textarea's
        // implicit `textbox` role (combobox is for single-line inputs), which
        // breaks assistive-tech expectations for a multi-line composer.
        // `aria-controls` + `aria-activedescendant` are valid on textbox and are
        // what announce the highlighted suggestion during keyboard navigation.
        aria-controls={open ? listboxId : undefined}
        aria-activedescendant={open ? `mention-opt-${activeIndex}` : undefined}
        aria-autocomplete="list"
      />

      {mention && suggestions.length === 0 && candidatesLoading && (
        <div
          className="absolute z-10 mt-1 w-full rounded-md border border-border bg-surface px-2 py-1.5 shadow-lg"
          style={{ top: '100%' }}
        >
          <span className="text-[10px] text-text-tertiary">{t('DETAIL.COMMENTS.LOADING')}</span>
        </div>
      )}

      {open && (
        <ul
          ref={listRef}
          id={listboxId}
          className="absolute z-10 mt-1 max-h-48 w-full overflow-auto rounded-md border border-border bg-surface shadow-lg"
          style={{ top: '100%' }}
          role="listbox"
          data-testid="mention-suggestions"
        >
          {suggestions.map((c, i) => (
            <li key={`${c.kind}:${c.id}`}>
              <button
                type="button"
                id={`mention-opt-${i}`}
                role="option"
                aria-selected={i === activeIndex}
                data-active={i === activeIndex}
                className={clsx(
                  'flex w-full flex-col items-start px-2 py-1 text-left',
                  i === activeIndex ? 'bg-primary/15' : 'hover:bg-surface-variant'
                )}
                // Keep the textarea focused so the caret/selection survives.
                onMouseDown={(e) => e.preventDefault()}
                onMouseEnter={() => setActiveIndex(i)}
                onClick={() => insertMention(c)}
              >
                <span className="flex items-center gap-1.5 text-xs text-text">
                  {c.displayName}
                  {c.kind === 'team' && (
                    <span className="rounded-sm bg-surface-variant px-1 text-[9px] uppercase text-text-tertiary">
                      {t('DETAIL.COMMENTS.TEAM_TAG')}
                    </span>
                  )}
                </span>
                {c.secondary && (
                  <span className="text-[10px] text-text-tertiary">{c.secondary}</span>
                )}
              </button>
            </li>
          ))}
        </ul>
      )}

      <div className="flex justify-end">
        <Button
          size="sm"
          variant="primary"
          className="h-6 gap-1 px-2.5 text-[10px]"
          isDisabled={!text.trim() || isSubmitting}
          onPress={submit}
        >
          {isSubmitting ? (
            <Spinner size="sm" />
          ) : (
            <>
              <Send size={11} aria-hidden="true" />
              {t('DETAIL.COMMENTS.SUBMIT')}
            </>
          )}
        </Button>
      </div>
    </div>
  );
}
