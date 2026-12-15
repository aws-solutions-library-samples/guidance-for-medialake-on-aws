/**
 * ExecutionOverlay — live per-node status, timings, and output summaries for
 * a running test execution.
 *
 * Consumes the execution's step timeline via the inherited realtime rails
 * (`useExecutionTimeline` polling while live) so the panel shows each node's
 * canonical status and duration as it executes. Clicking a step opens the
 * SAME step inspector the run page and the run canvas use (documents, calls,
 * logs), with the step's error summary above it. This panel used to print a
 * hand-built JSON summary instead, which made it the one step view with no
 * logs and no outputs — during a test run, exactly when they are wanted.
 *
 * **Validates: per-node live status + inspectable outputs**
 */

import { memo, useCallback, useMemo, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { X } from 'lucide-react';
import { Surface, Dialog, Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { StatusPill, StepErrorDisplay, StepInspector } from '@/features/pipelines';
import { useExecutionTimeline } from '@/features/pipelines/api/executions';
import { formatElapsed } from '@/shared/utils/format';
import type { TimelineEntry } from '@/features/pipelines/types';

// Types

export interface ExecutionOverlayNode {
  id: string;
  alias: string;
  label: string;
  status: 'pending' | 'running' | 'succeeded' | 'failed';
}

export interface ExecutionOverlayProps {
  pipelineId: string;
  executionArn: string | null;
  /** Execution ID — enables the live step-timeline rails. */
  executionId?: string | null;
  /** Static fallback nodes when no executionId is available. */
  nodes?: ExecutionOverlayNode[];
  onClose: () => void;
}

// Component

export const ExecutionOverlay = memo(function ExecutionOverlay({
  pipelineId,
  executionArn,
  executionId,
  nodes = [],
  onClose,
}: ExecutionOverlayProps) {
  const { t } = useI18n(['workflows', 'common']);
  const [selectedStep, setSelectedStep] = useState<TimelineEntry | null>(null);

  // Live per-node status + timings via the inherited realtime rails. Polls
  // for the lifetime of the overlay (it unmounts on close, which stops the
  // query); a finished run's timeline is tiny, so the steady-state poll is
  // cheap and keeps late-arriving attempt rows visible.
  const { data: timeline } = useExecutionTimeline(
    executionArn ? (executionId ?? undefined) : undefined,
    true
  );

  const entries = useMemo(() => timeline ?? [], [timeline]);

  const handleStepClick = useCallback((entry: TimelineEntry) => {
    setSelectedStep(entry);
  }, []);

  const handleViewerClose = useCallback(() => {
    setSelectedStep(null);
  }, []);

  if (!executionArn) return null;

  const hasTimeline = entries.length > 0;

  return (
    <AnimatePresence>
      <motion.div
        key="execution-overlay"
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        transition={{ duration: 0.25 }}
        className="pointer-events-none absolute inset-0 z-40"
        data-testid="execution-overlay"
      >
        {/* Dim scrim (GPU-safe — only opacity is animated, filter is static). */}
        <div
          aria-hidden
          className="absolute inset-0 bg-overlay-backdrop"
          style={{ filter: 'brightness(0.8)' }}
        />

        {/* Right-side execution panel (pointer events re-enabled inside). */}
        <motion.div
          initial={{ opacity: 0, transform: 'translateX(16px)' }}
          animate={{ opacity: 1, transform: 'translateX(0px)' }}
          exit={{ opacity: 0, transform: 'translateX(16px)' }}
          transition={{ duration: 0.3 }}
          className="pointer-events-auto absolute right-4 top-4 bottom-4 w-80"
        >
          <Surface variant="panel" className="h-full flex flex-col">
            <Surface.Header>
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-text">{t('EXECUTION.OVERLAY_TITLE')}</h3>
                <Button
                  size="sm"
                  variant="ghost"
                  onPress={onClose}
                  aria-label={t('common:ACCESSIBILITY.CLOSE_PANEL')}
                >
                  <X className="w-4 h-4" />
                </Button>
              </div>
            </Surface.Header>

            <Surface.Body className="flex-1 overflow-y-auto">
              <p className="mb-3 text-xs text-text-secondary font-mono break-all">{executionArn}</p>

              {hasTimeline ? (
                <ul className="flex flex-col gap-2" data-testid="execution-timeline-list">
                  {entries.map((entry) => {
                    const duration = formatElapsed(entry.durationMs);
                    return (
                      <li key={entry.stepName}>
                        <button
                          type="button"
                          onClick={() => handleStepClick(entry)}
                          className="flex w-full items-center justify-between rounded-lg border border-border px-3 py-2 text-left transition-opacity duration-200 hover:opacity-80"
                        >
                          <div className="flex flex-col">
                            <span className="text-sm text-text">{entry.stepName}</span>
                            {duration && (
                              <span className="text-xs text-text-secondary font-mono">
                                {duration}
                              </span>
                            )}
                          </div>
                          <div className="flex items-center gap-2">
                            {/* The shared pill: a stopped step reads as stopped
                                here too, not as a second failure. */}
                            <StatusPill status={entry.status} />
                            <span className="text-xs text-primary">
                              {t('EXECUTION.VIEW_OUTPUT')}
                            </span>
                          </div>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              ) : nodes.length === 0 ? (
                <p className="text-sm text-text-secondary">{t('EXECUTION.NO_NODES')}</p>
              ) : (
                <ul className="flex flex-col gap-2">
                  {nodes.map((node) => (
                    <li key={node.id}>
                      <div className="flex w-full items-center justify-between rounded-lg border border-border px-3 py-2">
                        <div className="flex flex-col">
                          <span className="text-sm text-text">{node.label}</span>
                          <span className="text-xs text-text-secondary font-mono">
                            {node.alias}
                          </span>
                        </div>
                        <StatusPill status={node.status} />
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </Surface.Body>
          </Surface>
        </motion.div>
      </motion.div>

      <StepDetailDialog
        key={selectedStep?.stepName ?? 'closed'}
        pipelineId={pipelineId}
        executionId={executionId ?? null}
        step={selectedStep}
        onClose={handleViewerClose}
      />
    </AnimatePresence>
  );
});

ExecutionOverlay.displayName = 'ExecutionOverlay';

// StepDetailDialog — the shared step inspector for the selected step.

interface StepDetailDialogProps {
  pipelineId: string;
  executionId: string | null;
  step: TimelineEntry | null;
  onClose: () => void;
}

function StepDetailDialog({ pipelineId, executionId, step, onClose }: StepDetailDialogProps) {
  const { t } = useI18n(['workflows', 'common']);

  return (
    <Dialog isOpen={!!step} onClose={onClose} size="lg">
      <div className="flex flex-col gap-3" data-testid="execution-step-detail">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <h2 className="text-lg font-semibold text-text">{t('EXECUTION.OUTPUT_TITLE')}</h2>
            {step && (
              <p className="truncate text-sm text-text-secondary">
                {t('EXECUTION.OUTPUT_SUBTITLE', { alias: step.stepName })}
              </p>
            )}
          </div>
          {step && <StatusPill status={step.status} />}
        </div>
        {step && (step.status === 'failed' || step.status === 'timed_out') && (
          <StepErrorDisplay step={step} attemptCount={step.attemptCount} />
        )}
        {step && executionId ? (
          <StepInspector
            pipelineId={pipelineId}
            executionId={executionId}
            step={step}
            defaultTab={
              step.status === 'failed' || step.status === 'timed_out' ? 'logs' : undefined
            }
          />
        ) : (
          <p className="text-sm text-text-secondary">{t('EXECUTION.OUTPUT_NOT_AVAILABLE')}</p>
        )}
        <div className="flex justify-end">
          <Button variant="primary" onPress={onClose}>
            {t('common:ACTIONS.CLOSE')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

export default ExecutionOverlay;
