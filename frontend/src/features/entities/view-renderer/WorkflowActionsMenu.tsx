/**
 * `WorkflowActionsMenu` — the ONE way a workflow action is offered.
 *
 * All four placements render through this component. That is deliberate and it is the main
 * structural decision of the story: the UX contract describes four *containers* (header
 * cluster, section toolbar, per-row overflow, selection toolbar) and ONE *affordance*, and
 * building the affordance four times is how four menus end up with four different empty
 * states, four escaping decisions and four accessibility bugs.
 *
 * What the placements differ in is only the trigger's shape, which is a prop:
 *
 * | placement | trigger |
 * |---|---|
 * | `header` | `▶ Run workflow ▾` — a labelled button in the header cluster |
 * | `section` | `▶ Run workflow ▾` — the same, in the section heading cluster |
 * | `row` | `⋯` — icon-only, per row |
 * | `selection` | `▶ Run workflow ▾` — in the selection toolbar |
 *
 * ## Empty renders NOTHING — not an empty menu, not a disabled button
 *
 * The AC says "empty slots render nothing", and this is where that is enforced once for
 * every placement. `slots.length === 0` returns `null` before anything mounts. A disabled
 * trigger was the rejected alternative: a disabled control states "you may not do this",
 * which is a claim about permission, and the server withheld the slot for reasons that are
 * none of the reader's business (see `domain/action_slots.py`).
 *
 * ## Nothing here evaluates a permission
 *
 * `slots` is already the server's effective set. This component does not read
 * `summary.actions`, does not look at the definition, and has no capability prop. If it was
 * handed a slot, the slot is offered.
 */

import { EllipsisVertical, Play } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Menu, MenuItem } from '@/shared/components/ui/primitives';
import type { ContextSummaryActionSlot } from '../api';
import { slotKey, slotLabel } from './actionSlots';

export type WorkflowMenuTrigger = 'labelled' | 'overflow';

interface WorkflowActionsMenuProps {
  /** The server-evaluated slots for THIS container. Empty renders nothing. */
  slots: readonly ContextSummaryActionSlot[];
  /** Called with the activated slot. The caller supplies the placement context. */
  onLaunch: (slot: ContextSummaryActionSlot) => void;
  /** `overflow` is the icon-only `⋯` used per row; everything else is labelled. */
  trigger?: WorkflowMenuTrigger;
  /**
   * Test-id stem, so a page with a header menu, three section toolbars and forty rows has
   * forty-four distinguishable triggers. Required rather than defaulted: a default would
   * silently collide the moment a second placement mounted.
   */
  testId: string;
  /** Disables the trigger (a selection toolbar with nothing selected). */
  isDisabled?: boolean;
}

export function WorkflowActionsMenu({
  slots,
  onLaunch,
  trigger = 'labelled',
  testId,
  isDisabled = false,
}: WorkflowActionsMenuProps) {
  const { t } = useI18n('entities');

  // Nothing offered, nothing drawn. Before any hook-bearing child mounts.
  if (slots.length === 0) return null;

  const label = t('VIEW_RENDERER.RUN_WORKFLOW');

  return (
    <Menu
      aria-label={label}
      placement="bottom end"
      menuChildren={
        <>
          {slots.map((slot) => (
            <MenuItem
              key={slotKey(slot)}
              id={slotKey(slot)}
              data-testid={`${testId}-item-${slot.slotId}`}
              onAction={() => onLaunch(slot)}
            >
              {/* Author-entered label as plain-text children — React escapes it at the
                  component boundary and it appears as entered. */}
              {slotLabel(slot)}
            </MenuItem>
          ))}
        </>
      }
    >
      <Button
        variant="ghost"
        size="sm"
        isDisabled={isDisabled}
        // Icon-only triggers carry the name on the control; labelled ones already have
        // visible text, and duplicating it in `aria-label` would make the accessible name
        // and the visible label two things to keep in step.
        aria-label={trigger === 'overflow' ? label : undefined}
        data-testid={testId}
        className={
          trigger === 'overflow' ? 'text-[11px] font-bold' : 'gap-1.5 text-[11px] font-bold'
        }
      >
        {trigger === 'overflow' ? (
          <EllipsisVertical aria-hidden="true" className="size-4" />
        ) : (
          <>
            <Play aria-hidden="true" className="size-3.5" />
            {label}
          </>
        )}
      </Button>
    </Menu>
  );
}
