/**
 * OpenRunLink — jump from a workflow-written version to its run on the canvas.
 *
 * `run #db5581ea` on a metadata card was a dead end: an eight-character tail of
 * a node-run id that named nothing and went nowhere. The canvas route already
 * replays any execution (`/workflows/canvas/{pipelineId}?executionId=…`) and
 * accepts `step=` to select a node, so the version's two ids resolve to exactly
 * the view a reader wants — this run, this node, its inputs, output and logs.
 *
 * Renders as the pipeline name (the thing a reader recognises) with the step in
 * a tooltip, and nothing at all until the execution has resolved — a link to
 * nowhere is worse than no link.
 */

import { Link } from '@/shared/components/navigation/spaceLinks';
import { ExternalLink } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import type { WorkflowWriter } from '../../../api/writer-label';

export interface OpenRunLinkProps {
  writer: WorkflowWriter;
  /** Fallback text while unresolved or when the run cannot be linked. */
  fallback?: string;
  className?: string;
  /** Stop the click reaching a parent that toggles selection. */
  stopPropagation?: boolean;
  'data-testid'?: string;
}

export function OpenRunLink({
  writer,
  fallback,
  className,
  stopPropagation,
  'data-testid': testId,
}: OpenRunLinkProps) {
  const { t } = useI18n(['assets']);
  const label = writer.pipelineName ?? fallback ?? '';

  if (!writer.link) {
    return label ? <span className={clsx('truncate', className)}>{label}</span> : null;
  }

  const { pipelineId, executionId, step } = writer.link;
  return (
    <Link
      to="/workflows/canvas/$pipelineId"
      params={{ pipelineId }}
      search={{ executionId, step, live: false, tab: undefined }}
      onClick={(e) => stopPropagation && e.stopPropagation()}
      className={clsx(
        'inline-flex min-w-0 items-center gap-1 truncate text-primary underline-offset-2 hover:underline',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded',
        className
      )}
      title={
        step
          ? t('DETAIL.SHELL.METADATA.OPEN_RUN_AT_STEP', { step })
          : t('DETAIL.SHELL.METADATA.OPEN_RUN')
      }
      data-testid={testId}
    >
      <span className="truncate">{label}</span>
      <ExternalLink aria-hidden className="h-3 w-3 shrink-0" />
    </Link>
  );
}
