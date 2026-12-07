/**
 * The actions group: workflow rows at header AND section scope, and the graph row that is
 * not one.
 *
 * ## All four placements are authorable
 *
 * At first this group was header-only, and correctly so: nothing drew a
 * `section`, `row` or `selection` slot, so an "Add action" button at section scope would
 * have created a row that validated, saved, counted against nothing and never appeared on a
 * page. The group said so per row and suppressed the button.
 *
 * All four placements now ship — the section toolbar in the section frame's heading
 * cluster, a per-row `⋯` overflow in the two table components, a checkbox + selection
 * toolbar on the asset components — so the header-only claim became FALSE, and the hint
 * beside each non-header row was telling authors the opposite of the truth. Both are gone.
 *
 * ## The placement offered is the one the publish gate will accept
 *
 * `authorablePlacementsFor(component)` narrows the choice to what the section can actually
 * hold: `section` everywhere, `row` only where `ComponentContract.offers_rows` admits it
 * (ENTITYVIEW-039), `selection` only on an asset component (ENTITYVIEW-017). So the two
 * containment rules cannot be authored INTO a body from this surface at all — a refusal an
 * author never sees is better than one they have to decode from a findings panel.
 *
 * `relationship-contextual` is deliberately not offered: the contract RESERVES it, the
 * runtime withholds it, and nothing draws it.
 *
 * ## The v1 authoring scope, and why it is this narrow
 *
 * An action slot's contract is `{placement, actionType, workflowId, label?, sectionId?}`
 * plus three RESERVED keys the schema accepts and nothing evaluates. So:
 *
 * - **`label` is editable** — the one presentational field that exists.
 * - **there is no `icon` anywhere.** Not in the contract, not in `HeaderActions`, which
 *   renders `action.label || action.workflowId` as plain text. "Icon derived" describes a
 *   renderer that does not derive one, so this form offers no icon control rather than
 *   storing a key nothing reads.
 * - **`visibilityRules` and `confirmation` are not authorable**, exactly as the contract's
 *   own preamble says. Offering a confirmation toggle would store a promise no reader
 *   keeps — and worse, the runtime now WITHHOLDS a slot carrying either
 *   (`action_slots.WITHHELD_RESERVED_RULES`), so authoring one would produce a saved action
 *   that is never offered.
 * - **`workflowId` is typed, not picked.** Still no workflow catalogue on either side: the
 *   server's `known_workflow_ids` remains `None` (the drift work built the projection but left
 *   the rule advisory — an event-fed projection with no backfill cannot answer "is this id
 *   absent from the whole set"), and no frontend endpoint lists workflows. The action-slots work does
 *   settle the identity question the earlier note hedged on — the definition contract calls
 *   `workflowId` a "Pipelines-domain workflow id" and the launch posts to
 *   `pipelines/{workflowId}/executions` — so a picker is now a missing FEATURE rather than
 *   an unfounded guess. It needs an internal "list this tenant's workflow ids" route that
 *   does not exist; filed.
 *
 * ## The graph row is NOT an action slot
 *
 * The design calls for a "non-removable graph row at section scope". In the contract the
 * section-scope graph launch is not a slot at all: it is a `graph-launcher` COMPONENT plus
 * `graph.launchPoints.launcherSection`. So the row here is a read-only readout of that
 * pair, non-removable because there is nothing to remove — and it links the author to the
 * view-scope form that owns the toggle, instead of duplicating the control in two places
 * where the two copies could disagree.
 */

import { useI18n } from '@/i18n';
import { useMemo } from 'react';
import { Button, Input, Select, SelectItem } from '@/shared/components/ui/primitives';
import { usePipelines } from '@/features/pipelines/api';
import type { ViewActionSlot, ViewDefinitionBody } from '@/features/entities/view-renderer';
import { actionsOf, type ActionSlotPlacement } from '../../model/composition';
import { authorablePlacementsFor } from '../../model/componentCapabilities';
import { Group, Hint } from './InspectorControls';

export type ActionsScope =
  { kind: 'header' } | { kind: 'section'; sectionId: string; component: string };

export interface ActionsGroupProps {
  body: ViewDefinitionBody;
  /** `header` authors the page-level rows; a section id reads that section's. */
  scope: ActionsScope;
  onAddAction: (placement: ActionSlotPlacement, sectionId?: string) => void;
  onSetAction: (index: number, patch: { workflowId?: string; label?: string | null }) => void;
  onRemoveAction: (index: number) => void;
}

