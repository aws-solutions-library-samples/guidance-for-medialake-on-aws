/**
 * EntityViewRoute — the flag-on entry point for the entity-detail route.
 *
 * ## The page-open fan-out
 *
 * Three independent `useQuery` calls in ONE render pass — resolution ∥ entity
 * payload ∥ context summary. None is `enabled`-gated on another query's *result*,
 * which is what "waterfalls banned" actually means. `useQueries` is not used
 * here: it is for the *dynamic* per-section fan-out where the list length is
 * data-dependent; three fixed reads are three hooks, matching the codebase idiom.
 *
 * The one real obstacle is that resolution needs `entityTypeId` and the entity
 * type lives on the entity payload. The approach taken (option 2 of the two the
 * design allowed — the preferred one):
 *
 * > **Read `entityTypeId` synchronously off the React Query cache** with
 * > `getQueryData(entityKeys.detail(entityId))` during render, so on a primed
 * > navigation path all three reads fire in the same tick with no ordering
 * > dependency between them.
 *
 * The cache read is not a query, so it cannot be a waterfall: it is a
 * synchronous value available before the first fetch is issued.
 *
 * **Which paths are actually primed** (`entityKeys.list(filters)` and
 * `entityKeys.detail(id)` are disjoint keys — a list fetch does not populate a
 * detail entry by itself, so this had to be made true rather than assumed):
 *
 * - the ordinary list→detail click, because `useEntities` now seeds
 *   `entityKeys.detail(id)` for every row it maps (`seedEntityDetailCache`);
 * - post-mutation, via `useCreateEntity` / `useUpdateEntity` `onSuccess`;
 * - a same-session revisit while the entry is still inside `gcTime`;
 * - a pivot off the legacy screen, which reads the same detail query.
 *
 * **Which paths are cold:** a deep link or hard refresh, and a cross-feature
 * pivot that never touched the entity list (asset detail → Open entity). There
 * the type is genuinely unknown at first paint and resolution necessarily
 * follows the two id-only reads — the *type-unknown* second wave the design
 * explicitly permits, pinned as such rather than hidden.
 *
 * **Sections are the only INTENTIONAL second wave.** They cannot be anything
 * else: which sections exist, and therefore which section reads to issue, is
 * data the resolved definition carries. Pinned by
 * `__tests__/EntityViewRoute.parallel.test.tsx`.
 *
 * ## The other behaviours worth naming
 *
 * - **Fallback.** `rung === 'fallback'` (equivalently `body === null`) → the
 *   DEFAULT PAGE: a definition generated from what the entity holds
 *   (`defaultView.ts`), drawn by this same shell. A resolution *error* takes the
 *   same path. `<LegacyEntityDetail/>` used to be this rung; it remains only as
 *   the floor for an entity that did not load at all (below).
 * - **An unresolvable entity type takes the fallback too.** When the entity type
 *   cannot be learned at all — both id-only reads failed (a stale link to a
 *   deleted entity, or a 403 on that record), or the entity came back with no
 *   type slug (`toEntity` maps an absent `entityTypeId` to `''` on purpose) —
 *   resolution is `enabled: false`, and a disabled React Query v5 query is
 *   permanently `status: 'pending'`. Spinning on the neutral shell forever would
 *   be a regression against the flag-OFF screen, which renders `DETAIL.NOT_FOUND`
 *   for exactly these inputs. So once BOTH id-only reads have settled with no
 *   usable type, the renderer degrades to the proven floor.
 * - **Version mismatch.** The context summary echoes the
 *   `{scope, version}` it was evaluated against. If that disagrees with the
 *   resolve response, a publish landed between the two reads and the definition
 *   is refetched EXACTLY once (a ref guard, so a still-moving version can never
 *   loop). What comes back is the CURRENT active definition: the resolve endpoint
 *   is version-LESS by design (`resolve_view.py` reads only `entityType` and
 *   ignores unknown query params), so `?version=N` is a cache-key discriminator,
 *   not a server selector — without a distinct URL and query key the
 *   reconciliation could be answered from the very cache entry that produced the
 *   mismatch. The renderer therefore converges on the current definition; it
 *   cannot "render the echoed version", and does not claim to.
 * - **A definition with nothing to show** (no sections, or every section
 *   `visible: false`) renders a designed empty state. The "never blank"
 *   discipline applies to the content region, not only to each section.
 * - **Duplicate section ids** are deduped, first occurrence wins, and the
 *   collision is logged. Neither the contract nor `definition_gate.py` enforces
 *   id uniqueness, so the API accepts a definition with two sections
 *   sharing an id — which would otherwise mean a React duplicate-key warning and
 *   two elements answering the same `data-testid` handle.
 * - **Nothing about a section is compiled in:** sections come from the
 *   resolved definition, so a newly published view changes the rendered page on
 *   the next load with no deployment.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import type { FetchStatus } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { LegacyEntityDetail } from '../components/LegacyEntityDetail';
import { CreateEntityDialog } from '../components/CreateEntityDialog';
import { LinkRelationshipDialog } from '../components/LinkRelationshipDialog';
import { MergeEntityDialog } from '../components/MergeEntityDialog';
import {
  entityKeys,
  useContextSummary,
  useDeleteEntity,
  useEntity,
  useRelationshipTypes,
  useResolvedView,
  type ContextSummary,
} from '../api';
import type { Entity } from '../types';
import { entityCardPlace } from '../model/entityCard';
import { ViewComposition } from './ViewComposition';
import { defaultViewBody } from './defaultView';
import { useNamespaceLabel } from './activity/useNamespaceLabel';
import { requiredRelationshipTypesOf, useViewComposition } from './compositionShape';
import { GraphModal } from './graph/GraphModal';
import { isGraphLauncherEnabledFor } from './support/supportSectionModel';
import { EntityAssetPickerPanel } from './metadata/EntityAssetPickerPanel';
import { EntityVersionHistoryPanel } from './metadata/EntityVersionHistoryPanel';
import { ViewSurfaceProvider, type AssetPickerTarget } from './ViewSurfaceContext';
import { EntityActivityPanel } from './activity/EntityActivityPanel';
import { isIdentityEntity } from './identity';
import { useEraseEntity } from '../api/lifecycle';
import { usePermission } from '@/authorization';
import { confirm, prompt } from '@/shared/components/feedback';
import { getEntityTrashRetentionDays } from '@/config/awsConfig';
import { toast } from '@/shared/components/ui/primitives';
import { rememberedTab, restorePanelFocus, type ActivityPanelTab } from './activity/panelState';
import { EntityLifecycleBanner } from '../components/EntityLifecycleBanner';
import { hasAnySlot } from './actionSlots';
import { isEntityWritable } from '../model/activityModel';
import { trashConfirmOptions } from '../model/trashConfirm';
import { useTrashedToast } from '../components/useTrashedToast';
import { useWorkflowLaunch } from './useWorkflowLaunch';
import { WorkflowLaunchStatus } from './WorkflowLaunchStatus';
import {
  markRegionComplete,
  markRegionStart,
  observeContentRegionLcp,
  trackResolutionRung,
  trackVersionMismatch,
  type ViewTelemetryContext,
} from './telemetry';
import type { ResolvedView } from './types';

/**
 * The entity type, read synchronously off the detail cache.
 *
 * This is the fan-out primer: a cache HIT means resolution can fire in the same
 * tick as the other two reads instead of waiting on the entity payload. A miss
 * returns `''`, which disables the resolution query until the type is learned —
 * the type-unknown cold-cache case.
 */
