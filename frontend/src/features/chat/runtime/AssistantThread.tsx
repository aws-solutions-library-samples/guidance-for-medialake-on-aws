/**
 * AssistantThread — the chat thread rebuilt on assistant-ui headless primitives,
 * styled 1:1 with Media Lake design tokens.
 *
 * Replaces the hand-rolled message list / composer / typing indicator in
 * ChatPanel. Behavior (streaming, branching, edit/regenerate, auto-scroll,
 * cancellation) comes from the primitives + the AG-UI runtime; look-and-feel is
 * ours. Tool calls render as themed cards; assistant text renders through the
 * existing MarkdownMessage; UI actions arrive as `ui_action` data parts (wired
 * in AssistantActionRenderers).
 */
import type { ReactNode } from 'react';
import { MlPartData, ML_PART_EVENT } from '../parts/MlPartData';
import { RunStatusNotice } from '../components/RunStatusNotice';
import { StepList } from '../components/StepList';
import { DelegationStep } from '../components/DelegationStep';
import { isDelegationTool } from '../utils/steps';
import { createContext, useContext, useMemo } from 'react';
import { Bot, User, Send, Square, Copy, RefreshCw } from 'lucide-react';
import {
  useAuiState,
  ThreadPrimitive,
  MessagePrimitive,
  ComposerPrimitive,
  ActionBarPrimitive,
  BranchPickerPrimitive,
  type ToolCallMessagePartComponent,
  type ReasoningMessagePartComponent,
  type DataMessagePartComponent,
  type EmptyMessagePartComponent,
  type TextMessagePartComponent,
} from '@assistant-ui/react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Spinner } from '@/shared/components/ui/primitives';
import { MarkdownText } from './MarkdownText';
import { ToolConfirmCard } from './ToolConfirmCard';
import { usePendingConfirm } from './toolConfirm';
import { ToolApprovalCard } from './ToolApprovalCard';
import { ChatAssetCard, assetIdsIn } from './ChatAssetCard';
import {
  GeneratedMediaIndexContext,
  generatedMediaSignature,
  indexGeneratedMedia,
  parseSignature,
} from '../parts/generatedMediaIndex';
import { toolLabel } from '../utils/toolLabel';
import { skillStepLabel } from '../utils/skillSteps';
import { GraphResultView, graphResultFrom } from '@/features/search/graph';

const avatarBase = 'w-8 h-8 rounded-full flex items-center justify-center flex-shrink-0';

// Context carrying the `ui_action` data-part renderer so AssistantMessage (used
// by name by ThreadPrimitive.Messages) can build its Parts `data` config without
// prop drilling or module-level reassignment.
const UiActionRendererContext = createContext<DataMessagePartComponent | undefined>(undefined);

/** Assistant avatar (bot glyph on surface-variant), matching the legacy bubble. */
function AssistantAvatar() {
  return (
    <div className={clsx(avatarBase, 'bg-[var(--color-surface-variant)]')}>
      <Bot className="w-4 h-4 text-[var(--color-text-secondary)]" />
    </div>
  );
}

function UserAvatar() {
  return (
    <div className={clsx(avatarBase, 'bg-[var(--color-primary)]')}>
      <User className="w-4 h-4 text-[var(--color-text-on-primary,#fff)]" />
    </div>
  );
}

