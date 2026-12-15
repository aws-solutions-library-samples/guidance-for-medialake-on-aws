/**
 * TestPipelineDialog — launch a canvas test run via an auto-snapshot draft
 * (Test While You Build).
 *
 * Pressing Run Test:
 *  1. Snapshots the current canvas into an immutable `DRAFT#{draftId}`
 *      — the snapshot never consumes the version sequence.
 *  2. Starts an ephemeral test run from the draft's manifest through the
 *     existing test machinery.
 *
 * Input modes:
 *  - Custom JSON payload (validated client-side)
 *  - A past execution's input — sent **by reference** (`sourceExecutionId`);
 *    the server resolves the secret-free trigger input.
 *
 * On success, stores the returned execution ARN + ID in the deployment slice
 * so the caller can open `ExecutionOverlay` (live per-node status).
 */

import { memo, useCallback, useMemo, useState } from 'react';
import {
  Dialog,
  Button,
  TextArea,
  Select,
  SelectItem,
  Slider,
  Radio,
  RadioGroup,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useApiError } from '@/shared/api';
import { logger } from '@/utils/logger';
import { formatDateTime } from '@/shared/utils';
import { useExecutions } from '@/features/pipelines';
import { useDeploymentActions } from '../store';
import { useCreateDraft, useTestDraft } from '../api/draftHooks';
import type { PipelineConfiguration } from '@/features/pipelines/types';

// Types

export interface TestPipelineDialogNode {
  id: string;
  alias: string;
  label: string;
}

export interface TestPipelineDialogProps {
  pipelineId: string;
  isOpen: boolean;
  onClose: () => void;
  nodes: TestPipelineDialogNode[];
  /** Current canvas configuration to snapshot; server falls back to the saved config. */
  configuration?: PipelineConfiguration;
}

type InputMode = 'custom' | 'past';

// Constants / pure helpers

const NO_SELECTION = '__none__';
const MIN_TIMEOUT = 30;
const MAX_TIMEOUT = 900;
const DEFAULT_TIMEOUT = 120;
const DEFAULT_PAYLOAD = '{\n  "example": "value"\n}';

/** Parse the textarea payload; returns the parsed value or a failure marker. */
export function validateJsonPayload(raw: string): { ok: true; value: unknown } | { ok: false } {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { ok: true, value: {} };
  }
  try {
    const value = JSON.parse(trimmed) as unknown;
    return { ok: true, value };
  } catch {
    return { ok: false };
  }
}

// Component

