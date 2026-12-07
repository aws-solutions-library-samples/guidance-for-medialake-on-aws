/**
 * PromptProvenancePanel — "which prompt produced this value, and what did it say?"
 *
 * Opened from a namespace card's provenance line. The card can only ever be a
 * line: prompt, version, model. This is where the rest lives — the alias that was
 * bound, the enforcement mode, what the call cost in tokens and milliseconds, the
 * run and node that made it, and above all the prompt TEXT.
 *
 * TWO VIEWS, AND WHY BOTH EXIST
 * - **As sent** (default) is the snapshot the Models Service stored at invocation
 *   time. It is the only view that answers what actually ran, because slots are
 *   filled from the asset at run time and an alias moves. It can be absent: raw
 *   execution records are kept 90 days, and a value written before invocation ids
 *   were recorded has no exact record to fetch.
 * - **Recompiled** renders what that version compiles to right now. Always
 *   available, and deliberately labelled as a different thing — without the run's
 *   slot values it is the prompt's shape, not its history. It is the fallback when
 *   the record has expired, and the comparison when someone is working out whether
 *   a bad output came from the prompt or from what was fed into it.
 */

import { useState } from 'react';
import { clsx } from 'clsx';
import { Link } from '@tanstack/react-router';
import { ExternalLink, RefreshCw } from 'lucide-react';
import { useI18n } from '@/i18n';
import { SlidePanel } from '@/shared/components/SlidePanel';
import { Spinner } from '@/shared/components/ui/primitives';
import {
  usePromptNameHistory,
  usePromptExecution,
  usePromptExecutionsForRun,
  useRecompilePrompt,
  type CompiledPromptMessage,
  type CompiledPromptPart,
  type CompiledPromptSnapshot,
  type PromptExecution,
  type SentSegmentDefinition,
} from '../api/provenance';
import { formatDateTime } from '@/features/asset-detail/utils/metadata-formatters';

export interface PromptProvenancePanelProps {
  isOpen: boolean;
  onClose: () => void;
  /** The prompt whose invocation this explains — id or slug. */
  promptRef?: string;
  /**
   * The invocation to show, when the caller knows it. The exact answer; without
   * it the panel falls back to the run below.
   */
  invocationId?: string;
  /**
   * The producing pipeline run. The fallback path: a metadata version always
   * records its execution, so the run's invocations can be found even when no
   * invocation id was recorded on the value.
   */
  pipelineExecutionId?: string;
  /**
   * Attribution the caller already holds. Rendered before the execution record
   * arrives (and instead of it, when the record has expired), so the panel is
   * never blank while it fetches.
   */
  attribution?: PromptInvocationAttribution;
  /**
   * An execution the caller has in hand — the prompt page's log lists them, so
   * making it refetch a row it just rendered would be pure ceremony. Supplying
   * this skips both lookups.
   */
  execution?: PromptExecution;
  /** Panel subtitle: the namespace, the node, whatever names the context. */
  subtitle?: string;
}

/**
 * Prompt/model attribution, in the shape both callers can produce.
 *
 * Deliberately NOT a provenance stamp or one of its contributions. One caller's
 * storage shape must not become the interface for every other — the prompt page
 * holds executions, not metadata versions, and would have had to fake a stamp to
 * open this. A caller with a stamp projects ONE contribution onto this shape
 * (`GenerationSource` does), carrying the names as they were when written.
 */
export interface PromptInvocationAttribution {
  promptVersion?: number | string;
  promptAlias?: string;
  providerId?: string;
  modelId?: string;
  enforcementMode?: string;
  /** The prompt's display name when the value was written (provenance snapshot). */
  promptNameAtWrite?: string;
  /** The model's display name when the value was written (provenance snapshot). */
  modelNameAtWrite?: string;
}

/** A labelled fact. Renders nothing when there is no value — no empty rows. */
function Fact({ label, children }: { label: string; children?: React.ReactNode }) {
  if (children === undefined || children === null || children === '') return null;
  return (
    <div className="flex items-baseline justify-between gap-3 py-1">
      <span className="text-[11px] uppercase tracking-wide text-text-tertiary">{label}</span>
      <span className="min-w-0 text-right text-[12px] text-text">{children}</span>
    </div>
  );
}

