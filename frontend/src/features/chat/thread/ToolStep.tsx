/**
 * ToolStep: renderer for a tool call without a dedicated card, as one StepRow.
 *
 * Shows the name, the arguments AND the result (behind "Details"), because "which tool
 * ran with what arguments and what came back" is what makes a multi-step answer
 * checkable rather than a black box. A call that needs the person (an approval, a
 * confirm card) is NOT a row: its card renders in full and tells the turn to stay open.
 */
import { useMemo } from 'react';
import type { ToolCallMessagePartComponent } from '@assistant-ui/react';

import { useI18n } from '@/i18n';
import { GraphResultView, graphResultFrom } from '@/features/search/graph';

import { StepRow } from '../components/StepRow';
import { DelegationStep } from '../components/DelegationStep';
import { isDelegationTool } from '../utils/steps';
import { toolLabel } from '../utils/toolLabel';
import { skillStepLabel } from '../utils/skillSteps';
import { ChatAssetCard, assetIdsIn } from '../runtime/ChatAssetCard';
import { ToolApprovalCard } from '../runtime/ToolApprovalCard';
import { ToolConfirmCard } from '../runtime/ToolConfirmCard';
import { usePendingConfirm } from '../runtime/toolConfirm';
import { useTurnAttention } from './TurnShell';
import { useStepResultsOpener } from './stepResults';
import { keyArgument } from './keyArgument';

/** Compact JSON for the details panel; never throws on odd values. */
function formatToolPayload(value: unknown): string {
  if (value === undefined || value === null) return '';
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

const PRE =
  'max-h-40 overflow-auto whitespace-pre-wrap break-words rounded bg-[var(--color-surface-variant)] p-2 text-[11px] text-[var(--color-text-tertiary)]';

export const ToolStep: ToolCallMessagePartComponent = (props) => {
  const { toolName, args, argsText, result, isError, status, approval } = props;
  const { t } = useI18n(['chat']);
  // Every hook runs before the approval branch below can return: the approval card renders
  // one hook, the step row more, and a changing hook COUNT when a gated call resolves is
  // what makes React throw "rendered more hooks than during the previous render".
  const assetIds = useMemo(() => assetIdsIn(args, argsText, result), [args, argsText, result]);
  // A graph search answers with places and moments, not a grid of every asset it touched.
  const graphResult = useMemo(
    () => (toolName.endsWith('search_graph') ? graphResultFrom(result) : null),
    [toolName, result]
  );
  const openResults = useStepResultsOpener(props.toolCallId);
  const pendingConfirm = usePendingConfirm(props.toolCallId);
  const needsApproval = Boolean(
    approval && approval.approved === undefined && !approval.resolution
  );
  useTurnAttention(props.toolCallId, needsApproval || Boolean(pendingConfirm));

  // A gated call is an approval decision, not a progress report.
  if (needsApproval) return <ToolApprovalCard {...props} />;
  // A browser-run tool waiting for the user's go-ahead (save, deploy, run).
  if (pendingConfirm) return <ToolConfirmCard toolCallId={props.toolCallId} />;
  const running = status.type === 'running' || status.type === 'requires-action';
  if (isDelegationTool(toolName)) {
    return <DelegationStep toolName={toolName} args={args} result={result} running={running} />;
  }
  const argsRecord = args as Record<string, unknown> | undefined;
  const label = skillStepLabel(toolName, argsRecord, t) ?? toolLabel(toolName);
  const resultText = formatToolPayload(result);
  const failed = Boolean(isError) || status.type === 'incomplete';
  return (
    <div>
      <div title={toolName}>
        <StepRow
          label={label}
          detail={keyArgument(args)}
          status={running ? 'running' : failed ? 'failed' : 'done'}
          resultCount={openResults && !running && !failed ? assetIds.length : undefined}
          onOpenResults={openResults}
        >
          {argsText || resultText ? (
            <div className="flex flex-col gap-2">
              {argsText ? (
                <div>
                  <p className="mb-0.5 text-[10px] uppercase tracking-wide text-[var(--color-text-tertiary)]">
                    {t('chat:TOOLS.ARGUMENTS', { defaultValue: 'Arguments' })}
                  </p>
                  <pre className={PRE}>{argsText}</pre>
                </div>
              ) : null}
              {resultText ? (
                <div>
                  <p className="mb-0.5 text-[10px] uppercase tracking-wide text-[var(--color-text-tertiary)]">
                    {isError
                      ? t('chat:TOOLS.ERROR', { defaultValue: 'Error' })
                      : t('chat:TOOLS.RESULT', { defaultValue: 'Result' })}
                  </p>
                  <pre className={PRE}>{resultText}</pre>
                </div>
              ) : null}
            </div>
          ) : null}
        </StepRow>
      </div>
      {/* Any asset this tool touched, as the same card the rest of the app uses. Only once
          the call has finished, so a card does not appear against arguments that are still
          streaming. Generated output is not read from here: it arrives as media.generated
          parts the runtime typed from this call. */}
      {!running && graphResult ? <GraphResultView result={graphResult} className="mt-2" /> : null}
      {!running && !graphResult && assetIds.length > 0 ? (
        <div className="mt-1 flex flex-wrap gap-2 pl-5">
          {assetIds.map((id) => (
            <ChatAssetCard key={id} assetId={id} />
          ))}
        </div>
      ) : null}
    </div>
  );
};