export const TestPipelineDialog = memo(function TestPipelineDialog({
  pipelineId,
  isOpen,
  onClose,
  nodes,
  configuration,
}: TestPipelineDialogProps) {
  const { t } = useI18n(['workflows', 'common']);
  const { setTestExecutionArn, setTestExecutionId } = useDeploymentActions();
  const { handleError } = useApiError({ componentName: 'TestPipelineDialog' });
  const createDraft = useCreateDraft(pipelineId);
  const testDraft = useTestDraft(pipelineId);

  const [inputMode, setInputMode] = useState<InputMode>('custom');
  const [payloadText, setPayloadText] = useState<string>(DEFAULT_PAYLOAD);
  const [sourceExecutionId, setSourceExecutionId] = useState<string>(NO_SELECTION);
  const [startFrom, setStartFrom] = useState<string>(NO_SELECTION);
  const [stopAt, setStopAt] = useState<string>(NO_SELECTION);
  const [timeout, setTimeoutSeconds] = useState<number>(DEFAULT_TIMEOUT);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  // Past executions of THIS pipeline (existing list machinery).
  const { data: pastExecutions, isLoading: isPastLoading } = useExecutions(
    { pipeline_id: pipelineId, sort_by: 'start_time', sort_order: 'desc' },
    { enabled: isOpen && inputMode === 'past' }
  );

  const jsonValidation = useMemo(() => validateJsonPayload(payloadText), [payloadText]);
  const isJsonInvalid = inputMode === 'custom' && !jsonValidation.ok;
  const isPastUnselected = inputMode === 'past' && sourceExecutionId === NO_SELECTION;

  const nodeOptions = useMemo(
    () => [
      { id: NO_SELECTION, label: t('TEST.NONE_OPTION') },
      ...nodes.map((n) => ({ id: n.id, label: `${n.label} (${n.alias})` })),
    ],
    [nodes, t]
  );

  const pastRunOptions = useMemo(() => {
    const items = Array.isArray(pastExecutions) ? pastExecutions : [];
    // The same date and status wording as the rest of the app, not the raw
    // ISO timestamp and lower-case status token.
    return items.map((e) => ({
      id: e.executionId,
      label: `${(e.startTime && formatDateTime(e.startTime)) || e.executionId} — ${t(
        `PIPELINES.EXECUTIONS.STATUS.${String(e.status ?? '').toUpperCase()}`,
        { defaultValue: e.status }
      )}`,
    }));
  }, [pastExecutions, t]);

  const reset = useCallback(() => {
    setInputMode('custom');
    setPayloadText(DEFAULT_PAYLOAD);
    setSourceExecutionId(NO_SELECTION);
    setStartFrom(NO_SELECTION);
    setStopAt(NO_SELECTION);
    setTimeoutSeconds(DEFAULT_TIMEOUT);
    setSubmitError(null);
  }, []);

  const handleClose = useCallback(() => {
    reset();
    onClose();
  }, [reset, onClose]);

  const handleSubmit = useCallback(async () => {
    if (inputMode === 'custom' && !jsonValidation.ok) {
      setSubmitError(t('TEST.INVALID_JSON'));
      return;
    }
    if (inputMode === 'past' && sourceExecutionId === NO_SELECTION) {
      setSubmitError(t('TEST.PAST_INPUT_REQUIRED'));
      return;
    }
    setSubmitError(null);
    setIsSubmitting(true);
    try {
      // Auto-snapshot the canvas into an immutable draft.
      const draft = await createDraft.mutateAsync(configuration);
      logger.info('[TestPipelineDialog] Draft snapshotted', {
        pipelineId,
        draftId: draft.draftId,
        pipelineDigest: draft.pipelineDigest,
      });

      // Start the test run from the draft.
      const result = await testDraft.mutateAsync({
        draftId: draft.draftId,
        testPayload:
          inputMode === 'custom' && jsonValidation.ok
            ? (jsonValidation.value as Record<string, unknown>)
            : undefined,
        sourceExecutionId: inputMode === 'past' ? sourceExecutionId : undefined,
        startFrom: startFrom === NO_SELECTION ? undefined : startFrom,
        stopAt: stopAt === NO_SELECTION ? undefined : stopAt,
        timeoutSeconds: timeout,
      });

      setTestExecutionArn(pipelineId, result.executionArn ?? null);
      setTestExecutionId(pipelineId, result.testExecutionId ?? null);
      logger.info('[TestPipelineDialog] Draft test started', {
        pipelineId,
        draftId: draft.draftId,
        executionArn: result.executionArn,
        testExecutionId: result.testExecutionId,
      });
      handleClose();
    } catch (err) {
      handleError(err);
    } finally {
      setIsSubmitting(false);
    }
  }, [
    pipelineId,
    inputMode,
    jsonValidation,
    sourceExecutionId,
    startFrom,
    stopAt,
    timeout,
    configuration,
    createDraft,
    testDraft,
    handleError,
    handleClose,
    setTestExecutionArn,
    setTestExecutionId,
    t,
  ]);

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg">
      <div className="flex flex-col gap-4">
        <div>
          <h2 className="text-lg font-semibold text-text">{t('TEST.DIALOG_TITLE')}</h2>
          <p className="mt-1 text-sm text-text-secondary">{t('TEST.DIALOG_DESCRIPTION')}</p>
        </div>

        <RadioGroup
          label={t('TEST.INPUT_MODE')}
          value={inputMode}
          onChange={(v) => setInputMode(v as InputMode)}
          orientation="horizontal"
        >
          <Radio value="custom">{t('TEST.INPUT_MODE_CUSTOM')}</Radio>
          <Radio value="past">{t('TEST.INPUT_MODE_PAST')}</Radio>
        </RadioGroup>

        {inputMode === 'custom' ? (
          <div>
            <TextArea
              label={t('TEST.PAYLOAD_LABEL')}
              value={payloadText}
              onChange={setPayloadText}
              rows={8}
              placeholder={t('TEST.PAYLOAD_PLACEHOLDER')}
              isInvalid={isJsonInvalid}
              data-testid="test-payload-textarea"
            />
            {isJsonInvalid && (
              <p className="mt-1 text-xs text-danger" data-testid="test-payload-error">
                {t('TEST.INVALID_JSON')}
              </p>
            )}
          </div>
        ) : (
          <div>
            <Select
              label={t('TEST.PAST_INPUT_LABEL')}
              items={pastRunOptions}
              selectedKey={sourceExecutionId === NO_SELECTION ? null : sourceExecutionId}
              onSelectionChange={(k) => setSourceExecutionId(String(k))}
              placeholder={
                isPastLoading ? t('TEST.PAST_INPUT_LOADING') : t('TEST.PAST_INPUT_PLACEHOLDER')
              }
              data-testid="test-past-input-select"
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
            {!isPastLoading && pastRunOptions.length === 0 && (
              <p className="mt-1 text-xs text-text-secondary" data-testid="test-past-input-empty">
                {t('TEST.PAST_INPUT_EMPTY')}
              </p>
            )}
            <p className="mt-1 text-xs text-text-secondary">{t('TEST.PAST_INPUT_HINT')}</p>
          </div>
        )}

        <div className="grid grid-cols-2 gap-3">
          <Select
            label={t('TEST.START_FROM')}
            items={nodeOptions}
            selectedKey={startFrom}
            onSelectionChange={(k) => setStartFrom(String(k))}
            placeholder={t('TEST.NONE_OPTION')}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>

          <Select
            label={t('TEST.STOP_AT')}
            items={nodeOptions}
            selectedKey={stopAt}
            onSelectionChange={(k) => setStopAt(String(k))}
            placeholder={t('TEST.NONE_OPTION')}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        </div>

        <Slider
          label={t('TEST.TIMEOUT')}
          minValue={MIN_TIMEOUT}
          maxValue={MAX_TIMEOUT}
          value={timeout}
          onChange={(v) => setTimeoutSeconds(typeof v === 'number' ? v : v[0])}
        />

        {submitError && (
          <p className="text-sm text-danger" data-testid="test-submit-error">
            {submitError}
          </p>
        )}

        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onPress={handleClose} isDisabled={isSubmitting}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={handleSubmit}
            isDisabled={isJsonInvalid || isPastUnselected || isSubmitting}
            data-testid="test-submit-button"
          >
            {t('TEST.SUBMIT')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
});

TestPipelineDialog.displayName = 'TestPipelineDialog';

export default TestPipelineDialog;