/** One field of a sent segment definition: name, type, instruction, vocabulary. */
function describeField(spec: unknown): { type: string; description: string; values: string[] } {
  const record = spec && typeof spec === 'object' ? (spec as Record<string, unknown>) : {};
  const items = record.items as Record<string, unknown> | undefined;
  const type =
    record.type === 'array' && typeof items?.type === 'string'
      ? `array of ${items.type}`
      : String(record.type ?? 'string');
  return {
    type,
    description: typeof record.description === 'string' ? record.description : '',
    values: Array.isArray(record.enum) ? record.enum.map(String) : [],
  };
}

/**
 * The segment definitions a Pegasus segmentation request actually carried.
 *
 * Under `segment_definition_array` these are the whole request — each definition's
 * prompt and its fields' instructions and vocabularies — and the rendered messages are
 * not sent. Showing only the messages read as a one-line prompt.
 */
function SentSegmentDefinitions({ definitions }: { definitions: SentSegmentDefinition[] }) {
  const { t } = useI18n(['prompts']);
  return (
    <div className="flex flex-col gap-2" data-testid="sent-segment-definitions">
      {definitions.map((definition) => (
        <div
          key={definition.name}
          className="rounded-lg border border-border bg-surface-variant p-2"
        >
          <p className="mb-1 text-[10px] font-bold uppercase tracking-wide text-text-secondary">
            {t('PROMPT_PROVENANCE.SEGMENT_DEFINITION', { name: definition.name })}
          </p>
          {definition.prompt ? (
            <pre className="mb-2 whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-text">
              {definition.prompt}
            </pre>
          ) : null}
          <dl className="flex flex-col gap-1.5">
            {Object.entries(definition.fields ?? {}).map(([name, spec]) => {
              const field = describeField(spec);
              return (
                <div key={name}>
                  <dt className="font-mono text-[11px] font-semibold text-text">
                    {name} <span className="font-normal text-text-tertiary">({field.type})</span>
                  </dt>
                  {field.description ? (
                    <dd className="whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-text-secondary">
                      {field.description}
                    </dd>
                  ) : null}
                  {field.values.length > 0 ? (
                    <dd className="font-mono text-[10px] text-text-tertiary">
                      {t('PROMPT_PROVENANCE.ONE_OF', { values: field.values.join(', ') })}
                    </dd>
                  ) : null}
                </div>
              );
            })}
          </dl>
        </div>
      ))}
    </div>
  );
}