export function ActionsGroup({
  body,
  scope,
  onAddAction,
  onSetAction,
  onRemoveAction,
}: ActionsGroupProps) {
  const { t } = useI18n('entities');
  /*
    Every placement this section can legally hold. At header scope that is the one page-level
    placement; at section scope it is `section` plus whatever the component admits, so the
    two containment rules (017 / 039) cannot be authored into a body from here.
  */
  const placements: readonly ActionSlotPlacement[] =
    scope.kind === 'header' ? ['header'] : authorablePlacementsFor(scope.component);
  const rows = actionsOf(body)
    .map((slot, index) => ({ slot, index }))
    .filter((entry) => matches(entry.slot, scope));

  const graphRow =
    scope.kind === 'section' && scope.component === 'graph-launcher'
      ? {
          enabled: body.graph?.enabled === true,
          placed: body.graph?.launchPoints?.launcherSection === true,
        }
      : null;

  return (
    <Group title={t('VIEW_BUILDER.INSPECTOR.ACTIONS_GROUP')}>
      {graphRow !== null ? (
        <div
          className="rounded border border-[var(--surface-border)] bg-[var(--surface-bg)] px-1.5 py-1"
          data-testid="inspector-action-graph-row"
          data-graph-placed={graphRow.placed ? 'true' : 'false'}
        >
          <p className="text-[10px] text-text">{t('VIEW_BUILDER.INSPECTOR.GRAPH_ROW')}</p>
          <Hint testId="inspector-action-graph-note">
            {graphRow.enabled && graphRow.placed
              ? t('VIEW_BUILDER.INSPECTOR.GRAPH_ROW_ON')
              : t('VIEW_BUILDER.INSPECTOR.GRAPH_ROW_OFF')}
          </Hint>
        </div>
      ) : null}

      {rows.length === 0 ? (
        <Hint testId="inspector-actions-empty">
          {t(
            scope.kind === 'header'
              ? 'VIEW_BUILDER.INSPECTOR.NO_ACTIONS'
              : 'VIEW_BUILDER.INSPECTOR.NO_SECTION_ACTIONS'
          )}
        </Hint>
      ) : (
        <ul className="space-y-2" data-testid="inspector-actions">
          {rows.map(({ slot, index }) => (
            <li
              key={index}
              className="space-y-1 rounded border border-[var(--surface-border)] bg-[var(--surface-bg)] p-1.5"
              data-testid={`inspector-action-${index}`}
            >
              {/* The workflow is one of the tenant's pipelines, chosen by name. This
                  was a free-text id while no workflow catalogue existed (see
                  `addActionSlot`); the pipelines list is that catalogue. */}
              <div data-testid={`inspector-action-workflow-${index}`}>
                <WorkflowPicker
                  value={slot.workflowId}
                  onChange={(workflowId) => onSetAction(index, { workflowId })}
                  label={t('VIEW_BUILDER.INSPECTOR.WORKFLOW_ID_FIELD')}
                  placeholder={t('VIEW_BUILDER.INSPECTOR.WORKFLOW_PLACEHOLDER')}
                />
              </div>
              <Input
                label={t('VIEW_BUILDER.INSPECTOR.ACTION_LABEL_FIELD')}
                value={slot.label ?? ''}
                onChange={(value: string) => onSetAction(index, { label: value })}
                data-testid={`inspector-action-label-${index}`}
              />
              {slot.label === undefined || slot.label === '' ? (
                <Hint testId={`inspector-action-label-fallback-${index}`}>
                  {t('VIEW_BUILDER.INSPECTOR.ACTION_LABEL_FALLBACK')}
                </Hint>
              ) : null}
              {/*
                Said per row, not once for the group: a section's slots can be a mix of
                placements, and whether anything draws one is a fact about the SLOT.

                Narrowed to the placements that genuinely draw nothing —
                `relationship-contextual`, which the contract RESERVES and the runtime
                withholds. Until this story the same hint fired for every non-header slot,
                which meant the product told an author that `section`, `row` and `selection`
                never appear on a page at the moment they all did.
              */}
              {UNDRAWN_PLACEMENTS.has(slot.placement) ? (
                <Hint testId={`inspector-action-inert-${index}`}>
                  {t('VIEW_BUILDER.INSPECTOR.ACTION_INERT', { placement: slot.placement })}
                </Hint>
              ) : null}
              <Button
                variant="ghost"
                onPress={() => onRemoveAction(index)}
                data-testid={`inspector-action-remove-${index}`}
              >
                {t('VIEW_BUILDER.INSPECTOR.REMOVE_ACTION')}
              </Button>
            </li>
          ))}
        </ul>
      )}

      {/*
        One button per legal placement rather than one button and a placement picker: the set
        is at most three, the words ARE the choice, and a picker would let an author select a
        placement and then discover the section cannot hold it.
      */}
      {placements.map((placement) => (
        <Button
          key={placement}
          variant="ghost"
          onPress={() =>
            // One arg at header scope, deliberately: the page-level placement has no owning
            // section, and passing an explicit `undefined` would make the call site's shape
            // depend on a branch rather than on the placement.
            scope.kind === 'section'
              ? onAddAction(placement, scope.sectionId)
              : onAddAction(placement)
          }
          data-testid={
            placement === 'header' ? 'inspector-action-add' : `inspector-action-add-${placement}`
          }
        >
          {t(ADD_ACTION_KEY[placement])}
        </Button>
      ))}
      <Hint testId="inspector-actions-scope-note">
        {t(
          scope.kind === 'header'
            ? 'VIEW_BUILDER.INSPECTOR.ACTIONS_SCOPE_NOTE'
            : 'VIEW_BUILDER.INSPECTOR.ACTIONS_SECTION_SCOPE_NOTE'
        )}
      </Hint>
    </Group>
  );
}

