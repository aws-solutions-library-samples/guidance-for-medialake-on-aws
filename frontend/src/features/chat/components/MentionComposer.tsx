/**
 * MentionComposer — contract-driven two-step mention composer.
 *
 * Replaces the chat panel's bare textarea. A textarea holds the message in
 * canonical mention grammar (`#{type}:{key}:{value}` — `#` resolves an entity
 * identity; `@` is the search service's metadata-value sigil and is not this
 * composer's concern); mentions are surfaced as
 * chips with per-token validation state, and a grouped suggestion popover
 * drives the two-step type → key → value flow entirely from the fetched
 * capabilities document (no hardcoded lists or routes — M2).
 *
 * Interaction model (keyboard nav "per RAC patterns"): the textarea owns typing
 * and filtering; pressing ArrowDown while suggestions are open hands focus to
 * the RAC `ListBox` (via {@link MentionSuggestions}) where arrow keys + Enter
 * select and Escape closes and returns to the textarea. Only primitives from
 * `@/shared/components/ui/primitives` are used — never react-aria-components
 * directly.
 *
 * Validation is hybrid:
 * - unknown type/key → inline error chip, send BLOCKED until fixed/deleted;
 * - resolvable but unresolved value → chip offers explicit degrade-to-text
 *   (strip the token to plain words), after which send proceeds — never a
 *   silent guess.
 *
 * On send the callback receives `(text, resolvedMentions)`; a later change wires the
 * resolved array into the invocation context payload. Until then the array is a
 * clean, typed seam the existing send path can ignore.
 */

import { declinePendingToolActions } from '../runtime/toolConfirm';
import { useEffect, useId, useRef, useState } from 'react';
import { Send, Square, AlertCircle, Type as TypeIcon } from 'lucide-react';
import { clsx } from 'clsx';
import type { ReactNode, RefObject } from 'react';
import { Chip, Spinner, Tooltip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useMentionCapabilities } from '../mentions/useMentionCapabilities';
import { useMentionResolver, resolveMention } from '../mentions/useMentionResolver';
import {
  getDefaultKeyPolicy,
  getKeySuggestions,
  getTypeSuggestions,
  isKeySearchable,
} from '../mentions/contract';
import {
  MENTION_SIGIL,
  detectActiveMention,
  effectiveKey,
  scanMentions,
  serializeMention,
  validateParts,
} from '../mentions/grammar';
import type { MentionParts, MentionValidity, ResolvedReference } from '../mentions/types';
import type { KeySuggestion, TypeSuggestion } from '../mentions/contract';
import type { ResolverSuggestion } from '../mentions/types';
import { MentionSuggestions } from './MentionSuggestions';

type ResolutionState =
  | { status: 'pending' }
  | { status: 'resolved'; reference: ResolvedReference }
  | { status: 'unresolved' };

export interface MentionComposerProps {
  value: string;
  onValueChange: (value: string) => void;
  /** Send the message text plus any successfully resolved mentions. */
  onSend: (text: string, resolvedMentions: ResolvedReference[]) => void;
  /** Abort the in-flight turn. When set, the send button becomes Stop while loading. */
  onStop?: () => void;
  isLoading?: boolean;
  placeholder?: string;
  /** Optional leading control (e.g. the attach-file button). */
  leading?: ReactNode;
  /** Mirror of the internal textarea ref, so the host can focus the composer. */
  inputRef?: RefObject<HTMLTextAreaElement | null>;
  /**
   * Host keyboard handler, run *before* the composer's own handling. Call
   * `preventDefault()` to claim the key; anything left unclaimed falls through
   * to the mention navigation and Enter-to-send below.
   */
  onKeyDown?: (e: React.KeyboardEvent<HTMLTextAreaElement>) => void;
  /** Escape with no suggestion list open (an open list closes first). */
  onEscape?: () => void;
  /** Id for the textarea, so a shortcut elsewhere can focus it. */
  inputId?: string;
  /** Replaces the textarea's own classes, for a host that draws the frame itself. */
  inputClassName?: string;
  /** Rendered between the textarea and the send button (e.g. a shortcut hint). */
  trailing?: ReactNode;
  /** Sending is in progress elsewhere: keep the text, refuse another send. */
  busy?: boolean;
  /**
   * `box` draws one rounded box: the text (1 to 8 lines), then a bottom row with `toolbar` on
   * the left and send or stop on the right. `inline` is the dock's single row.
   */
  variant?: 'inline' | 'box';
  /** Box variant: controls on the bottom row, left of the send button. */
  toolbar?: ReactNode;
  /** The text cannot be edited or sent (no model is allowed). */
  disabled?: boolean;
  autoFocus?: boolean;
  /** Names for the send and stop buttons, for a host with its own wording. */
  sendLabel?: string;
  stopLabel?: string;
}

