/**
 * GenerationSource — "which prompts produced this value", on every metadata surface.
 *
 * One component for the namespace card, its version history and compare headers,
 * the segment lane history and diff, and entity metadata, so the answer reads — and
 * links — the same everywhere.
 *
 * It shows only what the owner RECORDED on the version: the provenance stamp's
 * generation contributions. A value merged from two prompts (an interview record
 * built from a transcript prompt and a vision prompt) shows both. Every label is
 * the name AS IT WAS when the version was written (`nameAtWrite`) — no catalog
 * lookup, no inference, and a later rename never rewrites what was recorded. The
 * stamp is exact even when the prompt ran several steps upstream: the SDK carried
 * the call along the path the data took, with its distance (`hops`) and the step
 * that made it. No contributions, no line.
 *
 * A pill opens the prompt provenance panel — version, invocation, the prompt text
 * as sent, and the prompt's name history on demand.
 */

import { useState } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { PromptProvenancePanel } from '@/features/prompts/components/PromptProvenancePanel';
import {
  promptContributions,
  snapshotLabel,
  type GenerationContribution,
  type Provenance,
} from '@/shared/provenance/types';

export interface GenerationSourceProps {
  /** The version's provenance stamp. */
  provenance?: Provenance | null;
  /** The producing execution — the panel's fallback lookup for the invocation. */
  executionId?: string | null;
  /** Panel subtitle (the namespace, the lane, the version). */
  subtitle?: string;
  className?: string;
  'data-testid'?: string;
  /** Test id for the first prompt pill (defaults to `${data-testid}-pill`). */
  pillTestId?: string;
  /**
   * `inline` (default) is the one-line caption a card or a history row carries:
   * 10px, tertiary, wrapped after a "Prompt" label. `list` is for a surface whose
   * SUBJECT is provenance (the entity's Provenance panel): one prompt per row at
   * body size, its step and call count on a second line, and no label, because the
   * caller's section heading already says "Prompts".
   */
  layout?: 'inline' | 'list';
}

