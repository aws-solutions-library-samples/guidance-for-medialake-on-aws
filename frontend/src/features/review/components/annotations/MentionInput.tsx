/**
 * MentionInput — a comment composer with @mention suggestions.
 *
 * A textarea that, when the user types `@`, surfaces a suggestion list drawn
 * from the supplied `participants` (review participants). Selecting a suggestion
 * inserts the mention and records the id; on submit the collected mention ids
 * are passed alongside the body. Keyboard operable: ↑/↓ move the
 * suggestion selection, Enter accepts, Escape dismisses, ⌘/Ctrl+Enter submits.
 */

import { useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { Button } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';

interface MentionOption {
  id: string;
  label: string;
}

interface MentionInputProps {
  participants: MentionOption[];
  placeholder?: string;
  submitLabel: string;
  initialValue?: string;
  onSubmit: (body: string, mentions: string[]) => void;
  onCancel?: () => void;
}

/** Extract the active `@token` at the caret, if any. */
function activeMentionQuery(value: string, caret: number): { query: string; at: number } | null {
  const upto = value.slice(0, caret);
  const match = /@([\w.\- ]*)$/.exec(upto);
  if (!match) return null;
  return { query: match[1].toLowerCase(), at: caret - match[1].length - 1 };
}

export function MentionInput({
  participants,
  placeholder,
  submitLabel,
  initialValue = '',
  onSubmit,
  onCancel,
}: MentionInputProps) {
  const { t } = useI18n(['review', 'common']);
  const [value, setValue] = useState(initialValue);
  const [caret, setCaret] = useState(0);
  const [mentions, setMentions] = useState<MentionOption[]>([]);
  const [highlight, setHighlight] = useState(0);
  const taRef = useRef<HTMLTextAreaElement | null>(null);

  const query = useMemo(() => activeMentionQuery(value, caret), [value, caret]);
  const suggestions = useMemo(() => {
    if (!query) return [];
    return participants
      .filter(
        (p) =>
          p.label.toLowerCase().includes(query.query) || p.id.toLowerCase().includes(query.query)
      )
      .slice(0, 6);
  }, [participants, query]);

  const showSuggestions = suggestions.length > 0;

  const insertMention = (participant: MentionOption) => {
    if (!query) return;
    const before = value.slice(0, query.at);
    const after = value.slice(caret);
    const next = `${before}@${participant.label} ${after}`;
    setValue(next);
    setMentions((m) => (m.some((x) => x.id === participant.id) ? m : [...m, participant]));
    setHighlight(0);
    requestAnimationFrame(() => taRef.current?.focus());
  };

  const submit = () => {
    const body = value.trim();
    if (!body) return;
    // Only keep mentions still present in the final body; the WIRE carries ids.
    const kept = mentions.filter((m) => value.includes(`@${m.label}`)).map((m) => m.id);
    onSubmit(body, kept);
    setValue('');
    setMentions([]);
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (showSuggestions) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setHighlight((h) => (h + 1) % suggestions.length);
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        setHighlight((h) => (h - 1 + suggestions.length) % suggestions.length);
        return;
      }
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        insertMention(suggestions[highlight]);
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        setCaret(0);
        return;
      }
    }
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      submit();
    }
  };

  return (
    <div className="relative">
      {/* Plain textarea (not the RAC TextArea wrapper): mention handling needs a
          real ref + caret/selectionStart, which the wrapper does not forward. */}
      <textarea
        ref={taRef}
        value={value}
        placeholder={placeholder}
        aria-label={placeholder ?? submitLabel}
        rows={2}
        onChange={(e) => {
          setValue(e.target.value);
          setCaret(e.target.selectionStart ?? e.target.value.length);
        }}
        onKeyUp={(e) => setCaret((e.target as HTMLTextAreaElement).selectionStart ?? 0)}
        onClick={(e) => setCaret((e.target as HTMLTextAreaElement).selectionStart ?? 0)}
        onKeyDown={onKeyDown}
        className={clsx(
          surfaceClasses('input'),
          'w-full resize-y px-3 py-2 text-sm text-text placeholder:text-text-secondary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]'
        )}
      />
      {showSuggestions && (
        <ul
          role="listbox"
          aria-label={t('WORKSPACE.COMMENTS.MENTION_SUGGESTIONS')}
          className="absolute z-10 mt-1 max-h-40 w-56 overflow-auto rounded-md border border-[var(--surface-border)] bg-[var(--surface-elevated-bg)] py-1 shadow-[0_4px_16px_var(--surface-shadow)]"
        >
          {suggestions.map((p, i) => (
            <li key={p.id}>
              <button
                type="button"
                role="option"
                aria-selected={i === highlight}
                onClick={() => insertMention(p)}
                className={clsx(
                  'block w-full px-3 py-1.5 text-left text-sm',
                  i === highlight ? 'bg-primary/10 text-text' : 'text-text-secondary'
                )}
              >
                @{p.label}
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="mt-1 flex items-center justify-end gap-2">
        {onCancel && (
          <Button variant="ghost" size="sm" onPress={onCancel}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
        )}
        <Button variant="primary" size="sm" onPress={submit} isDisabled={!value.trim()}>
          {submitLabel}
        </Button>
      </div>
    </div>
  );
}