function usePrimedEntityTypeId(entityId: string): string {
  const queryClient = useQueryClient();
  const cached = queryClient.getQueryData<Entity>(entityKeys.detail(entityId));
  return cached?.entityTypeId ?? '';
}

/**
 * Whether an id-only read has said everything it is going to say.
 *
 * `isPending` alone is not enough: in React Query v5 a query that is disabled (or
 * has no observer able to fetch) sits at `status: 'pending'` with
 * `fetchStatus: 'idle'` FOREVER. That combination is "will never answer", so it
 * counts as settled. `'paused'` (offline, wants to fetch) is still in flight.
 */
/**
 * Whether an id-only read has said everything it is going to say.
 *
 * `isPending` alone is not enough, for two independent reasons.
 *
 * **A disabled query never leaves `pending`.** In React Query v5 a query that is
 * disabled (or has no observer able to fetch) sits at `status: 'pending'` with
 * `fetchStatus: 'idle'` FOREVER. That combination is "will never answer", so it
 * counts as settled. `'paused'` (offline, wants to fetch) is still in flight.
 *
 * **A refetch can put an answered read back to `pending`.** `fetchState` in
 * `query-core` clears `error` and resets `status` to `'pending'` on every fetch
 * of a query whose `data` is `undefined` — which a 404 guarantees. So a read that
 * HAS answered, with an error, looks indistinguishable from one that never has
 * for as long as any refetch is in flight. Answering "not settled" there is not a
 * cosmetic flicker; it was an unbounded request loop:
 *
 * 1. Both id-only reads error, so the route degrades to the Generic Fallback View.
 * 2. That screen reads the same entity query, so its mount subscribes a second
 *    observer and `retryOnMount` (default `true`) refetches the errored query.
 * 3. `fetchState` resets the status to `pending`, so this predicate said "not
 *    settled" and the route left the fallback branch for the neutral shell —
 *    unmounting the screen whose own mount had caused the refetch.
 * 4. The refetch failed, the status returned to `error`, and step 1 began again,
 *    one `GET /entities/{id}` per turn, paced only by the round trip.
 *
 * `errorUpdatedAt` / `dataUpdatedAt` are the durable evidence: the `fetch`
 * dispatch spreads the previous state and touches neither, so they are monotonic
 * for the life of the query and a refetch cannot retract what they record. They
 * are also per-query, so navigating to a different entity starts over by
 * construction — no latch to key or reset.
 *
 * Regression locks: `__tests__/notFoundStorm.test.tsx` and
 * `__tests__/notFoundRefetch.test.tsx`.
 */
