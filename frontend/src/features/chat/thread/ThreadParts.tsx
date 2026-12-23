/**
 * The message parts of the thread: user bubble, assistant text with no bubble, reasoning
 * line, running shimmer, inline error row and the message actions.
 *
 * The root of every message is a `MessagePrimitive.Root`, which carries
 * `data-message-id`. It is never hidden: when a turn is folded only its steps are.
 */
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import {
  ActionBarPrimitive,
  BranchPickerPrimitive,
  ComposerPrimitive,
  MessagePrimitive,
  useAui,
  useAuiState,
  type DataMessagePartComponent,
  type EmptyMessagePartComponent,
  type ReasoningMessagePartComponent,
  type TextMessagePartComponent,
} from '@assistant-ui/react';
import { Check, ChevronLeft, ChevronRight, Copy, RefreshCw } from 'lucide-react';
import { clsx } from 'clsx';

import { useI18n } from '@/i18n';
import { ML_PART_EVENT, MlPartData } from '../parts/MlPartData';
import { StepList } from '../components/StepList';
import { MarkdownText } from '../runtime/MarkdownText';
import { RETRY_KEY, newRetryToken } from '../runtime/turnController';
import { ToolStep } from './ToolStep';
import { turnQuestionId } from './turns';
import { useTurnFold } from './TurnShell';

export type ThreadDensity = 'comfortable' | 'compact';

export const DensityContext = createContext<ThreadDensity>('comfortable');

/** The `ui_action` data-part renderer, for AssistantMessage (used by name by the thread). */
export const UiActionRendererContext = createContext<DataMessagePartComponent | undefined>(
  undefined
);

/** What a running reply shows while it has nothing readable yet. */
export function ThinkingIndicator() {
  const { t } = useI18n(['chat']);
  return (
    <p className="text-[13px] text-[var(--color-text-secondary)] motion-safe:animate-pulse">
      {t('chat:THINKING', { defaultValue: 'Thinking...' })}
    </p>
  );
}

/** Whole seconds a part ran while this component watched it; null if it never ran here. */
function useWatchedSeconds(running: boolean): number | null {
  const started = useRef<number | null>(null);
  const [seconds, setSeconds] = useState<number | null>(null);
  useEffect(() => {
    if (running) {
      started.current ??= Date.now();
    } else if (started.current !== null) {
      setSeconds(Math.max(1, Math.round((Date.now() - started.current) / 1000)));
      started.current = null;
    }
  }, [running]);
  return seconds;
}

/**
 * The model's reasoning, as "Thought for N s". assistant-ui hides reasoning parts by
 * default; this slot shows them folded, because they are supporting evidence, not the
 * answer. A reply restored from history shows "Thought" with no time: none was recorded.
 */
export const ReasoningPart: ReasoningMessagePartComponent = ({ text, status }) => {
  const { t } = useI18n(['chat']);
  const running = status.type === 'running';
  const seconds = useWatchedSeconds(running);
  if (!text?.trim()) return running ? <ThinkingIndicator /> : null;
  const label = running
    ? t('chat:THINKING', { defaultValue: 'Thinking...' })
    : seconds === null
      ? t('chat:THOUGHT.PLAIN', { defaultValue: 'Thought' })
      : t('chat:THOUGHT.FOR', { seconds, defaultValue: 'Thought for {{seconds}} s' });
  return (
    <details className="my-1 text-[13px]">
      <summary
        className={clsx(
          'w-fit cursor-pointer text-[var(--color-text-secondary)] hover:text-[var(--color-text)]',
          running && 'motion-safe:animate-pulse'
        )}
      >
        {label}
      </summary>
      <div className="mt-1 whitespace-pre-wrap border-l border-[var(--color-border)] pl-3 text-xs leading-relaxed text-[var(--color-text-secondary)]">
        {text}
      </div>
    </details>
  );
};

/** Assistant text; the indicator stands in until the first delta arrives. */
const AssistantText: TextMessagePartComponent = (props) =>
  !props.text.trim() && props.status.type === 'running' ? (
    <ThinkingIndicator />
  ) : (
    <MarkdownText {...props} />
  );

/** A tool call still waiting for its result shows its own running row. */
function endsOnRunningTool(parts: readonly unknown[] | undefined): boolean {
  const last = parts?.[parts.length - 1] as { type?: string; result?: unknown } | undefined;
  return last?.type === 'tool-call' && last.result === undefined;
}