export function GenerationSource({
  provenance,
  executionId,
  subtitle,
  className,
  'data-testid': testId,
  pillTestId,
  layout = 'inline',
}: GenerationSourceProps) {
  const { t } = useI18n(['assets']);
  const [open, setOpen] = useState<GenerationContribution | null>(null);
  // One pill per distinct prompt (id + version), in first-call order. A value one
  // prompt answered many times — a lower-third read per frame — would otherwise
  // repeat the same pill for every call; the count says how many there were.
  const contributions = groupByPrompt(promptContributions(provenance));

  // A model-only stamp is not a prompt answer, and every caller already shows the
  // version's model on its writer line.
  if (contributions.length === 0) return null;

  const callCounts = new Map(contributions.map((c) => [c.invocationId, c.calls]));
  const resolvedExecutionId = executionId ?? provenance?.writerRun?.executionId ?? undefined;

  const isList = layout === 'list';

  return (
    <div
      // Wraps rather than truncating: in a narrow panel (a segment row) the prompt
      // and "via <step> · N steps upstream" were cut to a few characters — the two
      // things the line exists to say.
      className={clsx(
        isList
          ? 'flex min-w-0 flex-col gap-2 text-sm text-text'
          : 'flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[10px] text-text-tertiary',
        className
      )}
      data-testid={testId}
      data-layout={layout}
    >
      {isList ? null : (
        <span className="shrink-0">
          {contributions.length > 1
            ? t('DETAIL.SHELL.METADATA.PROMPTS_LABEL')
            : t('DETAIL.SHELL.METADATA.PROMPT_LABEL')}
        </span>
      )}
      {contributions.map((contribution, index) => {
        const prompt = contribution.prompt!;
        const name = prompt.nameAtWrite?.trim();
        const version =
          prompt.version !== undefined && prompt.version !== null ? ` v${prompt.version}` : '';
        const label = `${snapshotLabel(prompt)}${version}`;
        const idLabel = `${prompt.id}${version}`;
        // Older rows may carry a stringified number; a plural label needs a number.
        const hops = contribution.hops == null ? null : Number(contribution.hops);
        const calls = callCounts.get(contribution.invocationId) ?? 1;
        // The step that called the model, when it is not the writer's direct input:
        // "via analyze_video · 3 steps upstream". A direct input needs no note.
        const via =
          hops != null && hops >= 2 && contribution.sourceStep ? contribution.sourceStep : null;
        const thisPillTestId =
          index === 0
            ? (pillTestId ?? (testId ? `${testId}-pill` : undefined))
            : testId
              ? `${testId}-pill-${index + 1}`
              : undefined;
        const openPrompt = (event: { stopPropagation: () => void }) => {
          // Rows and headers toggle selection on click; opening a prompt must not.
          event.stopPropagation();
          setOpen(contribution);
        };
        const promptTitle = `${name ? `${idLabel} — ` : ''}${
          contribution.role && contribution.role !== 'generation' ? `${contribution.role} — ` : ''
        }${t('DETAIL.SHELL.METADATA.PROMPT_PROVENANCE_HINT')}`;
        if (isList) {
          // The second line: where the prompt ran and how often, in that order.
          const notes = [
            via ? t('DETAIL.SHELL.METADATA.PROMPT_VIA_STEP', { step: via, count: hops }) : null,
            calls > 1 ? t('DETAIL.SHELL.METADATA.PROMPT_CALLS', { count: calls }) : null,
          ].filter((note): note is string => note !== null);
          return (
            <div key={contribution.invocationId} className="min-w-0">
              <button
                type="button"
                onClick={openPrompt}
                className={clsx(
                  'min-w-0 break-words rounded text-left font-medium text-primary',
                  !name && 'break-all font-mono',
                  'underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
                )}
                title={promptTitle}
                aria-label={t('DETAIL.SHELL.METADATA.PROMPT_OPEN', { prompt: label })}
                data-testid={thisPillTestId}
              >
                {label}
              </button>
              {notes.length > 0 ? (
                <p
                  className="break-words text-xs text-text-secondary"
                  data-testid={thisPillTestId ? `${thisPillTestId}-notes` : undefined}
                >
                  {notes.join(' · ')}
                </p>
              ) : null}
            </div>
          );
        }
        return (
          <span
            key={contribution.invocationId}
            className="flex min-w-0 flex-wrap items-center gap-x-1"
          >
            {index > 0 && <span aria-hidden="true">·</span>}
            <button
              type="button"
              onClick={openPrompt}
              className={clsx(
                'min-w-0 break-words rounded px-1 text-left text-primary',
                !name && 'break-all font-mono',
                'underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
              )}
              title={promptTitle}
              aria-label={t('DETAIL.SHELL.METADATA.PROMPT_OPEN', { prompt: label })}
              data-testid={thisPillTestId}
            >
              {label}
            </button>
            {calls > 1 && (
              <span
                className="shrink-0"
                data-testid={thisPillTestId ? `${thisPillTestId}-calls` : undefined}
              >
                {t('DETAIL.SHELL.METADATA.PROMPT_CALLS', { count: calls })}
              </span>
            )}
            {via && (
              <span
                className="min-w-0 break-words"
                data-testid={testId && index === 0 ? `${testId}-via` : undefined}
              >
                {t('DETAIL.SHELL.METADATA.PROMPT_VIA_STEP', { step: via, count: hops })}
              </span>
            )}
          </span>
        );
      })}
      {/* Mounted only while open: a screen of rows must not each hold a panel. */}
      {open && open.prompt && (
        <PromptProvenancePanel
          isOpen
          onClose={() => setOpen(null)}
          promptRef={open.prompt.id}
          invocationId={open.invocationId}
          pipelineExecutionId={resolvedExecutionId}
          attribution={{
            promptVersion:
              typeof open.prompt.version === 'number' ? open.prompt.version : undefined,
            promptAlias: open.promptAlias,
            providerId: open.model.coordinate?.includes('/')
              ? open.model.coordinate.split('/')[0]
              : undefined,
            modelId: open.model.coordinate?.includes('/')
              ? open.model.coordinate.slice(open.model.coordinate.indexOf('/') + 1)
              : open.model.id,
            enforcementMode: open.enforcementMode,
            promptNameAtWrite: open.prompt.nameAtWrite,
            modelNameAtWrite: open.model.nameAtWrite,
          }}
          subtitle={subtitle}
        />
      )}
    </div>
  );
}

/** Contributions collapsed to one per prompt (id + version), keeping first-call order. */
function groupByPrompt(
  contributions: GenerationContribution[]
): Array<GenerationContribution & { calls: number }> {
  const groups = new Map<string, GenerationContribution & { calls: number }>();
  for (const contribution of contributions) {
    const prompt = contribution.prompt;
    const key = prompt ? `${prompt.id}@${prompt.version ?? ''}` : contribution.invocationId;
    const existing = groups.get(key);
    if (existing) existing.calls += 1;
    else groups.set(key, { ...contribution, calls: 1 });
  }
  return [...groups.values()];
}