/**
 * Placements nothing draws, so a row carrying one gets the inert hint.
 *
 * A SET rather than a `=== 'relationship-contextual'` comparison, so widening it is a data
 * change — and so the one placement in it is named in exactly one place.
 */
const UNDRAWN_PLACEMENTS: ReadonlySet<string> = new Set(['relationship-contextual']);

/**
 * The **full literal** i18n key per placement — never `` `...ADD_ACTION_${placement}` ``.
 *
 * Decision 14's rule (see `HeaderActions`'s `UTILITY_KEY`): the literal is greppable so a
 * rename in `entities.json` surfaces this call site, and the exhaustive `Record` makes a new
 * placement a type error rather than a silent `undefined` button label.
 */
const ADD_ACTION_KEY: Record<ActionSlotPlacement, string> = {
  header: 'VIEW_BUILDER.INSPECTOR.ADD_ACTION',
  section: 'VIEW_BUILDER.INSPECTOR.ADD_SECTION_ACTION',
  row: 'VIEW_BUILDER.INSPECTOR.ADD_ROW_ACTION',
  selection: 'VIEW_BUILDER.INSPECTOR.ADD_SELECTION_ACTION',
};

function matches(slot: ViewActionSlot, scope: ActionsScope): boolean {
  if (scope.kind === 'header') return slot.placement === 'header';
  // `row` and `selection` slots are owned by the same section and are shown beside its
  // `section` slots, because they are the same author's list — the placement is a detail of
  // WHERE the button lands, not of who owns it.
  return slot.sectionId === scope.sectionId;
}

/**
 * Pick the pipeline a workflow-trigger action runs, by name.
 *
 * A `workflowId` the list does not contain — a pipeline deleted since the view was
 * authored, or one the author cannot see — stays selectable under its raw id, so
 * opening the inspector never silently blanks an existing action. The publish gate
 * still refuses an empty id (`minLength: 1`), unchanged.
 */
function WorkflowPicker({
  value,
  onChange,
  label,
  placeholder,
}: {
  value: string;
  onChange: (workflowId: string) => void;
  label: string;
  placeholder: string;
}) {
  // The route pages at 20 by default and caps at 100; ask for the cap so a tenant
  // with more than one default page can still pick its later pipelines. Beyond 100
  // the picker needs search/paging (follow-up); the unlisted-id fallback keeps an
  // existing selection visible either way.
  const { data: pipelines, isLoading } = usePipelines({ pageSize: 100 });

  const items = useMemo(() => {
    const listed = (Array.isArray(pipelines) ? pipelines : []).map((p) => ({
      id: p.pipelineId,
      name: p.name,
    }));
    if (value && !listed.some((item) => item.id === value)) {
      return [{ id: value, name: value }, ...listed];
    }
    return listed;
  }, [pipelines, value]);

  return (
    <Select
      label={label}
      items={items}
      selectedKey={value || null}
      onSelectionChange={(key) => {
        if (key !== null) onChange(key);
      }}
      placeholder={placeholder}
      isDisabled={isLoading}
    >
      {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
    </Select>
  );
}
