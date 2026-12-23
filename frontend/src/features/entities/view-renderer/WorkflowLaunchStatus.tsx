/**
 * `WorkflowLaunchStatus` — the page's ONE launch confirmation.
 *
 * The AC's second half: *"returns launch confirmation, and deep-links the execution status
 * surface"*. Both, in one region, owned by the page — see `useWorkflowLaunch.ts` for why it
 * cannot belong to the control that was pressed.
 *
 * ## A real `<a href>`, not a navigate handler
 *
 * `Link` renders an anchor with a real `href`, so the deep link supports middle-click, "open
 * in new tab" and copy-link. That matters more here than on most links: a reader who just
 * started a long transcode wants the run in a second tab, not to lose the entity page they
 * launched it from. Same call `AssetLink` makes, for the same reason.
 *
 * The URL comes from `executionStatusHref` rather than from a `search` prop. `<Link to search>`
 * would work and would give the encoding rule TWO implementations — one here and one in
 * `workflowLaunch.ts`, which is the module the executions route's parameter name is pinned in
 * and the one the tests assert. One producer, so a rename of `?executionId=` has one place to
 * fail.
 *
 * ## `role="status"`, and the mounting rule this component does NOT own
 *
 * A live region that mounts together with its first message is not announced by most screen
 * readers — the announcement comes from a mutation observed on an EXISTING region — which is
 * the trap a review found on the re-adopt surface. So the wrapper here is always
 * present and only its contents change.
 *
 * Whether this component is mounted at all is `EntityViewRoute`'s decision, not this file's:
 * a page that offers no workflow action mounts no region, because a live region for a launch
 * that cannot happen here is still something rendered for an empty slot set. The a11y
 * property survives that gate by construction — the menus and the gate read the same
 * `summary.actionSlots`, so no control that could produce a message can exist while the
 * region does not — and the argument lives in the route beside the condition. An earlier
 * version of this docstring claimed the region was in the tree from first render, which the
 * gate had already made false.
 *
 * `aria-live` is implicit in `role="status"` (polite), which is right: a launch confirmation
 * must not interrupt whatever the reader is reading. A REFUSAL is also `polite` rather than
 * `assertive`, because the reader initiated the action and is looking at it — an assertive
 * interruption is for something they did not ask for.
 */

import { Link } from '@/shared/components/navigation/spaceLinks';
import { CircleAlert, CircleCheck, X } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import { EXECUTION_STATUS_ROUTE, executionStatusHref } from './workflowLaunch';
import type { LaunchOutcome } from './useWorkflowLaunch';

/**
 * The **full literal** i18n key per refusal — never `` `...REFUSAL_${refusal}` ``.
 *
 * Decision 14's rule, and the same `Record<…, string>` shape `HeaderActions`'s
 * `UTILITY_KEY` uses: the literal is greppable so renaming the key in `entities.json`
 * surfaces this call site, and the exhaustive `Record` makes a new refusal member a type
 * error rather than a silent `undefined` label.
 */
const REFUSAL_KEY: Record<string, string> = {
  FORBIDDEN: 'VIEW_RENDERER.WORKFLOW.REFUSAL_FORBIDDEN',
  NOT_FOUND: 'VIEW_RENDERER.WORKFLOW.REFUSAL_NOT_FOUND',
  NOT_RUNNABLE: 'VIEW_RENDERER.WORKFLOW.REFUSAL_NOT_RUNNABLE',
  FAILED: 'VIEW_RENDERER.WORKFLOW.REFUSAL_FAILED',
};

interface WorkflowLaunchStatusProps {
  outcome: LaunchOutcome;
  onDismiss: () => void;
}

export function WorkflowLaunchStatus({ outcome, onDismiss }: WorkflowLaunchStatusProps) {
  const { t } = useI18n(['entities', 'common']);

  return (
    <div
      role="status"
      data-testid="workflow-launch-status"
      className={
        outcome.kind === 'idle'
          ? undefined
          : 'flex items-center gap-2 rounded-lg border border-[var(--surface-border)] bg-[var(--surface-bg)] px-3 py-2 text-[12.5px]'
      }
    >
      {outcome.kind === 'launching' ? (
        <>
          <Spinner size="sm" />
          <span data-testid="workflow-launch-pending">
            {t('VIEW_RENDERER.WORKFLOW.LAUNCHING', { label: outcome.label })}
          </span>
        </>
      ) : null}

      {outcome.kind === 'launched' ? (
        <>
          <CircleCheck aria-hidden="true" className="size-4 shrink-0 text-status-success-text" />
          <span data-testid="workflow-launch-confirmed">
            {/*
              "starting", not "started". The route returns 202 after ENQUEUEING through the
              pipeline's trigger worker, so the run may not exist yet — the id is pre-minted
              and deep-linkable, which is not the same as running.
            */}
            {t('VIEW_RENDERER.WORKFLOW.LAUNCHED', { label: outcome.label })}
          </span>
          {outcome.executionId ? (
            <Link
              to={executionStatusHref(outcome.executionId)}
              data-testid="workflow-launch-link"
              className="font-semibold text-accent hover:underline"
            >
              {t('VIEW_RENDERER.WORKFLOW.VIEW_EXECUTION')}
            </Link>
          ) : (
            /*
              No id means no deep link, and saying so is better than rendering a link to an
              unfiltered list: the launch DID happen, so the confirmation stands, and the
              reader is pointed at the surface rather than at a specific run.
            */
            <Link
              to={EXECUTION_STATUS_ROUTE}
              data-testid="workflow-launch-link-generic"
              className="font-semibold text-accent hover:underline"
            >
              {t('VIEW_RENDERER.WORKFLOW.VIEW_EXECUTIONS')}
            </Link>
          )}
        </>
      ) : null}

      {outcome.kind === 'refused' ? (
        <>
          <CircleAlert aria-hidden="true" className="size-4 shrink-0 text-status-error-text" />
          <span data-testid={`workflow-launch-refused-${outcome.refusal}`}>
            {t(REFUSAL_KEY[outcome.refusal] ?? REFUSAL_KEY.FAILED, { label: outcome.label })}
          </span>
        </>
      ) : null}

      {outcome.kind === 'launched' || outcome.kind === 'refused' ? (
        <Button
          variant="ghost"
          size="sm"
          onPress={onDismiss}
          aria-label={t('common:ACTIONS.DISMISS')}
          data-testid="workflow-launch-dismiss"
          className="ml-auto"
        >
          <X aria-hidden="true" className="size-3.5" />
        </Button>
      ) : null}
    </div>
  );
}