/** The rendered messages, one block per role. */
function CompiledMessages({ messages }: { messages: CompiledPromptMessage[] }) {
  const { t } = useI18n(['prompts']);
  if (!messages.length) {
    return <p className="text-[12px] text-text-tertiary">{t('PROMPT_PROVENANCE.NO_MESSAGES')}</p>;
  }
  return (
    <div className="flex flex-col gap-2" data-testid="compiled-messages">
      {messages.map((message, index) => (
        <div
          key={`${message.role}-${index}`}
          className="rounded-lg border border-border bg-surface-variant p-2"
        >
          <p className="mb-1 text-[10px] font-bold uppercase tracking-wide text-text-secondary">
            {/* A segment with role 'none' is the prompt's own task text, not a chat turn;
                its raw role read as "NONE". */}
            {message.role === 'none' ? t('PROMPT_PROVENANCE.ROLE_NONE') : message.role}
          </p>
          {message.parts.map((part: CompiledPromptPart, partIndex: number) => (
            <div key={partIndex} className="mb-1 last:mb-0">
              {part.text !== undefined && (
                // Preserve the prompt's own line breaks and indentation: a prompt
                // reflowed into a paragraph is a different prompt to read.
                <pre className="whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-text">
                  {part.text}
                </pre>
              )}
              {part.mediaUrl && (
                <p className="break-all font-mono text-[10px] text-text-tertiary">
                  {part.mediaType ? `${part.mediaType}: ` : ''}
                  {part.mediaUrl}
                </p>
              )}
              {part.text === undefined && !part.mediaUrl && (
                <p className="font-mono text-[10px] text-text-tertiary">{part.type}</p>
              )}
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

export function PromptProvenancePanel({
  isOpen,
  onClose,
  promptRef,
  invocationId,
  pipelineExecutionId,
  attribution,
  execution: providedExecution,
  subtitle,
}: PromptProvenancePanelProps) {
  const { t } = useI18n(['prompts']);
  const [showRecompiled, setShowRecompiled] = useState(false);

  // Resolution order: what the caller handed us, then the exact invocation, then
  // the run's invocations. Each lookup is skipped once an earlier one can answer.
  const needsLookup = !providedExecution;
  const byId = usePromptExecution(
    needsLookup ? promptRef : undefined,
    needsLookup ? invocationId : undefined
  );
  const byRun = usePromptExecutionsForRun(
    needsLookup && !invocationId ? promptRef : undefined,
    needsLookup && !invocationId ? pipelineExecutionId : undefined
  );
  const execution: PromptExecution | undefined =
    providedExecution ?? byId.data ?? byRun.data?.items?.[0];
  const loading = byId.isLoading || byRun.isLoading;

  const recompile = useRecompilePrompt(promptRef);
  const recompiled = recompile.data;
  // The recompiled version's segment definitions, when it is a segmentation prompt:
  // the same request the as-sent view shows, rebuilt from the version.
  const recompiledContract = recompiled?.outputContract as
    | { enforcementMode?: string; segmentDefinitions?: SentSegmentDefinition[] }
    | null
    | undefined;
  const recompiledDefinitions =
    recompiledContract?.enforcementMode === 'segment_definition_array'
      ? (recompiledContract.segmentDefinitions ?? [])
      : [];

  const asSent: CompiledPromptSnapshot | undefined = execution?.compiledPrompt;
  const version = attribution?.promptVersion ?? execution?.promptVersion;

  const onToggleRecompiled = () => {
    const next = !showRecompiled;
    setShowRecompiled(next);
    if (next && !recompile.data && !recompile.isPending) {
      // Placeholders for the slots the run filled. Without them a version with a
      // required slot cannot compile at all (PROMPTS-007 names the first one), so
      // the reader would get an error where the prompt's shape was the point. The
      // values are deliberately conspicuous — this view never claims to reproduce
      // what the run actually passed, and a «slot» in the text says so on sight.
      const slots = Object.fromEntries(
        (execution?.promptSlotNames ?? []).map((name) => [name, `«${name}»`])
      );
      recompile.mutate({
        version: typeof version === 'string' ? Number(version) : version,
        slots,
      });
    }
  };

  return (
    <SlidePanel
      isOpen={isOpen}
      onClose={onClose}
      title={t('PROMPT_PROVENANCE.TITLE')}
      subtitle={subtitle}
      ariaLabel={t('PROMPT_PROVENANCE.TITLE')}
      initialWidth={520}
      maxWidth={760}
    >
      <div className="flex flex-col gap-4 p-4">
        {/* Identity — the prompt, linked, at the version that ran. */}
        <section>
          <h4 className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-text-secondary">
            {t('PROMPT_PROVENANCE.PROMPT')}
          </h4>
          {promptRef ? (
            <Link
              to="/workflows/prompts/$promptId"
              params={{ promptId: promptRef }}
              className="inline-flex items-center gap-1 font-mono text-[13px] text-primary underline-offset-2 hover:underline"
              data-testid="prompt-provenance-link"
            >
              {promptRef}
              <ExternalLink aria-hidden className="h-3 w-3" />
            </Link>
          ) : (
            <p className="text-[12px] text-text-tertiary">{t('PROMPT_PROVENANCE.NO_PROMPT')}</p>
          )}
          <div className="mt-2 border-t border-border pt-1">
            <Fact label={t('PROMPT_PROVENANCE.NAME_AT_WRITE')}>
              {attribution?.promptNameAtWrite?.trim() || undefined}
            </Fact>
            <Fact label={t('PROMPT_PROVENANCE.VERSION')}>
              {version !== undefined ? `v${version}` : undefined}
            </Fact>
            <Fact label={t('PROMPT_PROVENANCE.ALIAS')}>
              {attribution?.promptAlias ?? execution?.alias}
            </Fact>
            <Fact label={t('PROMPT_PROVENANCE.MODEL')}>
              <span className="break-all font-mono text-[11px]">
                {attribution?.modelNameAtWrite?.trim()
                  ? `${attribution.modelNameAtWrite} (${attribution?.modelId ?? execution?.modelId ?? ''})`
                  : (attribution?.modelId ?? execution?.modelId)}
              </span>
            </Fact>
            <Fact label={t('PROMPT_PROVENANCE.PROVIDER')}>
              {attribution?.providerId ?? execution?.modelProvider}
            </Fact>
            <Fact label={t('PROMPT_PROVENANCE.ENFORCEMENT')}>
              {attribution?.enforcementMode ?? execution?.enforcementMode}
            </Fact>
          </div>
        </section>

        {/* Name history — on demand, so an old nameAtWrite can be read against today's name. */}
        {promptRef && <PromptNameHistory promptRef={promptRef} />}

        {/* The invocation: cost and timing, plus where it ran. */}
        {execution && (
          <section data-testid="prompt-provenance-invocation">
            <h4 className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-text-secondary">
              {t('PROMPT_PROVENANCE.INVOCATION')}
            </h4>
            <div className="border-t border-border pt-1">
              <Fact label={t('PROMPT_PROVENANCE.EXECUTED_AT')}>
                {execution.executedAt ? formatDateTime(execution.executedAt) : undefined}
              </Fact>
              <Fact label={t('PROMPT_PROVENANCE.TOKENS')}>
                {execution.usage?.totalTokens !== undefined
                  ? t('PROMPT_PROVENANCE.TOKEN_BREAKDOWN', {
                      total: execution.usage.totalTokens,
                      input: execution.usage.promptTokens ?? 0,
                      output: execution.usage.completionTokens ?? 0,
                    })
                  : undefined}
              </Fact>
              <Fact label={t('PROMPT_PROVENANCE.LATENCY')}>
                {execution.latencyMs !== undefined ? `${execution.latencyMs} ms` : undefined}
              </Fact>
              <Fact label={t('PROMPT_PROVENANCE.NODE')}>{execution.nodeId}</Fact>
              <Fact label={t('PROMPT_PROVENANCE.STATUS')}>{execution.status}</Fact>
              <Fact label={t('PROMPT_PROVENANCE.SLOTS')}>
                {execution.promptSlotNames?.length
                  ? execution.promptSlotNames.join(', ')
                  : undefined}
              </Fact>
              {/* Named, never valued — the point of the redaction policy. */}
              <Fact label={t('PROMPT_PROVENANCE.REDACTED')}>
                {execution.redactedSlots?.length ? execution.redactedSlots.join(', ') : undefined}
              </Fact>
            </div>
          </section>
        )}

        {/* The prompt text. */}
        <section>
          <div className="mb-2 flex items-center justify-between gap-2">
            <h4 className="text-[11px] font-semibold uppercase tracking-wide text-text-secondary">
              {showRecompiled
                ? t('PROMPT_PROVENANCE.RECOMPILED_TITLE')
                : t('PROMPT_PROVENANCE.AS_SENT_TITLE')}
            </h4>
            <button
              type="button"
              onClick={onToggleRecompiled}
              className={clsx(
                'inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-primary',
                'underline-offset-2 hover:underline focus-visible:outline-none',
                'focus-visible:ring-2 focus-visible:ring-primary'
              )}
              data-testid="prompt-provenance-toggle"
            >
              <RefreshCw aria-hidden className="h-3 w-3" />
              {showRecompiled
                ? t('PROMPT_PROVENANCE.SHOW_AS_SENT')
                : t('PROMPT_PROVENANCE.SHOW_RECOMPILED')}
            </button>
          </div>

          <p className="mb-2 text-[11px] text-text-tertiary">
            {showRecompiled
              ? t('PROMPT_PROVENANCE.RECOMPILED_HELP')
              : t('PROMPT_PROVENANCE.AS_SENT_HELP')}
          </p>

          {showRecompiled ? (
            recompile.isPending ? (
              <div className="flex justify-center py-4">
                <Spinner size="sm" label={t('PROMPT_PROVENANCE.RECOMPILING')} />
              </div>
            ) : recompile.isError ? (
              <p className="text-[12px] text-status-error-text" data-testid="recompile-error">
                {t('PROMPT_PROVENANCE.RECOMPILE_FAILED')}
              </p>
            ) : (
              <>
                {recompiledDefinitions.length > 0 ? (
                  <>
                    <SentSegmentDefinitions definitions={recompiledDefinitions} />
                    <p className="mt-2 text-[11px] text-text-tertiary">
                      {t('PROMPT_PROVENANCE.MESSAGES_NOT_SENT')}
                    </p>
                  </>
                ) : null}
                <CompiledMessages messages={recompiled?.ir?.messages ?? []} />
              </>
            )
          ) : loading ? (
            <div className="flex justify-center py-4">
              <Spinner size="sm" label={t('APP.LOADING')} />
            </div>
          ) : asSent ? (
            <>
              {asSent.segmentDefinitions?.length ? (
                <>
                  <SentSegmentDefinitions definitions={asSent.segmentDefinitions} />
                  <p className="mt-2 text-[11px] text-text-tertiary">
                    {t('PROMPT_PROVENANCE.MESSAGES_NOT_SENT')}
                  </p>
                </>
              ) : null}
              <CompiledMessages messages={asSent.messages} />
              {asSent.truncated && (
                <p className="mt-2 text-[11px] text-status-warning-text">
                  {t('PROMPT_PROVENANCE.TRUNCATED')}
                </p>
              )}
              {asSent.hash && (
                <p
                  className="mt-2 break-all font-mono text-[10px] text-text-tertiary"
                  data-testid="compiled-prompt-hash"
                >
                  {t('PROMPT_PROVENANCE.HASH', { hash: asSent.hash })}
                </p>
              )}
            </>
          ) : (
            // Absent rather than broken: the record expired, or the value predates
            // invocation-id recording. Say which, and point at the view that works.
            <p className="text-[12px] text-text-tertiary" data-testid="as-sent-unavailable">
              {t('PROMPT_PROVENANCE.AS_SENT_UNAVAILABLE')}
            </p>
          )}
        </section>
      </div>
    </SlidePanel>
  );
}

/**
 * The prompt's display-name timeline, fetched when the reader asks for it.
 * Shows the current name first (what the prompt is called today), then every
 * earlier name with when it changed, so a stamp's `nameAtWrite` is explainable.
 */
function PromptNameHistory({ promptRef }: { promptRef: string }) {
  const { t } = useI18n(['prompts']);
  const [wanted, setWanted] = useState(false);
  const history = usePromptNameHistory(promptRef, wanted);
  const revisions = [...(history.data?.revisions ?? [])].sort((a, b) => b.revision - a.revision);
  // Each row is "this name, until the next change". The oldest row also knows
  // the name it replaced, so a prompt whose creation predates name history still
  // shows what it was called before its first recorded rename.
  const oldest = revisions[revisions.length - 1];
  const timeline: { key: string; name: string; untilIso?: string }[] = revisions.map(
    (revision, index) => ({
      key: String(revision.revision),
      name: revision.name,
      untilIso: index === 0 ? undefined : revisions[index - 1].changedAt,
    })
  );
  if (oldest?.previousName) {
    timeline.push({ key: 'before-first', name: oldest.previousName, untilIso: oldest.changedAt });
  }
  return (
    <section data-testid="prompt-provenance-name-history">
      <button
        type="button"
        onClick={() => setWanted(true)}
        className="text-[11px] font-semibold uppercase tracking-wide text-text-secondary underline-offset-2 hover:underline"
        aria-expanded={wanted}
      >
        {t('PROMPT_PROVENANCE.NAME_HISTORY')}
      </button>
      {wanted && history.isLoading && (
        <p className="text-[12px] text-text-tertiary">{t('PROMPT_PROVENANCE.LOADING')}</p>
      )}
      {wanted && history.isError && (
        <p className="text-[12px] text-text-tertiary">
          {t('PROMPT_PROVENANCE.NAME_HISTORY_UNAVAILABLE')}
        </p>
      )}
      {wanted && timeline.length > 0 && (
        <ol className="mt-1 space-y-0.5 text-[12px]">
          {timeline.map((entry, index) => (
            <li key={entry.key} className="flex flex-wrap items-baseline gap-x-2">
              <span className={index === 0 ? 'font-medium' : 'text-text-secondary'}>
                {entry.name}
              </span>
              <span className="text-[10px] text-text-tertiary">
                {entry.untilIso === undefined
                  ? t('PROMPT_PROVENANCE.NAME_CURRENT')
                  : t('PROMPT_PROVENANCE.NAME_UNTIL', {
                      date: new Date(entry.untilIso).toLocaleDateString(),
                    })}
              </span>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