/** Eight lines of 24 px: where the box stops growing and scrolls. */
const BOX_MAX_HEIGHT = 192;

/** Replace `text[start..end)` with `replacement`. */
function spliceText(text: string, start: number, end: number, replacement: string): string {
  return text.slice(0, start) + replacement + text.slice(end);
}

/** A committed mention as scanned from the current text. */
interface ChipModel {
  key: string;
  start: number;
  end: number;
  parts: MentionParts;
  validity: MentionValidity;
  resolution: ResolutionState | undefined;
}

export function MentionComposer({
  value,
  onValueChange,
  onSend,
  onStop,
  isLoading = false,
  placeholder,
  leading,
  inputRef,
  onKeyDown,
  onEscape,
  inputId,
  inputClassName,
  trailing,
  busy = false,
  variant = 'inline',
  toolbar,
  disabled = false,
  autoFocus = false,
  sendLabel,
  stopLabel,
}: MentionComposerProps) {
  const { t } = useI18n('chat');
  const { data: document } = useMentionCapabilities();

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  /** Keep the optional host ref pointing at the same element as the internal one. */
  const setTextareaRef = (el: HTMLTextAreaElement | null) => {
    textareaRef.current = el;
    if (inputRef) {
      inputRef.current = el;
    }
  };
  const [cursor, setCursor] = useState(0);
  // Resolution results keyed by canonical mention string (stable across edits).
  const [resolutions, setResolutions] = useState<Record<string, ResolutionState>>({});
  // Canonicals with an in-flight resolver call, so we launch each exactly once
  // (a plain ref — mutating it must not re-trigger the resolution effect).
  const inFlightRef = useRef<Set<string>>(new Set());
  const listboxId = useId();

  // Esc closes the list for THIS text. The caret is re-read on every key up, so closing by
  // moving the caret was undone by the Esc key's own release; the dismissal is remembered
  // against the text instead and lapses as soon as the text changes.
  const [dismissed, setDismissed] = useState<{ start: number; value: string } | null>(null);
  const detected = detectActiveMention(value, cursor);
  const active =
    detected && dismissed && dismissed.value === value && dismissed.start === detected.start
      ? null
      : detected;

  // --- Live value autocomplete (only for searchable keys) -------------
  const valueStage = active?.stage === 'value';
  const activeType = active?.type ?? '';
  const activeKey = valueStage
    ? active?.key ||
      effectiveKey({ type: activeType, value: '' }, document?.resolvableTypes?.[activeType])
    : '';
  const { suggestions: valueSuggestions, isLoading: isResolving } = useMentionResolver({
    document,
    type: activeType,
    key: activeKey,
    value: active?.fragment ?? '',
    enabled: Boolean(
      valueStage && activeType && activeKey && isKeySearchable(document, activeType, activeKey)
    ),
  });

  // --- Background resolution of committed, grammar-valid mentions ------------
  const mentions = scanMentions(value).map((m): ChipModel => {
    const canonical = serializeMention(m.parts);
    return {
      key: `${m.start}:${canonical}`,
      start: m.start,
      end: m.end,
      parts: m.parts,
      validity: validateParts(m.parts, document),
      resolution: resolutions[canonical],
    };
  });

  useEffect(() => {
    if (!document) return;
    const inFlight = inFlightRef.current;
    const pending = scanMentions(value)
      .map((m) => ({ parts: m.parts, canonical: serializeMention(m.parts) }))
      .filter(
        ({ parts, canonical }) =>
          validateParts(parts, document) === 'valid' &&
          resolutions[canonical] === undefined &&
          !inFlight.has(canonical)
      );
    if (pending.length === 0) return;

    // Launch each resolution exactly once. The `inFlight` ref (not effect state)
    // guards re-entry, so recording the `pending` status below — which mutates
    // `resolutions` and re-runs this effect — never cancels the live request.
    pending.forEach(({ canonical }) => inFlight.add(canonical));
    setResolutions((prev) => {
      const next = { ...prev };
      pending.forEach(({ canonical }) => {
        next[canonical] = { status: 'pending' };
      });
      return next;
    });
    pending.forEach(({ parts, canonical }) => {
      void resolveMention(document, parts)
        .then((reference) => {
          setResolutions((prev) => ({
            ...prev,
            [canonical]: reference ? { status: 'resolved', reference } : { status: 'unresolved' },
          }));
        })
        .finally(() => {
          inFlight.delete(canonical);
        });
    });
  }, [value, document, resolutions]);

  const hasGrammarError = mentions.some(
    (m) => m.validity === 'unknown-type' || m.validity === 'unknown-key'
  );
  const canSend = value.trim().length > 0 && !isLoading && !busy && !hasGrammarError && !disabled;

  const resolvedMentions = mentions
    .map((m) => (m.resolution?.status === 'resolved' ? m.resolution.reference : null))
    .filter((r): r is ResolvedReference => r !== null);

  const setTextAndCaret = (nextText: string, caret: number) => {
    onValueChange(nextText);
    setCursor(caret);
    requestAnimationFrame(() => {
      const el = textareaRef.current;
      if (el) {
        el.focus();
        el.setSelectionRange(caret, caret);
      }
    });
  };

  const handleSelectType = (suggestion: TypeSuggestion) => {
    if (!active) return;
    const insert = `${MENTION_SIGIL}${suggestion.token}:`;
    setTextAndCaret(
      spliceText(value, active.start, active.end, insert),
      active.start + insert.length
    );
  };

  const handleSelectKey = (suggestion: KeySuggestion) => {
    if (!active) return;
    const insert = `${MENTION_SIGIL}${active.type}:${suggestion.key}:`;
    setTextAndCaret(
      spliceText(value, active.start, active.end, insert),
      active.start + insert.length
    );
  };

  const handleSelectValue = (suggestion: ResolverSuggestion) => {
    if (!active) return;
    const key = active.key || activeKey;
    const parts: MentionParts = {
      type: active.type,
      key: key || undefined,
      value: suggestion.value,
    };
    const canonical = serializeMention(parts);
    // The suggestion came straight from the resolver — record it resolved.
    setResolutions((prev) => ({
      ...prev,
      [canonical]: {
        status: 'resolved',
        reference: {
          type: parts.type,
          key: key || effectiveKey(parts, document?.resolvableTypes?.[parts.type]),
          value: suggestion.value,
          id: suggestion.id,
          displayValue: suggestion.displayValue,
        },
      },
    }));
    const insert = `${canonical} `;
    setTextAndCaret(
      spliceText(value, active.start, active.end, insert),
      active.start + insert.length
    );
  };

  /** Delete a committed mention entirely (grammar-error fix path). */
  const handleDeleteMention = (m: ChipModel) => {
    setTextAndCaret(spliceText(value, m.start, m.end, '').replace(/\s{2,}/g, ' '), m.start);
  };

  /** Degrade an unresolvable mention to plain text — never a silent guess. */
  const handleDegradeMention = (m: ChipModel) => {
    setTextAndCaret(
      spliceText(value, m.start, m.end, m.parts.value),
      m.start + m.parts.value.length
    );
  };

  const closeSuggestions = () => {
    if (active) setDismissed({ start: active.start, value });
    textareaRef.current?.focus();
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    // The host gets first refusal (e.g. Enter applying a pending action card
    // while the input is empty); it claims a key by calling preventDefault().
    onKeyDown?.(e);
    if (e.defaultPrevented) return;
    if (active && e.key === 'ArrowDown') {
      // Hand off to the RAC ListBox for arrow/Enter selection.
      e.preventDefault();
      window.document
        .getElementById(listboxId)
        ?.querySelector<HTMLElement>('[role="listbox"]')
        ?.focus();
      return;
    }
    if (active && e.key === 'Escape') {
      e.preventDefault();
      closeSuggestions();
      return;
    }
    if (!active && e.key === 'Escape' && onEscape) {
      e.preventDefault();
      onEscape();
      return;
    }
    // Enter that confirms an IME candidate (keyCode 229) is not a send.
    const composing = e.nativeEvent.isComposing || e.keyCode === 229;
    if (e.key === 'Enter' && !e.shiftKey && !active && !composing) {
      e.preventDefault();
      handleSend();
    }
  };

  const syncCursor = () => setCursor(textareaRef.current?.selectionStart ?? 0);

  const handleSend = () => {
    if (!canSend) return;
    // A save/deploy/run card left waiting is declined: typing a new message is moving on.
    declinePendingToolActions();
    onSend(value.trim(), resolvedMentions);
  };

  // Grows with the text: up to 160 px in the dock, 8 lines (192 px) in the box.
  const maxHeight = variant === 'box' ? BOX_MAX_HEIGHT : 160;
  useEffect(() => {
    const el = textareaRef.current;
    if (el) {
      el.style.height = 'auto';
      el.style.height = `${Math.min(el.scrollHeight, maxHeight)}px`;
    }
  }, [value, maxHeight]);

  const showSuggestions = Boolean(active);
  const boxed = variant === 'box';

  const actionButton =
    isLoading && onStop ? (
      <button
        type="button"
        onClick={() => {
          // Stopping the turn also answers a waiting save/deploy/run card: declined.
          declinePendingToolActions();
          onStop();
        }}
        className={
          boxed
            ? 'flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-[var(--color-danger)] text-[var(--color-danger)] hover:bg-[var(--color-danger)]/10'
            : 'p-2.5 rounded-xl bg-[var(--color-danger)]/15 text-[var(--color-danger)] hover:bg-[var(--color-danger)]/25 transition-all'
        }
        aria-label={stopLabel ?? t('ACTIONS.STOP')}
      >
        <Square className={boxed ? 'h-3.5 w-3.5' : 'w-5 h-5'} />
      </button>
    ) : (
      <button
        type="button"
        onClick={handleSend}
        disabled={!canSend}
        className={clsx(
          boxed
            ? 'flex h-8 w-8 shrink-0 items-center justify-center rounded-full'
            : 'p-2.5 rounded-xl',
          'transition-all',
          canSend
            ? 'bg-[var(--color-primary)] text-text-on-primary hover:opacity-90'
            : 'bg-[var(--color-surface-variant)] text-[var(--color-text-tertiary)]'
        )}
        aria-label={sendLabel ?? t('MENTIONS.SEND')}
      >
        <Send className={boxed ? 'h-4 w-4' : 'w-5 h-5'} />
      </button>
    );

  return (
    <div className="relative flex flex-col gap-1.5">
      {mentions.length > 0 && (
        <MentionChipTray
          mentions={mentions}
          onDelete={handleDeleteMention}
          onDegrade={handleDegradeMention}
        />
      )}

      {showSuggestions && active && (
        <div id={listboxId} className="absolute bottom-full left-0 z-50 mb-2 w-full max-w-sm">
          <MentionSuggestions
            stage={active.stage}
            typeSuggestions={getTypeSuggestions(
              document,
              active.stage === 'type' ? active.fragment : ''
            )}
            keySuggestions={
              active.stage === 'key'
                ? getKeySuggestions(document, active.type, active.fragment)
                : []
            }
            valueSuggestions={valueSuggestions}
            defaultKeyPolicy={getDefaultKeyPolicy(document, active.type)}
            isResolving={isResolving}
            autoFocus={false}
            onSelectType={handleSelectType}
            onSelectKey={handleSelectKey}
            onSelectValue={handleSelectValue}
            onEscape={closeSuggestions}
          />
        </div>
      )}

      <div
        className={
          boxed
            ? 'flex flex-col gap-1 rounded-2xl border border-[var(--surface-raised-border)] bg-[var(--surface-raised-bg)] p-2 focus-within:border-[var(--color-primary)]'
            : 'flex items-end gap-2'
        }
      >
        {leading}
        <textarea
          ref={setTextareaRef}
          value={value}
          onChange={(e) => {
            // Any edit ends a dismissal of the mention list.
            setDismissed(null);
            onValueChange(e.target.value);
            setCursor(e.target.selectionStart ?? e.target.value.length);
          }}
          onKeyDown={handleKeyDown}
          onKeyUp={syncCursor}
          onClick={syncCursor}
          onSelect={syncCursor}
          placeholder={placeholder ?? t('MENTIONS.PLACEHOLDER')}
          rows={1}
          id={inputId}
          disabled={disabled}
          autoFocus={autoFocus}
          aria-label={t('MENTIONS.INPUT_LABEL')}
          className={
            inputClassName ??
            (boxed
              ? 'w-full resize-none bg-transparent px-2 py-1.5 text-sm text-[var(--color-text)] outline-none placeholder:text-[var(--color-text-tertiary)] disabled:opacity-60'
              : 'flex-1 px-4 py-2.5 rounded-xl bg-[var(--color-surface)] border border-[var(--color-border)] text-sm text-[var(--color-text)] placeholder:text-[var(--color-text-tertiary)] focus:outline-none focus:ring-2 focus:ring-[var(--color-primary)]/30 resize-none')
          }
        />
        {boxed ? (
          <div className="flex items-center gap-1">
            <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1">{toolbar}</div>
            {trailing}
            {actionButton}
          </div>
        ) : (
          <>
            {trailing}
            {actionButton}
          </>
        )}
      </div>

      {hasGrammarError && (
        <p className="flex items-center gap-1 px-1 text-xs text-status-error-text">
          <AlertCircle className="w-3.5 h-3.5" />
          {t('MENTIONS.GRAMMAR_ERROR_BLOCKS_SEND')}
        </p>
      )}
    </div>
  );
}