/**
 * Rendered by assistant-ui when the message has no parts, or its last part is not text or
 * reasoning (a finished tool call, a data part): the model is working on its next step.
 */
const EmptyPart: EmptyMessagePartComponent = ({ status }) => {
  const toolRunning = useAuiState((s) => endsOnRunningTool(s.message?.parts));
  if (status.type !== 'running' || toolRunning) return null;
  return <ThinkingIndicator />;
};

export function UserMessage() {
  const density = useContext(DensityContext);
  return (
    <MessagePrimitive.Root className="flex justify-end">
      <div
        className={clsx(
          'rounded-2xl bg-[var(--color-surface-variant)] px-4 py-2.5 text-sm text-[var(--color-text)] whitespace-pre-wrap break-words',
          density === 'compact' ? 'max-w-[92%]' : 'max-w-[85%]'
        )}
      >
        <MessagePrimitive.Parts />
      </div>
    </MessagePrimitive.Root>
  );
}

const ICON_BUTTON =
  'flex h-7 w-7 items-center justify-center rounded-md text-[var(--color-text-tertiary)] hover:bg-[var(--color-surface-variant)] hover:text-[var(--color-text)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-primary)] disabled:opacity-40';

/**
 * Copy, Retry and the branch picker. On the last message of a turn only. A failed reply
 * has its Retry in the error row, so the bar leaves its own out.
 */
function MessageActions({ alwaysVisible, failed }: { alwaysVisible: boolean; failed: boolean }) {
  const { t } = useI18n(['chat']);
  const copied = useAuiState((s) => s.message.isCopied);
  return (
    <div
      className={clsx(
        'flex items-center gap-0.5 motion-safe:transition-opacity',
        !alwaysVisible &&
          'opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 focus-within:opacity-100'
      )}
    >
      <ActionBarPrimitive.Root className="flex items-center gap-0.5">
        <ActionBarPrimitive.Copy
          className={ICON_BUTTON}
          aria-label={t('chat:MESSAGES.COPY', { defaultValue: 'Copy' })}
        >
          {copied ? (
            <Check aria-hidden="true" className="h-3.5 w-3.5" />
          ) : (
            <Copy aria-hidden="true" className="h-3.5 w-3.5" />
          )}
        </ActionBarPrimitive.Copy>
        {failed ? null : (
          <RetryButton className={ICON_BUTTON}>
            <RefreshCw aria-hidden="true" className="h-3.5 w-3.5" />
          </RetryButton>
        )}
      </ActionBarPrimitive.Root>
      <BranchPickerPrimitive.Root hideWhenSingleBranch className="flex items-center text-xs">
        <BranchPickerPrimitive.Previous
          className={ICON_BUTTON}
          aria-label={t('chat:BRANCH.PREVIOUS', { defaultValue: 'Previous version' })}
        >
          <ChevronLeft aria-hidden="true" className="h-3.5 w-3.5" />
        </BranchPickerPrimitive.Previous>
        <span className="text-[var(--color-text-tertiary)]">
          <BranchPickerPrimitive.Number /> / <BranchPickerPrimitive.Count />
        </span>
        <BranchPickerPrimitive.Next
          className={ICON_BUTTON}
          aria-label={t('chat:BRANCH.NEXT', { defaultValue: 'Next version' })}
        >
          <ChevronRight aria-hidden="true" className="h-3.5 w-3.5" />
        </BranchPickerPrimitive.Next>
      </BranchPickerPrimitive.Root>
    </div>
  );
}

/**
 * Retry: answer the turn's question again, as a new branch under it. A turn with tool steps
 * is several messages, and the library's own Reload restarts only after the last one's parent
 * (a tool step), which sent a run ending on a tool result. This restarts from the question,
 * and marks the run as a Retry (`RETRY_KEY`) so it starts as a continuation, not a new copy
 * of the question.
 */
function RetryButton({ className, children }: { className: string; children: ReactNode }) {
  const { t } = useI18n(['chat']);
  const aui = useAui();
  const disabled = useAuiState(
    (s) => s.thread.isRunning || s.thread.isDisabled || !s.thread.capabilities.reload
  );
  const retry = () => {
    const parentId = turnQuestionId(aui.thread().getState().messages, aui.message().getState().id);
    if (!parentId) return;
    void aui
      .thread()
      .startRun({ parentId, runConfig: { custom: { [RETRY_KEY]: newRetryToken() } } });
  };
  return (
    <button
      type="button"
      className={className}
      disabled={disabled}
      onClick={retry}
      aria-label={t('chat:MESSAGES.RETRY', { defaultValue: 'Retry' })}
    >
      {children}
    </button>
  );
}