function hasSettled(query: {
  isPending: boolean;
  fetchStatus: FetchStatus;
  dataUpdatedAt: number;
  errorUpdatedAt: number;
}): boolean {
  if (query.errorUpdatedAt > 0 || query.dataUpdatedAt > 0) return true;
  return !query.isPending || query.fetchStatus === 'idle';
}

/** Neutral shell: rendered while resolution is in flight, so nothing flashes. */
function RendererShell() {
  const { t } = useI18n('entities');
  return (
    <div className="p-6 text-text-secondary" data-testid="entity-view-shell">
      {t('VIEW_RENDERER.LOADING')}
    </div>
  );
}

/** Whether a resolution result means "use the Generic Fallback View". */
function isFallback(resolved: ResolvedView | undefined): boolean {
  return !resolved || resolved.rung === 'fallback' || resolved.body === null;
}

export interface EntityPanelState {
  /** `?panel=` — the open Provenance & activity tab, or `null` when closed. */
  panel: ActivityPanelTab | null;
  /** `?activity=` — the Activity row a link points at. */
  activity: string | null;
  onChange: (next: { panel: ActivityPanelTab | null; activity: string | null }) => void;
}

export function EntityViewRoute({
  entityId,
  panelState,
  onDesignPage,
}: {
  entityId: string;
  /** URL-backed panel state from the route; local state when absent (tests, embeds). */
  panelState?: EntityPanelState;
  /**
   * Opens the view builder for an entity type. Supplied by the route, which owns
   * navigation; absent (tests, embeds), "Design this page" is not offered.
   */
  onDesignPage?: (entityTypeId: string) => void;
}) {
  // --- The page-open fan-out: one render pass, three independent reads ----------
  const primedEntityTypeId = usePrimedEntityTypeId(entityId);
  const queryClient = useQueryClient();
  const entityQuery = useEntity(entityId);
  const summaryQuery = useContextSummary(entityId);
  const entity = entityQuery.data;
  const summary = summaryQuery.data;

  // Cache primer first (available before any fetch), then whichever of the two
  // parallel reads answers — both carry the type, so neither is a dependency.
  const entityTypeId = primedEntityTypeId || entity?.entityTypeId || summary?.entityType || '';

  // Both id-only reads have answered and neither yielded a type: nothing else is
  // coming, so the shell would spin forever (a disabled query never leaves
  // `pending`). See the module doc — this degrades to the proven floor instead.
  //
  // "Answered" is deliberately monotonic (see `hasSettled`): the fallback screen
  // reads the same entity query, so its own mount refetches it and momentarily
  // resets the status to `pending`. Re-deciding on that would unmount the screen
  // that caused it, and the two states traded places for as long as the page
  // stayed open — one request per turn.
  const isTypeUnresolvable =
    entityTypeId === '' && hasSettled(entityQuery) && hasSettled(summaryQuery);

  // One-shot reconciliation target. Non-null only after a detected mismatch,
  // and the ref guarantees it is armed at most once per mount.
  const [mismatch, setMismatch] = useState<Parameters<typeof trackVersionMismatch>[0] | null>(null);
  const reconcileVersion =
    mismatch?.refetched && typeof mismatch.echoedVersion === 'number'
      ? mismatch.echoedVersion
      : null;
  const {
    data: resolved,
    isPending: isResolutionPending,
    isError: isResolutionError,
  } = useResolvedView(entityTypeId, { version: reconcileVersion });

  // Deduped once per resolved definition rather than per render, so the
  // collision warning is not re-emitted on every re-render.
  // Sections, arrangement and partition all come from the shared composition hook, so
  // the builder's preview cannot derive them differently. See `ViewComposition`.

  /*
    Sections (deduped, visible-only), the arrangement and the partition all come from the
    SHARED composition hook, so the view builder's preview cannot derive them differently
    from the reader — the layout algebra is the part of this feature with the most rules
    in it, and two implementations of it would be two answers.

    The reader also leaves out a section whose only source is a relationship type this
    tenant does not publish (a platform page binding a package's contract on a tenant that
    never installed the package). The catalog read is the shared 5-minute one the
    relationship sections and the jump-chip badges already make, enabled only once a
    resolved definition holds such a section — so it is never a page-open read — and
    `undefined` until it has answered, which keeps every section until then.
  */
  /*
    The default page. Resolution answered and there is no designed view for this type (or
    resolution failed): the page is drawn from a definition GENERATED from what the entity
    holds, by the same shell as every designed page. See `defaultView.ts`.

    It needs the entity (its metadata), the summary (which relationship groups have rows)
    and the catalog (their headings). The first two are page-open reads already; the
    catalog is the shared 5-minute read every relationship section makes.
  */
  const onFallbackRung =
    entityTypeId !== '' && (isResolutionError || (!isResolutionPending && isFallback(resolved)));
  const needsRelationshipCatalog =
    onFallbackRung ||
    (resolved?.body?.sections ?? []).some(
      (section) => requiredRelationshipTypesOf(section).length > 0
    );
  const relationshipCatalog = useRelationshipTypes({ enabled: needsRelationshipCatalog });
  const publishedRelationshipTypes = relationshipCatalog.isSuccess
    ? new Set(relationshipCatalog.data.map((option) => option.id.trim().toLowerCase()))
    : undefined;
  const { t: tDefault } = useI18n('entities');
  const namespaceLabel = useNamespaceLabel({ enabled: onFallbackRung });
  const defaultEntity = onFallbackRung ? entity : undefined;
  const defaultSummary = onFallbackRung ? summary : undefined;
  const defaultCatalog = onFallbackRung ? relationshipCatalog.data : undefined;
  const defaultBody = useMemo(
    () =>
      onFallbackRung
        ? defaultViewBody({
            entityTypeId,
            entity: defaultEntity,
            summary: defaultSummary,
            relationshipTypes: defaultCatalog,
            labels: {
              otherDetails: tDefault('DETAIL.OTHER_METADATA'),
              assets: tDefault('VIEW_RENDERER.DEFAULT_PAGE.ASSETS'),
              relatedEntities: tDefault('VIEW_RENDERER.DEFAULT_PAGE.RELATED_ENTITIES'),
            },
            namespaceLabel,
          })
        : null,
    [
      onFallbackRung,
      entityTypeId,
      defaultEntity,
      defaultSummary,
      defaultCatalog,
      tDefault,
      namespaceLabel,
    ]
  );
  /** The definition this page draws: the resolved one, or the generated default. */
  const body = onFallbackRung ? (defaultBody ?? undefined) : (resolved?.body ?? undefined);
  const { sections, arrangement, partition } = useViewComposition(body, {
    entityId,
    entityType: resolved?.entityType ?? (entityTypeId || null),
    version: resolved?.version ?? null,
    publishedRelationshipTypes,
  });

  const telemetry: ViewTelemetryContext = useMemo(
    () => ({
      entityId,
      entityType: resolved?.entityType ?? entityTypeId ?? null,
      scope: resolved?.scope ?? null,
      version: resolved?.version ?? null,
      rung: resolved?.rung ?? null,
    }),
    [
      entityId,
      entityTypeId,
      resolved?.entityType,
      resolved?.scope,
      resolved?.version,
      resolved?.rung,
    ]
  );

  // --- Version mismatch → exactly ONE by-version refetch -------------
  // Armed at most once per mount: `mismatch` is set the first time the two disagree and
  // never replaced.
  if (resolved && summary && mismatch === null) {
    const echo = summary.view;
    if (echo.version !== resolved.version || echo.scope !== resolved.scope) {
      setMismatch({
        entityId,
        entityType: resolved.entityType,
        echoedScope: echo.scope,
        echoedVersion: echo.version,
        resolvedScope: resolved.scope,
        resolvedVersion: resolved.version,
        // Only a numeric echoed version is reconcilable — "render the echoed
        // version" is meaningless when the summary itself saw the fallback rung, so
        // that mismatch is reported and the resolved definition stands.
        refetched: typeof echo.version === 'number',
      });
    }
  }
  const reportedMismatch = useRef<typeof mismatch>(null);
  useEffect(() => {
    if (mismatch === null || reportedMismatch.current === mismatch) return;
    reportedMismatch.current = mismatch;
    trackVersionMismatch(mismatch);
  }, [mismatch]);

  // --- The page-level surfaces --------------------------------
  //
  // ONE version-history panel and ONE asset picker per page, state hoisted here,
  // published to sections through `ViewSurfaceContext`. Two metadata sections
  // therefore cannot open two panels — the topology `AssetMetadataTab` proves on
  // the asset side. `ViewComponentProps` stays frozen: an ambient page surface is
  // not data about a section, and eleven other components implement that shape.
  const [history, setHistory] = useState<{
    namespace: string;
    activeVersion: number | null;
  } | null>(null);
  const [pickerTarget, setPickerTarget] = useState<AssetPickerTarget | null>(null);
  // The ONE link dialog, opened by a relationship section's designed
  // empty-state CTA. A page with four empty relationship sections must
  // not be able to open four dialogs, which is the same reason the two panels are
  // hoisted — so it joins them here rather than mounting per section.
  const [isLinkOpen, setLinkOpen] = useState(false);
  const openVersionHistory = useCallback((namespace: string, activeVersion: number | null) => {
    setHistory({ namespace, activeVersion });
  }, []);
  const openAssetPicker = useCallback((target: AssetPickerTarget) => {
    setPickerTarget(target);
  }, []);
  const openLinkRelationship = useCallback(() => setLinkOpen(true), []);

  /*
    The graph launch seam, now CONNECTED.

    `openGraph` was first published with nothing behind it and `available: false`,
    which is what kept the `graph-launcher` section from drawing a button that opens
    nothing. The real `GraphModal` is mounted here, so that boolean is now `true`
    and both launch points — the launcher section and the header's ⊞ action — become
    live. The modal is MOUNTED but does not fetch: its query is `enabled: isOpen`,
    because "the first graph query fires on launch (never page render)" is an
    acceptance clause and mounting it eagerly would violate the fan-out's exact-set
    page-open read assertion.

    `graphLaunch.launcherSection` is the definition's own gate, applied in code because
    both contract flags carry a JSON-Schema `default: false` ANNOTATION that no validator
    in this stack applies. It reaches sections through the surface rather than through
    `ViewComponentProps`, which stays frozen for all twelve components.
  */
  // --- Provenance & activity panel ---------------------
  // URL-backed when the route provides it (`?panel=activity&activity={id}`), so Copy
  // link reproduces what the reader sees; mounted only while open, like the panels
  // below, so a page open issues no Activity read.
  const [localPanel, setLocalPanel] = useState<{
    panel: ActivityPanelTab | null;
    activity: string | null;
  }>({ panel: null, activity: null });
  const panel = panelState ?? { ...localPanel, onChange: setLocalPanel };
  const panelTriggerRef = useRef<HTMLElement | null>(null);
  const openActivity = useCallback(
    (tab?: ActivityPanelTab) => {
      panelTriggerRef.current = document.activeElement as HTMLElement | null;
      panel.onChange({
        panel: tab ?? rememberedTab(isIdentityEntity(entity, summary)),
        activity: panel.activity,
      });
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [panel.onChange, panel.activity, entity, summary]
  );
  const closeActivity = useCallback(() => {
    panel.onChange({ panel: null, activity: null });
    // Focus returns to whatever opened the panel; when that is gone (the `⋯` menu item
    // unmounted on select, or the panel was opened from a link) the header control.
    window.setTimeout(() => restorePanelFocus(panelTriggerRef.current), 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [panel.onChange]);

  // `⋯` Refresh data: everything this page reads about the entity (detail, summary,
  // sections, Activity) is keyed under its id within the `entities` root.
  const refreshData = useCallback(() => {
    void queryClient.invalidateQueries({
      predicate: (query) =>
        query.queryKey[0] === entityKeys.all[0] && query.queryKey.includes(entityId),
    });
  }, [queryClient, entityId]);

  // Erasure: admins only, separate from Trash, named confirmation.
  const { can } = usePermission();
  const { t } = useI18n('entities');
  const erase = useEraseEntity(entityId);
  const canErase = can('purge', 'Entity') && entity !== undefined && entity.status !== 'purging';
  const eraseEntity = useCallback(async () => {
    if (!entity) return;
    const typed = await prompt({
      title: t('ERASE.TITLE'),
      message: t('ERASE.CONFIRM', { name: entity.name }),
      placeholder: t('TRASH.PURGE_NAME_PLACEHOLDER'),
      confirmLabel: t('ERASE.ACTION'),
      tone: 'danger',
    });
    if (typed === null) return;
    if (typed.trim() !== entity.name.trim()) {
      toast.error(t('TRASH.PURGE_NAME_MISMATCH'));
      return;
    }
    try {
      await erase.mutateAsync(typed.trim());
      toast.success(t('ERASE.STARTED', { name: entity.name }));
    } catch {
      toast.error(t('ERASE.FAILED'));
    }
  }, [entity, erase, t]);

  // Move to Trash: the page's own way to delete, so an editor need not go back to browse.
  // The page stays: it re-reads the entity and shows the Trash banner with Restore.
  const deleteEntity = useDeleteEntity();
  const showTrashed = useTrashedToast();
  const canTrash = can('delete', 'Entity') && entity !== undefined && entity.status === 'active';
  const trashEntity = useCallback(async () => {
    if (!entity) return;
    const ok = await confirm(trashConfirmOptions(t, entity.name, getEntityTrashRetentionDays()));
    if (!ok) return;
    try {
      await deleteEntity.mutateAsync(entity.id);
      showTrashed({ id: entity.id, name: entity.name });
      void queryClient.invalidateQueries({ queryKey: entityKeys.detail(entity.id) });
    } catch {
      toast.error(t('DELETE.ERROR'));
    }
  }, [entity, deleteEntity, queryClient, showTrashed, t]);

  // Merge: identities only, for callers who may transition them.
  const [mergeOpen, setMergeOpen] = useState(false);
  const canMerge =
    can('transition', 'Entity') &&
    entity !== undefined &&
    entity.identityKind !== undefined &&
    isEntityWritable(entity);
  const openMerge = useCallback(() => setMergeOpen(true), []);

  /*
    Edit (name and aliases), Add relationship, and Design this page: the three things the
    retired generic screen offered that the shell did not. They live in the header's `⋯`
    menu, so they are on EVERY entity page: a designed page had no way to rename its
    entity at all, and could start a link only from an empty relationship section.

    Each is `undefined` when the caller may not do it, and the menu draws nothing for an
    absent action, so no control claims a permission nobody granted.
  */
  const writable = entity !== undefined && isEntityWritable(entity);
  const [editOpen, setEditOpen] = useState(false);
  const openEdit = useCallback(() => setEditOpen(true), []);
  const canEdit = can('update', 'Entity') && writable;
  const canLinkFromMenu = can('link', 'Entity') && writable;
  // Offered only where it would change what the reader sees: on a type with no designed
  // page, to someone who may design one.
  const canDesignPage = onFallbackRung && onDesignPage !== undefined && can('create', 'EntityView');
  const designPage = useCallback(() => {
    onDesignPage?.(entityTypeId);
  }, [onDesignPage, entityTypeId]);

  const [graphOpen, setGraphOpen] = useState(false);
  const openGraph = useCallback(() => setGraphOpen(true), []);
  const closeGraph = useCallback(() => setGraphOpen(false), []);
  const launcherSection = isGraphLauncherEnabledFor(body);

  /*
    --- Workflow launch -----------------------------------------

    ONE controller and ONE status region for the page, because all four placements can
    unmount the instant they are pressed — a menu closes on select, a row scrolls out, a
    selection clears. See `useWorkflowLaunch.ts`.

    This is a MUTATION, so it issues no request on mount and does not disturb the fan-out's
    exact-set page-open read assertion (`EntityViewRoute.parallel.test.tsx`).

    Declared before the early returns below so the hook order is stable across the
    fallback / pending / error branches — the same reason every other hook here is.
  */
  const {
    launchWorkflow,
    clearLaunchOutcome,
    outcome: launchOutcome,
  } = useWorkflowLaunch(entityId, summary as ContextSummary | undefined);

  // --- Telemetry: rung per render + region markers + content-region LCP ----
  const contentRegion = useRef<HTMLDivElement | null>(null);
  const rung = resolved?.rung;
  useEffect(() => {
    if (!rung) return;
    trackResolutionRung(telemetry);
    // One emit per resolved rung/version, not per re-render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rung, resolved?.version, entityId]);

  useEffect(() => {
    if (!rung || rung === 'fallback') return;
    markRegionComplete('content-region', telemetry);
    const dispose = observeContentRegionLcp(contentRegion.current, telemetry);
    return dispose;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rung, resolved?.version, entityId]);

  /*
    The Provenance & activity panel, built once so every branch below mounts the same
    one. The fallback page had no way to open it: its header carried Edit and Delete
    only, so an entity of a type with no designed page could not say who made it. A
    deep link (`?panel=origin`) now opens it there too. It returns `null` while
    closed, so it adds no page-open read on any branch.
  */
  const activityPanel = (
    <EntityActivityPanel
      entityId={entityId}
      entity={entity}
      summary={summary}
      tab={panel.panel}
      focusedActivityId={panel.activity}
      onTabChange={(tab) => panel.onChange({ panel: tab, activity: panel.activity })}
      onFocusActivity={(activity) => panel.onChange({ panel: 'activity', activity })}
      onClose={closeActivity}
    />
  );
  const fallbackPage = (
    <>
      <LegacyEntityDetail entityId={entityId} onOpenActivity={openActivity} />
      {activityPanel}
    </>
  );

  // Checked BEFORE the pending branch: resolution is disabled without a type, so
  // it is pending and always will be. The floor is what the flag-OFF route shows
  // for these same inputs.
  if (isTypeUnresolvable) {
    return fallbackPage;
  }

  // Nothing is decided until resolution answers — rendering the legacy screen
  // here would flash it on every flag-on page open.
  if (isResolutionPending && !isResolutionError) {
    return <RendererShell />;
  }

  /*
    Rung 3, and a resolution error: no designed view. The page is the generated default,
    drawn below by the same shell (`body` is `defaultBody` here).

    It waits for the two id-only reads, because they are what the default is generated
    FROM: drawing it before the summary answers would paint a header-only page and then
    grow sections under the reader.

    The retained screen is the floor for one case only: the entity read did not produce
    an entity (not found, or failed). That screen owns the not-found and error states, and
    a generated page about nothing would be worse than either.
  */
  if (onFallbackRung) {
    if (!hasSettled(entityQuery) || !hasSettled(summaryQuery)) return <RendererShell />;
    if (!entity) return fallbackPage;
  }

  markRegionStart('content-region', telemetry);

  return (
    <ViewSurfaceProvider
      openVersionHistory={openVersionHistory}
      openAssetPicker={openAssetPicker}
      openLinkRelationship={openLinkRelationship}
      openGraph={openGraph}
      graphLaunch={{ launcherSection, available: true }}
      launchWorkflow={launchWorkflow}
      openActivity={openActivity}
      refreshData={refreshData}
      trashEntity={canTrash ? () => void trashEntity() : undefined}
      eraseEntity={canErase ? () => void eraseEntity() : undefined}
      mergeEntity={canMerge ? openMerge : undefined}
      editEntity={canEdit ? openEdit : undefined}
      linkRelationship={canLinkFromMenu ? openLinkRelationship : undefined}
      designPage={canDesignPage ? designPage : undefined}
    >
      <EntityLifecycleBanner entity={entity} />
      {/*
        The launch confirmation ("returns launch confirmation, and deep-links the
        execution status surface"). ABOVE the composition and outside the content region:
        putting it inside `entity-view-content-region` would fold it into the LCP
        attribution container — the same trap the header row and the jump bar avoid.

        ## The gate, and why it is an OR

        `hasAnySlot` — a page that offers no workflow action mounts no region at all. That is
        the AC's "empty slots render nothing" applied to this surface too: a live region for a
        launch that cannot happen here is still something rendered for an empty slot set, and
        `lazyLoad.test.tsx` pins that an entity page carries NO live region so a lazy
        section's arrival cannot be announced.

        The region still always precedes its first message, which is the a11y requirement (a
        region that mounts together with its text is not announced — a review found
        exactly that). It holds by construction: the menus and this gate read the SAME
        `summary.actionSlots`, so no control that could produce a message can exist while the
        region does not.

        `|| launchOutcome.kind !== 'idle'` covers the one case the flag alone would break: a
        republish or a workflow deletion refetches the summary mid-confirmation, `hasAnySlot`
        goes false, and the region would unmount while it was still saying something. Once
        there is an outcome, the outcome keeps it alive until dismissed.
      */}
      {hasAnySlot(summary as ContextSummary | undefined) || launchOutcome.kind !== 'idle' ? (
        <WorkflowLaunchStatus outcome={launchOutcome} onDismiss={clearLaunchOutcome} />
      ) : null}
      {/*
        The arrangement itself lives in `ViewComposition`, shared with the view builder's
        preview — see that module's doc for why a second copy of this nesting was refused.
        What stays here is everything that is about WHICH definition to draw, plus the
        page-level surfaces below.
      */}
      <ViewComposition
        body={body}
        sections={sections}
        arrangement={arrangement}
        partition={partition}
        entityId={entityId}
        entity={entity}
        summary={summary as ContextSummary | undefined}
        telemetry={telemetry}
        contentRegionRef={contentRegion}
      />
      {/*
          The two page-level panels. ONE of each, mounted OUTSIDE the arrangement
          wrapper and therefore outside `entity-view-content-region` — a panel
          nested in the region would put its image grid inside the LCP attribution
          container, which is the same trap the header row and the jump bar avoid.

          Each is a thin CONTROLLED WRAPPER that returns `null` while closed and
          renders an inner component when open, so a closed panel mounts no hooks at
          all and a page with no panel open issues no panel read. Neither a hidden
          `SlidePanel` nor `enabled`-gated queries: that WAS the first cut, and
          `useEffectiveEditability` inside the closed version panel became a FOURTH
          page-open read, which `EntityViewRoute.parallel.test.tsx` caught (Decision
          3). The version panel is additionally keyed on its namespace, so switching
          subjects resets its selection structurally.
        */}
      <EntityVersionHistoryPanel
        entityId={entityId}
        namespace={history?.namespace ?? null}
        activeVersion={history?.activeVersion ?? null}
        onClose={() => setHistory(null)}
      />
      <EntityAssetPickerPanel
        entityId={entityId}
        namespace={pickerTarget?.namespace ?? null}
        field={pickerTarget?.field ?? null}
        // The entity's own place, so a located entity is offered its map as key art.
        // Computed only while the panel is open: a closed panel must cost nothing.
        mapArt={pickerTarget && entity ? entityCardPlace(entity) : null}
        onClose={() => setPickerTarget(null)}
      />
      {/*
          The link dialog, mounted ONLY while open — the same controlled-wrapper
          discipline the two panels use, and for the same recorded reason: its hooks
          (`useRelationshipTypes` + `useEntities`) would otherwise become page-open
          reads, which is precisely what `EntityViewRoute.parallel.test.tsx` caught
          for the closed version panel.
        */}
      {isLinkOpen ? (
        <LinkRelationshipDialog
          isOpen
          onClose={() => setLinkOpen(false)}
          sourceEntityId={entityId}
          sourceEntityTypeId={entityTypeId}
        />
      ) : null}
      {/*
          The Graph Modal, mounted ONLY while open — the same
          controlled-wrapper discipline as the link dialog and for the same reason.
          Its own query is additionally `enabled: isOpen`, so even a future
          always-mounted refactor could not turn it into a page-open read; the
          wrapper is the structural guarantee and `enabled` is the behavioural one.
        */}
      {graphOpen ? (
        <GraphModal entityId={entityId} isOpen onClose={closeGraph} graph={body?.graph} />
      ) : null}
      {mergeOpen && entity ? (
        <MergeEntityDialog isOpen onClose={() => setMergeOpen(false)} entity={entity} />
      ) : null}
      {/* Mounted only while open, like the dialogs above: a closed one reads nothing. */}
      {editOpen && entity ? (
        <CreateEntityDialog isOpen onClose={() => setEditOpen(false)} entity={entity} />
      ) : null}
      {activityPanel}
    </ViewSurfaceProvider>
  );
}