// Chip tray — per-token validation state

function MentionChipTray({
  mentions,
  onDelete,
  onDegrade,
}: {
  mentions: ChipModel[];
  onDelete: (m: ChipModel) => void;
  onDegrade: (m: ChipModel) => void;
}) {
  const { t } = useI18n('chat');

  return (
    <div className="flex flex-wrap gap-1.5 px-1" data-testid="mention-chip-tray">
      {mentions.map((m) => {
        const isGrammarError = m.validity === 'unknown-type' || m.validity === 'unknown-key';
        if (isGrammarError) {
          const message =
            m.validity === 'unknown-type'
              ? t('MENTIONS.UNKNOWN_TYPE', { type: m.parts.type })
              : t('MENTIONS.UNKNOWN_KEY', { key: m.parts.key ?? '', type: m.parts.type });
          return (
            <Tooltip key={m.key} content={message}>
              <Chip variant="danger" size="sm" onClose={() => onDelete(m)}>
                <AlertCircle className="w-3 h-3" />
                {serializeLabel(m)}
              </Chip>
            </Tooltip>
          );
        }

        const status = m.resolution?.status;
        if (status === 'resolved' && m.resolution?.status === 'resolved') {
          return (
            <Chip key={m.key} variant="success" size="sm" onClose={() => onDelete(m)}>
              {m.resolution.reference.displayValue}
            </Chip>
          );
        }
        if (status === 'unresolved') {
          return (
            <span key={m.key} className="inline-flex items-center gap-1">
              <Chip variant="warning" size="sm" onClose={() => onDelete(m)}>
                {serializeLabel(m)}
              </Chip>
              <button
                type="button"
                onClick={() => onDegrade(m)}
                className="inline-flex items-center gap-0.5 text-[10px] text-[var(--color-text-secondary)] hover:text-[var(--color-text)] underline"
                aria-label={t('MENTIONS.DEGRADE_TO_TEXT')}
              >
                <TypeIcon className="w-3 h-3" />
                {t('MENTIONS.DEGRADE_TO_TEXT')}
              </button>
            </span>
          );
        }
        // pending / still-resolving
        return (
          <Chip key={m.key} variant="soft" size="sm">
            <Spinner size="sm" className="w-3 h-3 border" />
            {serializeLabel(m)}
          </Chip>
        );
      })}
    </div>
  );
}

/** A compact `type:value` label for an unresolved/error chip. */
function serializeLabel(m: ChipModel): string {
  return m.parts.key
    ? `${m.parts.type}:${m.parts.key}:${m.parts.value}`
    : `${m.parts.type}:${m.parts.value}`;
}
