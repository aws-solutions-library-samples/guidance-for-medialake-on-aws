/**
 * `HeaderActions` — the right-aligned actions cluster on the page header row.
 *
 * Three affordances, three different gates:
 *
 * | Affordance | Gate |
 * |---|---|
 * | `⊞ Explore graph` | `graph.enabled && graph.launchPoints.headerAction` (presentation config only) **AND** something that can honour the press |
 * | `▶ Run workflow ▾` | ≥1 slot in `summary.actionSlots` at `placement: header` |
 * | `⋯` overflow | none — a STANDING element |
 *
 * ## The graph button's second term, and why it exists
 *
 * For the length of this epic `⊞ Explore graph` rendered on the config flags alone:
 * `EntityViewRoute` passed no `onExploreGraph`, so a press fell through to a logged
 * intent and the button opened nothing (verified). That is the
 * one outcome this renderer refuses, and the change that built the flag that answers it then
 * used it to hide its OWN button while leaving this one shipped.
 *
 * So the button now also requires a surface: `ViewSurface.graphLaunch.available` — the
 * SAME boolean the `graph-launcher` section reads, taken from the same provider rather
 * than from a second prop, so the two launch points cannot disagree about whether a
 * graph exists. `onExploreGraph` still satisfies the term on its own, because a caller
 * passing a handler IS a surface that honours the press.
 *
 * Hidden rather than disabled, matching the launcher: a disabled control in an actions
 * cluster states "you may not do this", which is a claim about permission, and the graph
 * block carries no permissions at all. The cluster does not go empty either — the `⋯`
 * utilities are standing.
 *
 * ## Why `⋯` is never conditional
 *
 * It carries the platform page utilities — Copy link · Refresh data · Report an
 * issue — which is precisely what resolves the no-empty-chrome tension: the
 * cluster always has something in it, so an unbound page does not render an empty
 * toolbar, and a bound one does not need a second container to appear. Slot-bound
 * secondary actions append BELOW a divider (DESIGN), so the standing utilities keep
 * a stable position no matter what a definition binds.
 *
 * ## The workflow menu's gate CHANGED, and the change is the point
 *
 * It used to be `boundHeaderWorkflows(body).length > 0 && summary.actions.runWorkflow` —
 * the DEFINITION decided which items to draw and one tenant-wide boolean decided whether to
 * draw them. That combination renders a menu item for a workflow that was deleted last
 * week, because the boolean only says "this tenant has *some* live workflow". That must
 * never happen.
 *
 * The menu is now built from `summary.actionSlots` — the server's per-slot effective set
 * (platform authz ∩ the author's visibility rules ∩ workflow existence). The definition is
 * no longer consulted here at all, so a withheld slot cannot be drawn by construction
 * rather than by a second gate remembering to hide it.
 *
 * `body` is still a prop, because the graph launcher's gate is genuinely a definition fact
 * (`graph.enabled` / `graph.launchPoints.headerAction`) with no server evaluation behind it.
 *
 * ## What this does NOT do, on purpose
 *
 * - **It does not own the launch outcome.** It calls {@link ViewSurface.launchWorkflow} and
 *   the page's one `WorkflowLaunchStatus` region reports what happened — a menu closes on
 *   select, so a confirmation owned by this component would be unmounted before it rendered.
 *   {@link onLaunchWorkflow} remains as an override seam for a host with its own launcher.
 * - **It does not open the graph modal.** The graph modal owns that, and until it is mounted there is
 *   no surface, so the affordance is not rendered — see below. {@link onExploreGraph}
 *   remains the seam for a caller that has its own.
 * - **It does not evaluate permissions.** Every gate reads something the server put in
 *   the summary: a boolean in `actions`, or a slot's presence in `actionSlots`.
 *
 * Composed from `primitives/Menu` — the only `MenuTrigger` user in primitives, and
 * the one that already ships `MenuItem`'s `variant` and `MenuSeparator`.
 */

import { EllipsisVertical, History, Network } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button, Menu, MenuItem, MenuSeparator, toast } from '@/shared/components/ui/primitives';
import { useShowEntityMetadata, useCardPreferencesActions } from '@/stores/cardPreferencesStore';
import type { ContextSummary, ContextSummaryActionSlot } from '../api';
import { slotsForPlacement } from './actionSlots';
import { shouldRenderGraphLauncher } from './headerAffordances';
import type { ViewDefinitionBody } from './types';
import { useViewSurface } from './ViewSurfaceContext';
import { WorkflowActionsMenu } from './WorkflowActionsMenu';

interface HeaderActionsProps {
  entityId: string;
  body: ViewDefinitionBody | null | undefined;
  summary?: ContextSummary;
  /**
   * Override seam for a host with its own launcher. When absent the press goes to
   * {@link ViewSurface.launchWorkflow}, which is what `EntityViewRoute` provides.
   */
  onLaunchWorkflow?: (slot: ContextSummaryActionSlot) => void;
  /**
   * Graph-modal seam. Called when `⊞ Explore graph` is activated.
   *
   * When absent, the press goes to {@link ViewSurface.openGraph} and the button renders
   * only while {@link GraphLaunchState.available} — see the module doc. Passing this is
   * therefore also how a caller with its own graph surface keeps the button.
   */
  onExploreGraph?: () => void;
}