/** The failed run's own row, under its message, with Retry. */
function ErrorRow() {
  const { t } = useI18n(['chat']);
  const failed = useAuiState(
    (s) => s.message.status?.type === 'incomplete' && s.message.status.reason === 'error'
  );
  const running = useAuiState((s) => s.thread.isRunning);
  const error = useAuiState((s) => {
    const status = s.message.status as { type?: string; reason?: string; error?: unknown };
    if (status?.type !== 'incomplete' || status.reason !== 'error') return '';
    return status.error instanceof Error ? status.error.message : String(status.error ?? '');
  });
  if (!failed || running) return null;
  return (
    <div
      role="alert"
      className="mt-1 flex flex-wrap items-center gap-2 rounded-md border border-[var(--color-danger)]/40 bg-[var(--color-danger)]/5 px-3 py-2 text-[13px] text-[var(--color-text)]"
    >
      <span>
        {t('chat:RUN.FAILED', { defaultValue: "The answer couldn't finish." })}
        {error ? ` (${error})` : ''}
      </span>
      <RetryButton className="ml-auto inline-flex items-center gap-1 rounded px-2 py-0.5 text-[var(--color-primary)] hover:underline">
        <RefreshCw aria-hidden="true" className="h-3 w-3" />
        {t('chat:MESSAGES.RETRY', { defaultValue: 'Retry' })}
      </RetryButton>
    </div>
  );
}

export function AssistantMessage() {
  const uiActionRenderer = useContext(UiActionRendererContext);
  const { lastIndex } = useTurnFold();
  const isLastOfTurn = useAuiState((s) => s.message.index === lastIndex);
  const isLastInThread = useAuiState((s) => s.message.isLast);
  const running = useAuiState((s) => s.message.status?.type === 'running');
  const failed = useAuiState(
    (s) => s.message.status?.type === 'incomplete' && s.message.status.reason === 'error'
  );
  return (
    <MessagePrimitive.Root className="group flex flex-col">
      <div className="text-sm text-[var(--color-text)]">
        <MessagePrimitive.Parts
          components={{
            Text: AssistantText,
            Reasoning: ReasoningPart,
            Empty: EmptyPart,
            tools: { Fallback: ToolStep },
            // Consecutive tool calls are the body of the turn's fold.
            ToolGroup: StepList,
            data: {
              by_name: {
                [ML_PART_EVENT]: MlPartData,
                ...(uiActionRenderer ? { ui_action: uiActionRenderer } : {}),
              },
            },
          }}
        />
      </div>
      {isLastOfTurn ? (
        <>
          <ErrorRow />
          {!running ? (
            <div className="mt-1">
              <MessageActions alwaysVisible={isLastInThread} failed={failed} />
            </div>
          ) : null}
        </>
      ) : null}
    </MessagePrimitive.Root>
  );
}

export function EditComposer() {
  const { t } = useI18n(['chat']);
  return (
    <ComposerPrimitive.Root className="flex w-full flex-col gap-2 rounded-2xl border border-[var(--color-primary)] bg-[var(--color-surface)] p-2">
      <ComposerPrimitive.Input
        className="resize-none bg-transparent text-sm text-[var(--color-text)] outline-none"
        aria-label={t('chat:MESSAGE.EDIT', { defaultValue: 'Edit message' })}
      />
      <div className="flex justify-end gap-2">
        <ComposerPrimitive.Cancel className="rounded px-3 py-1 text-xs text-[var(--color-text-secondary)]">
          {t('chat:ACTIONS.CANCEL', { defaultValue: 'Cancel' })}
        </ComposerPrimitive.Cancel>
        <ComposerPrimitive.Send className="rounded bg-[var(--color-primary)] px-3 py-1 text-xs text-[var(--color-text-on-primary,#fff)]">
          {t('chat:ACTIONS.SEND', { defaultValue: 'Send' })}
        </ComposerPrimitive.Send>
      </div>
    </ComposerPrimitive.Root>
  );
}