/** Compact JSON for a tool's args/result panel; never throws on odd values. */
function formatToolPayload(value: unknown): string {
  if (value === undefined || value === null) return '';
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

/**
 * Fallback renderer for tool calls without a dedicated card.
 *
 * Shows the name, the arguments AND the result, because "which tool ran with
 * what arguments and what came back" is what makes a multi-step answer
 * checkable rather than a black box — the difference between the agent having
 * calculated a number and having guessed it. Errors are called out explicitly,
 * and the payloads collapse so a long result doesn't bury the answer.
 */
const ToolFallback: ToolCallMessagePartComponent = (props) => {
  const { toolName, args, argsText, result, isError, status, approval } = props;
  const { t } = useI18n(['chat']);
  // Every hook runs before the approval branch below can return. They used to sit
  // after it, so the hook COUNT changed the moment a gated call was resolved — the
  // approval card renders one hook, the tool card four — which is exactly the
  // condition React throws "rendered more hooks than during the previous render"
  // on. The payloads are cheap to read and unused on the approval path.
  //
  // Read once per render from whatever the tool carried — args name the asset for
  // invoke_model/get_asset/update_asset_details, results carry them for search_assets.
  const assetIds = useMemo(() => assetIdsIn(args, argsText, result), [args, argsText, result]);
  // A graph search answers with places and moments, not a grid of every asset it touched.
  const graphResult = useMemo(
    () => (toolName.endsWith('search_graph') ? graphResultFrom(result) : null),
    [toolName, result]
  );
  const pendingConfirm = usePendingConfirm(props.toolCallId);
  // A gated call is an approval decision, not a progress report: render the card so
  // the user sees the real arguments and can resolve it. Once resolved the normal
  // tool card takes over and shows the result.
  if (approval && approval.approved === undefined && !approval.resolution) {
    return <ToolApprovalCard {...props} />;
  }
  // A browser-run tool waiting for the user's go-ahead (save, deploy, run).
  if (pendingConfirm) return <ToolConfirmCard toolCallId={props.toolCallId} />;
  const running = status.type === 'running' || status.type === 'requires-action';
  if (isDelegationTool(toolName)) {
    return <DelegationStep toolName={toolName} args={args} result={result} running={running} />;
  }
  const resultText = formatToolPayload(result);
  return (
    <div
      className={clsx(
        'my-2 rounded-lg border px-3 py-2 text-xs',
        isError
          ? 'border-[var(--color-danger)]/40 bg-[var(--color-danger)]/5'
          : 'border-[var(--color-border)] bg-[var(--color-surface-variant)]/40'
      )}
    >
      <div className="flex items-center gap-2 font-medium text-[var(--color-text-secondary)]">
        <span
          className={clsx(
            'inline-block w-1.5 h-1.5 rounded-full',
            running
              ? 'bg-[var(--color-primary)] animate-pulse'
              : isError
                ? 'bg-[var(--color-danger)]'
                : 'bg-[var(--color-text-tertiary)]'
          )}
        />
        <span title={toolName}>
          {skillStepLabel(toolName, args as Record<string, unknown> | undefined, t) ??
            toolLabel(toolName)}
        </span>
        {running ? ` — ${t('chat:TOOLS.RUNNING', { defaultValue: 'running…' })}` : ''}
        {isError ? ` — ${t('chat:TOOLS.FAILED', { defaultValue: 'failed' })}` : ''}
      </div>
      {argsText ? (
        <details className="mt-1.5">
          <summary className="cursor-pointer text-[10px] uppercase tracking-wide text-[var(--color-text-tertiary)]">
            {t('chat:TOOLS.ARGUMENTS', { defaultValue: 'Arguments' })}
          </summary>
          <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words text-[10px] text-[var(--color-text-tertiary)]">
            {argsText}
          </pre>
        </details>
      ) : null}
      {resultText ? (
        <details className="mt-1.5">
          <summary className="cursor-pointer text-[10px] uppercase tracking-wide text-[var(--color-text-tertiary)]">
            {isError
              ? t('chat:TOOLS.ERROR', { defaultValue: 'Error' })
              : t('chat:TOOLS.RESULT', { defaultValue: 'Result' })}
          </summary>
          <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words text-[10px] text-[var(--color-text-tertiary)]">
            {resultText}
          </pre>
        </details>
      ) : null}
      {/* Any asset this tool touched, as the same card the rest of the app uses.
          Below the disclosures because the card is the answer and the JSON is the
          evidence — and only once the call has finished, so a card does not appear
          against arguments that are still streaming. */}
      {!running && graphResult ? <GraphResultView result={graphResult} className="mt-2" /> : null}
      {!running && !graphResult && assetIds.length > 0 ? (
        <div className="mt-2 flex flex-col gap-2">
          {assetIds.map((id) => (
            <ChatAssetCard key={id} assetId={id} />
          ))}
        </div>
      ) : null}
      {/* Generated output is not read from here: it arrives as media.generated
          parts the runtime typed from this call. */}
    </div>
  );
};

/**
 * Renders the model's reasoning. assistant-ui hides reasoning parts by default,
 * so requesting `showThinking` on the runtime was not enough to surface them —
 * without this slot the thinking was streamed and then discarded. Collapsed by
 * default: it is supporting evidence for the answer, not the answer.
 */
const ReasoningPart: ReasoningMessagePartComponent = ({ text, status }) => {
  const { t } = useI18n(['chat']);
  if (!text?.trim()) return status.type === 'running' ? <ThinkingIndicator /> : null;
  return (
    <details className="my-2 rounded-lg border border-dashed border-[var(--color-border)] px-3 py-2">
      <summary className="cursor-pointer text-[10px] uppercase tracking-wide text-[var(--color-text-tertiary)]">
        {t('chat:TOOLS.REASONING', { defaultValue: 'Reasoning' })}
      </summary>
      <div className="mt-1 whitespace-pre-wrap text-[11px] leading-relaxed text-[var(--color-text-secondary)]">
        {text}
      </div>
    </details>
  );
};

/**
 * What a running reply shows while it has nothing readable yet. The AG-UI
 * runtime adds the assistant message empty at RUN_STARTED, and a text or
 * reasoning start adds a part before its first delta, so without this the
 * bubble sat blank for as long as the agent thought or ran tools.
 */
function ThinkingIndicator() {
  const { t } = useI18n(['chat']);
  const label = t('chat:THINKING', { defaultValue: 'Thinking...' });
  return (
    <div className="flex items-center gap-2 text-xs text-[var(--color-text-secondary)]">
      <Spinner size="sm" label={label} />
      <span aria-hidden="true">{label}</span>
    </div>
  );
}

/** Assistant text; the indicator stands in until the first delta arrives. */
const AssistantText: TextMessagePartComponent = (props) =>
  !props.text.trim() && props.status.type === 'running' ? (
    <ThinkingIndicator />
  ) : (
    <MarkdownText {...props} />
  );

/** A tool call still waiting for its result shows its own running card. */
function endsOnRunningTool(parts: readonly unknown[] | undefined): boolean {
  const last = parts?.[parts.length - 1] as { type?: string; result?: unknown } | undefined;
  return last?.type === 'tool-call' && last.result === undefined;
}

/**
 * Rendered by assistant-ui when the message has no parts, or its last part is
 * not text or reasoning (a finished tool call, a data part): the model is
 * working on its next step.
 */
const EmptyPart: EmptyMessagePartComponent = ({ status }) => {
  const toolRunning = useAuiState((s) => endsOnRunningTool(s.message?.parts));
  if (status.type !== 'running' || toolRunning) return null;
  return <ThinkingIndicator />;
};

function UserMessage() {
  return (
    <MessagePrimitive.Root className="flex justify-end gap-2.5">
      <div className="flex flex-col items-end max-w-[80%]">
        <div className="rounded-2xl rounded-tr-sm bg-[var(--color-primary)] px-4 py-2.5 text-sm text-[var(--color-text-on-primary,#fff)] whitespace-pre-wrap">
          <MessagePrimitive.Parts />
        </div>
      </div>
      <UserAvatar />
    </MessagePrimitive.Root>
  );
}

function AssistantMessage() {
  const uiActionRenderer = useContext(UiActionRendererContext);
  return (
    <MessagePrimitive.Root className="flex gap-2.5">
      <AssistantAvatar />
      <div className="flex flex-col items-start max-w-[80%] gap-1">
        <div className="surface-backdrop rounded-2xl rounded-tl-sm border border-[var(--color-border)] px-4 py-2.5 text-sm text-[var(--color-text)]">
          <MessagePrimitive.Parts
            components={{
              Text: AssistantText,
              Reasoning: ReasoningPart,
              Empty: EmptyPart,
              tools: { Fallback: ToolFallback },
              // Consecutive tool calls are one collapsible step list.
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
        <div className="flex items-center gap-1 opacity-0 transition-opacity group-hover:opacity-100">
          <BranchPickerPrimitive.Root className="flex items-center gap-0.5 text-[10px] text-[var(--color-text-tertiary)]">
            <BranchPickerPrimitive.Previous className="px-1 hover:text-[var(--color-primary)]">
              ‹
            </BranchPickerPrimitive.Previous>
            <BranchPickerPrimitive.Number /> / <BranchPickerPrimitive.Count />
            <BranchPickerPrimitive.Next className="px-1 hover:text-[var(--color-primary)]">
              ›
            </BranchPickerPrimitive.Next>
          </BranchPickerPrimitive.Root>
          <ActionBarPrimitive.Root className="flex items-center gap-0.5">
            <ActionBarPrimitive.Copy className="p-1 rounded text-[var(--color-text-tertiary)] hover:text-[var(--color-primary)]">
              <Copy className="w-3 h-3" />
            </ActionBarPrimitive.Copy>
            <ActionBarPrimitive.Reload className="p-1 rounded text-[var(--color-text-tertiary)] hover:text-[var(--color-primary)]">
              <RefreshCw className="w-3 h-3" />
            </ActionBarPrimitive.Reload>
          </ActionBarPrimitive.Root>
        </div>
      </div>
    </MessagePrimitive.Root>
  );
}

function EditComposer() {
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

function Composer({ blockedReason }: { blockedReason?: string }) {
  const { t } = useI18n(['chat']);
  const blocked = Boolean(blockedReason);
  return (
    <ComposerPrimitive.Root className="flex items-end gap-2 rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-2">
      <ComposerPrimitive.Input
        rows={1}
        autoFocus={!blocked}
        disabled={blocked}
        placeholder={t('chat:MESSAGE.PLACEHOLDER', {
          defaultValue: 'Type a message, or @ to mention…',
        })}
        className="max-h-40 flex-1 resize-none bg-transparent px-2 py-1.5 text-sm text-[var(--color-text)] outline-none placeholder:text-[var(--color-text-tertiary)]"
      />
      <ThreadPrimitive.If running={false}>
        <ComposerPrimitive.Send
          className="flex h-9 w-9 items-center justify-center rounded-full bg-[var(--color-primary)] text-[var(--color-text-on-primary,#fff)] disabled:opacity-40"
          aria-label={t('chat:ACTIONS.SEND_MESSAGE', { defaultValue: 'Send message' })}
          disabled={blocked}
        >
          <Send className="h-4 w-4" />
        </ComposerPrimitive.Send>
      </ThreadPrimitive.If>
      <ThreadPrimitive.If running>
        <ComposerPrimitive.Cancel
          className="flex h-9 w-9 items-center justify-center rounded-full border border-[var(--color-danger)] text-[var(--color-danger)]"
          aria-label={t('chat:ACTIONS.STOP', { defaultValue: 'Stop' })}
        >
          <Square className="h-3.5 w-3.5" />
        </ComposerPrimitive.Cancel>
      </ThreadPrimitive.If>
    </ComposerPrimitive.Root>
  );
}

/**
 * Which media.generated part shows each output, across the whole thread.
 * Selected as a string so the selector returns an equal value for an equal state.
 */
function GeneratedMediaIndexProvider({ children }: { children: ReactNode }) {
  const signature = useAuiState((s) => generatedMediaSignature(s.thread.messages));
  const index = useMemo(() => indexGeneratedMedia(parseSignature(signature)), [signature]);
  return (
    <GeneratedMediaIndexContext.Provider value={index}>
      {children}
    </GeneratedMediaIndexContext.Provider>
  );
}

export function AssistantThread({
  uiActionRenderer,
  composerToolbar,
  composerBlockedReason,
}: {
  uiActionRenderer?: DataMessagePartComponent;
  /** Controls under the composer: the model chip. */
  composerToolbar?: ReactNode;
  /** Set when no model is allowed; the composer is disabled with this note. */
  composerBlockedReason?: string;
}) {
  const { t } = useI18n(['chat']);
  return (
    <UiActionRendererContext.Provider value={uiActionRenderer}>
      <ThreadPrimitive.Root className="flex h-full flex-col">
        <ThreadPrimitive.Viewport className="flex-1 space-y-4 overflow-y-auto p-4">
          <ThreadPrimitive.Empty>
            <div className="flex h-full flex-col items-center justify-center text-center text-sm text-[var(--color-text-secondary)]">
              <Bot className="mb-2 h-8 w-8 text-[var(--color-text-tertiary)]" />
              <p>
                {t('chat:MESSAGES.WELCOME_HINT', {
                  defaultValue: 'How can I help with your media today?',
                })}
              </p>
            </div>
          </ThreadPrimitive.Empty>

          <GeneratedMediaIndexProvider>
            <ThreadPrimitive.Messages
              components={{
                UserMessage,
                AssistantMessage,
                EditComposer,
              }}
            />
          </GeneratedMediaIndexProvider>
        </ThreadPrimitive.Viewport>

        <div className="border-t border-[var(--color-border)] p-3">
          <RunStatusNotice />
          {composerBlockedReason ? (
            <p role="status" className="mb-2 text-xs text-[var(--color-text-secondary)]">
              {composerBlockedReason}
            </p>
          ) : null}
          <Composer blockedReason={composerBlockedReason} />
          {composerToolbar && <div className="mt-1 flex items-center gap-2">{composerToolbar}</div>}
        </div>
      </ThreadPrimitive.Root>
    </UiActionRendererContext.Provider>
  );
}