/** The `⋯` menu's standing platform utilities, in the design system's order. */
const PLATFORM_UTILITIES = ['COPY_LINK', 'REFRESH_DATA', 'REPORT_ISSUE'] as const;

type PlatformUtility = (typeof PLATFORM_UTILITIES)[number];

/**
 * The **full literal** i18n key per utility — never `` `VIEW_RENDERER.UTILITY_${id}` ``.
 *
 * This is `HeaderBadges`'s `STATUS_KEY` / `ORIGIN_KEY` shape, and this
 * file is where the same change reintroduced the trap that shape forbids (found in
 * review). What the literal buys, precisely:
 *
 * - **grep and rename.** `VIEW_RENDERER.UTILITY_COPY_LINK` now appears verbatim in
 *   source, so renaming the key in `entities.json` surfaces this call site instead of
 *   shipping a raw key on screen.
 * - **exhaustiveness.** `Record<PlatformUtility, string>` makes a new utility a type
 *   error rather than a silent `undefined` label.
 *
 * What it does NOT buy, recorded so nobody assumes otherwise: the pre-commit hook's
 * matcher is `t('LITERAL')` — it requires the string INSIDE the `t(` call — so
 * `t(UTILITY_KEY[id])` is still not statically verified by it. That is a property of
 * the hook and is equally true of `HeaderBadges`'s records; the locale-parity half of
 * the hook covers these keys either way.
 */
const UTILITY_KEY: Record<PlatformUtility, string> = {
  COPY_LINK: 'VIEW_RENDERER.UTILITY_COPY_LINK',
  REFRESH_DATA: 'VIEW_RENDERER.UTILITY_REFRESH_DATA',
  REPORT_ISSUE: 'VIEW_RENDERER.UTILITY_REPORT_ISSUE',
};

