/**
 * The page's ONE workflow-launch controller.
 *
 * ## Why the outcome belongs to the PAGE, not to the control that was pressed
 *
 * Launches fire from four places and every one of them can vanish the instant it is
 * pressed: a header menu closes on select, a section toolbar unmounts if the section
 * errors, a row scrolls out of a long table, a selection toolbar disappears the moment the
 * selection clears. A confirmation owned by the trigger would disappear with it — and the
 * confirmation is the whole second half of the AC ("returns launch confirmation, and
 * deep-links the execution status surface").
 *
 * So there is one controller per page, its outcome is page state, and one region renders
 * it. That is the same topology the version-history and asset-picker panels use, for the
 * same reason.
 *
 * ## One outcome at a time, and the newest wins
 *
 * The outcome is a single value rather than a list. A reader pressing two workflow items in a
 * row is far more likely to have changed their mind than to want both, and a list would make
 * the region describe a queue nobody asked for. Both launches still HAPPEN — each `mutate`
 * posts — it is the reporting that is single-slotted.
 *
 * `ownerRef` holds the slot id of the launch that currently owns the region and the callbacks
 * discard anything else. In practice TanStack already does most of this: `mutate` replaces the
 * observer's `mutateOptions`, so a superseded launch's `onSuccess` / `onError` do not fire at
 * all. The guard is kept because that is a property of the library's internals rather than of
 * this file's contract, and the failure it prevents — a slow first launch overwriting the
 * confirmation of a second — is silent.
 *
 * `.ts`, not `.tsx`: state and callbacks only, no markup.
 */

import { useCallback, useRef, useState } from 'react';
import type { ContextSummary, ContextSummaryActionSlot } from '../api';
import { LAUNCH_REFUSAL, launchRefusalKey, useLaunchWorkflow } from '../api/workflowLaunch';
import type { LaunchRefusal } from '../api/workflowLaunch';
import { slotLabel } from './actionSlots';
import { buildLaunchInput, type LaunchContext } from './workflowLaunch';

/** What the status region is currently saying. */
export type LaunchOutcome =
  | { kind: 'idle' }
  | { kind: 'launching'; slotId: string; label: string }
  | { kind: 'launched'; slotId: string; label: string; executionId: string | null }
  | { kind: 'refused'; slotId: string; label: string; refusal: LaunchRefusal };

export interface WorkflowLaunchController {
  /** Fire a launch. Safe to call from any placement; the context decides the payload. */
  launchWorkflow: (slot: ContextSummaryActionSlot, context: LaunchContext) => void;
  /** Dismiss the current outcome. */
  clearLaunchOutcome: () => void;
  outcome: LaunchOutcome;
}

export function useWorkflowLaunch(
  entityId: string,
  summary: ContextSummary | undefined
): WorkflowLaunchController {
  const [outcome, setOutcome] = useState<LaunchOutcome>({ kind: 'idle' });
  const mutation = useLaunchWorkflow();

  /*
    The slot id of the launch that currently owns the region, in a ref rather than in
    state: it is read inside async callbacks that must see the CURRENT value, and reading
    it from `outcome` would close over whatever was rendered when the launch started.
  */
  const ownerRef = useRef<string | null>(null);

  const launchWorkflow = useCallback(
    (slot: ContextSummaryActionSlot, context: LaunchContext) => {
      const label = slotLabel(slot);
      ownerRef.current = slot.slotId;
      setOutcome({ kind: 'launching', slotId: slot.slotId, label });

      mutation.mutate(
        {
          workflowId: slot.workflowId,
          input: buildLaunchInput({ slot, entityId, summary, context }),
        },
        {
          onSuccess: (result) => {
            // A response for a launch the reader has since superseded must not overwrite
            // the newer one's outcome.
            if (ownerRef.current !== slot.slotId) return;
            setOutcome({
              kind: 'launched',
              slotId: slot.slotId,
              label,
              executionId: result.executionId,
            });
          },
          onError: (error) => {
            if (ownerRef.current !== slot.slotId) return;
            setOutcome({
              kind: 'refused',
              slotId: slot.slotId,
              label,
              refusal: launchRefusalKey(error),
            });
          },
        }
      );
    },
    [entityId, summary, mutation]
  );

  const clearLaunchOutcome = useCallback(() => {
    ownerRef.current = null;
    setOutcome({ kind: 'idle' });
  }, []);

  return { launchWorkflow, clearLaunchOutcome, outcome };
}

/** Re-exported so a consumer needs one import for the union and its members. */
export { LAUNCH_REFUSAL };
export type { LaunchRefusal };