export function HeaderActions({
  entityId,
  body,
  summary,
  onLaunchWorkflow,
  onExploreGraph,
}: HeaderActionsProps) {
  const { t } = useI18n('entities');
  // Detail-view card metadata visibility — a page-scoped preference, separate from
  // the entities LIST page's `showMetadata`, so hiding details here does not change
  // the list grid. The section card grids read it through their CardConfigProvider.
  const showCardMetadata = useShowEntityMetadata();
  const { toggleEntityMetadata } = useCardPreferencesActions();
  // The page's graph surface, read from the SAME place the `graph-launcher` section
  // reads it. `PageHeaderRow` renders inside `ViewSurfaceProvider`, and outside one the
  // inert default reports `available: false` — which is the honest answer there.
  const {
    graphLaunch,
    openGraph,
    launchWorkflow,
    openActivity,
    refreshData,
    trashEntity,
    eraseEntity,
    mergeEntity,
    editEntity,
    linkRelationship,
    designPage,
  } = useViewSurface();

  // The server's effective set for this placement — never the definition's list.
  const workflows = slotsForPlacement(summary, 'header');
  // Placed by the definition AND openable: an explicit handler, or a mounted surface.
  const showGraph =
    shouldRenderGraphLauncher(body) && (onExploreGraph !== undefined || graphLaunch.available);

  const launch = (slot: ContextSummaryActionSlot) => {
    if (onLaunchWorkflow) {
      onLaunchWorkflow(slot);
      return;
    }
    // A header slot's payload is the page entity and nothing else (Rule: header = entity).
    launchWorkflow(slot, { placement: 'header' });
  };

  /*
    No logged-intent fallback here, and none on the workflow seam either any more.
    `showGraph` already requires an explicit handler or an available surface, and
    `launchWorkflow` is a real launch now — a fallback that logged instead of
    acting is exactly how the graph button stayed inert for an epic.
  */
  const exploreGraph = onExploreGraph ?? openGraph;

  const runUtility = (utility: PlatformUtility) => {
    logger.info('[EntityView] header utility activated', { entityId, utility });
    if (utility === 'COPY_LINK') {
      void navigator.clipboard
        ?.writeText(window.location.href)
        .then(() => toast.success(t('VIEW_RENDERER.LINK_COPIED')))
        .catch(() => toast.error(t('VIEW_RENDERER.LINK_COPY_FAILED')));
    } else if (utility === 'REFRESH_DATA') {
      refreshData?.();
    }
  };

  return (
    <div data-testid="entity-view-header-actions" className="flex shrink-0 items-center gap-1.5">
      {showGraph ? (
        <Button
          variant="ghost"
          size="sm"
          onPress={exploreGraph}
          data-testid="header-action-graph"
          className="gap-1.5 text-[11px] font-bold"
        >
          <Network aria-hidden="true" className="size-3.5" />
          {t('VIEW_RENDERER.EXPLORE_GRAPH')}
        </Button>
      ) : null}

      {openActivity ? (
        <Button
          variant="ghost"
          size="sm"
          onPress={() => openActivity()}
          data-testid="header-action-activity"
          className="gap-1.5 text-[11px] font-bold"
        >
          <History aria-hidden="true" className="size-3.5" />
          {t('VIEW_RENDERER.PROVENANCE_AND_ACTIVITY')}
        </Button>
      ) : null}

      {/*
        ONE menu collecting every offered header trigger — never N buttons.
        Renders nothing at all when the server offered none, which is the AC's "empty slots
        render nothing": no empty toolbar (the `⋯` utilities are standing) and no disabled
        control claiming a permission the server never spoke about.
      */}
      <WorkflowActionsMenu
        slots={workflows}
        onLaunch={launch}
        testId="header-action-run-workflow"
      />

      {/* STANDING — never conditional. See the module doc. */}
      <Menu
        aria-label={t('VIEW_RENDERER.MORE_ACTIONS')}
        placement="bottom end"
        menuChildren={
          <>
            {/*
              Card-detail visibility — a view-level display preference, so it leads the
              menu above the platform utilities and is separated from them. It toggles
              `entityFields.showEntityMetadata`, which every section card grid reads
              through its CardConfigProvider; the type badge and playable-media
              affordances stay either way (identification/navigation, not detail),
              matching how the entities list card keeps its type chip when details are off.
            */}
            <MenuItem
              id="toggle-card-details"
              data-testid="header-utility-toggle-card-details"
              onAction={toggleEntityMetadata}
            >
              {t(
                showCardMetadata
                  ? 'VIEW_RENDERER.TOGGLE_CARD_DETAILS_HIDE'
                  : 'VIEW_RENDERER.TOGGLE_CARD_DETAILS_SHOW'
              )}
            </MenuItem>
            <MenuSeparator />
            {/*
              Changing the entity itself: its name and aliases, and its links. These lead
              the entity actions because they are the common ones; the destructive ones
              follow. Each is absent when the caller may not do it.
            */}
            {editEntity ? (
              <MenuItem id="edit" data-testid="header-utility-EDIT" onAction={editEntity}>
                {t('VIEW_RENDERER.UTILITY_EDIT')}
              </MenuItem>
            ) : null}
            {linkRelationship ? (
              <MenuItem id="link" data-testid="header-utility-LINK" onAction={linkRelationship}>
                {t('VIEW_RENDERER.UTILITY_LINK')}
              </MenuItem>
            ) : null}
            {designPage ? (
              <MenuItem id="design" data-testid="header-utility-DESIGN" onAction={designPage}>
                {t('VIEW_RENDERER.UTILITY_DESIGN_PAGE')}
              </MenuItem>
            ) : null}
            {openActivity ? (
              <MenuItem
                id="activity"
                data-testid="header-utility-ACTIVITY"
                onAction={() => openActivity('activity')}
              >
                {t('VIEW_RENDERER.UTILITY_ACTIVITY')}
              </MenuItem>
            ) : null}
            {trashEntity ? (
              <MenuItem
                id="trash"
                data-testid="header-utility-TRASH"
                onAction={trashEntity}
                variant="danger"
              >
                {t('VIEW_RENDERER.UTILITY_TRASH')}
              </MenuItem>
            ) : null}
            {mergeEntity ? (
              <MenuItem
                id="merge"
                data-testid="header-utility-MERGE"
                onAction={mergeEntity}
                variant="danger"
              >
                {t('VIEW_RENDERER.UTILITY_MERGE')}
              </MenuItem>
            ) : null}
            {eraseEntity ? (
              <MenuItem
                id="erase"
                data-testid="header-utility-ERASE"
                onAction={eraseEntity}
                variant="danger"
              >
                {t('VIEW_RENDERER.UTILITY_ERASE')}
              </MenuItem>
            ) : null}
            {PLATFORM_UTILITIES.map((utility) => (
              <MenuItem
                key={utility}
                id={utility}
                data-testid={`header-utility-${utility}`}
                onAction={() => runUtility(utility)}
              >
                {t(UTILITY_KEY[utility])}
              </MenuItem>
            ))}
            {/*
              DESIGN: slot-bound secondary actions append BELOW A DIVIDER, so the
              standing utilities keep a stable position no matter what a definition
              binds. Nothing goes there in v1 — `actionType` has one member and
              header-placement triggers get their own menu — and the divider is
              deliberately NOT rendered rather than rendered with a placeholder
              under it: a "you may not run this" row would advertise an affordance
              the server declined to offer, which is the opposite of fail-closed.
            */}
          </>
        }
      >
        <Button
          variant="ghost"
          size="sm"
          aria-label={t('VIEW_RENDERER.MORE_ACTIONS')}
          data-testid="header-action-overflow"
          className="text-[11px] font-bold"
        >
          <EllipsisVertical aria-hidden="true" className="size-4" />
        </Button>
      </Menu>
    </div>
  );
}
