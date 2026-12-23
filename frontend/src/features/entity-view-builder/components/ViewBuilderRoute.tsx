/**
 * The builder shell: the gate, the draft, the three panes, and the one dnd host.
 *
 * ## Reachability is `permission`, checked as a refusal
 *
 * `useEntityViewPermissions().canAuthor` gates the surface: an author who lacks the grant
 * is shown a refusal that reads "ask an administrator for permission". The entity-view
 * builder is now the standard experience — there is no tenant feature flag gating it.
 *
 * ## Any 403 on a draft write is work-preserving, not just ENTITYVIEW-009
 *
 * Deploying this established it: the API Gateway authorizer denies FIRST and
 * returns a generic `{"code": "FORBIDDEN"}`, so the domain's own `ENTITYVIEW-009` — the
 * one that carries `details.draftPreserved` — is the minority path. The banner therefore
 * keys on the STATUS, and says the work is still here in either case, which is true
 * because permission is checked before any write.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import {
  DndContext,
  PointerSensor,
  closestCenter,
  pointerWithin,
  useSensor,
  useSensors,
} from '@dnd-kit/core';
import type { CollisionDetection } from '@dnd-kit/core';
import type { DragEndEvent } from '@dnd-kit/core';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { ApiError } from '@/shared/api';
import { Button, Dialog, toast } from '@/shared/components/ui/primitives';
import { useEntityViewPermissions } from '@/authorization/hooks';
import { useEntities } from '@/features/entities/api';
import type { ViewDefinitionBody } from '@/features/entities/view-renderer';
import {
  readBuilderBody,
  useBuilderActions,
  useBuilderBody,
  useBuilderConfirmingDelete,
  useBuilderDevice,
  useBuilderPreviewAs,
  useBuilderPreviewOpen,
  useBuilderPreviewSampleId,
  useBuilderDirty,
  useBuilderFindings,
  useBuilderRevision,
  useBuilderSelection,
} from '../store';
import { budgetState } from '../model/budget';
import {
  canPreviewPublished,
  previewTargetFor,
  rankSamples,
  resolveSample,
} from '../model/preview';
import { NO_FINDINGS, readFindings } from '../model/findings';
import {
  addActionSlot,
  addSection,
  createGroup,
  deleteGroup,
  deleteSection,
  duplicateSection,
  moveSectionBefore,
  nudgeSection,
  removeActionSlot,
  restoreSection,
  sectionById,
  sectionsOf,
  setActionSlot,
  setArrangement,
  setGraph,
  setGroupLabel,
  setHeaderAspect,
  setHeaderBinding,
  setHeaderMediaSize,
  setHeaderBindingList,
  setHeaderFlag,
  setRelationshipProfile,
  setSectionBinding,
  setSectionGroup,
  setSectionHelpText,
  setGroupColumns,
  setPageColumns,
  setSectionDefault,
  setSectionEmptyFlag,
  setSectionInlineEditing,
  setSectionLabel,
  setSectionLinking,
  setSectionRail,
  setSectionSpan,
  setSectionStyle,
  setSectionVisible,
  setSectionZone,
} from '../model/composition';
import { libraryItemFromDragId } from '../model/libraryItems';
import { componentLabelKey } from '../model/labelKeys';
import { supersedeCheck } from '../model/handoff';
import { useCreateDraft, usePublishDraft, useSaveDraft, useViewRecord } from '../api/drafts';
import { BudgetIndicator } from './BudgetIndicator';
import { parseDropSlot, resolveDropSlot, sectionIdFromDragId } from '../model/dropTargets';
import { CompositionCanvas } from './CompositionCanvas';
import { EditorBar } from './EditorBar';
import { InspectorPane } from './InspectorPane';
import { LibraryPane } from './LibraryPane';
import { DeviceToggle } from './DeviceToggle';
import { PreviewControls } from './PreviewControls';
import { PreviewSurface } from './PreviewSurface';

export interface ViewBuilderRouteProps {
  entityTypeId: string;
  onExit: () => void;
}

/**
 * The gap under the POINTER wins; the nearest gap is only the fallback.
 *
 * `closestCenter` alone compares the centre of the DRAGGED element against each target,
 * and a section is hundreds of pixels tall while a gap is ten — so dragging a tall section
 * a short distance selected whichever gap happened to be nearest its centre rather than the
 * one the author was pointing at. Measured on a deployed build: dragging a gallery onto the
 * gap above a table landed it one slot below.
 *
 * `pointerWithin` answers "which target is the cursor inside", which is the question the
 * author is asking. It returns nothing once the cursor leaves every target, so
 * `closestCenter` stays as the fallback and a drop in open space still lands somewhere
 * sensible.
 */
const gapUnderPointer: CollisionDetection = (args) => {
  const inside = pointerWithin(args);
  return inside.length > 0 ? inside : closestCenter(args);
};

export function ViewBuilderRoute({ entityTypeId, onExit }: ViewBuilderRouteProps) {
  const { t } = useI18n('entities');
  const { canAuthor, canPublish } = useEntityViewPermissions();

  if (!canAuthor) {
    return (
      <Refusal
        title={t('VIEW_BUILDER.GATE.FORBIDDEN_TITLE')}
        body={t('VIEW_BUILDER.GATE.FORBIDDEN_BODY')}
      />
    );
  }
  return <Builder entityTypeId={entityTypeId} onExit={onExit} canPublish={canPublish} />;
}

function Refusal({
  title,
  body,
  onRetry,
  retryLabel,
}: {
  title: string;
  body: string;
  onRetry?: () => void;
  retryLabel?: string;
}) {
  return (
    <div className="mx-auto max-w-md p-8 text-center" data-testid="builder-refusal">
      <h1 className="text-sm font-semibold text-text">{title}</h1>
      <p className="mt-1 text-xs text-text-secondary">{body}</p>
      {onRetry && retryLabel ? (
        <Button variant="ghost" onPress={onRetry} className="mt-3" data-testid="builder-retry">
          {retryLabel}
        </Button>
      ) : null}
    </div>
  );
}

function Builder({
  entityTypeId,
  onExit,
  canPublish,
}: ViewBuilderRouteProps & { canPublish: boolean }) {
  const { t } = useI18n('entities');
  const record = useViewRecord(entityTypeId);
  const actions = useBuilderActions();
  const body = useBuilderBody();
  const revision = useBuilderRevision();
  const selection = useBuilderSelection();
  const device = useBuilderDevice();
  const dirty = useBuilderDirty();
  const findings = useBuilderFindings();
  const confirmingDeleteFor = useBuilderConfirmingDelete();
  const previewOpen = useBuilderPreviewOpen();
  const previewAs = useBuilderPreviewAs();
  const previewSampleId = useBuilderPreviewSampleId();
  const [validated, setValidated] = useState(false);
  const [forbidden, setForbidden] = useState(false);
  //: The supersede acknowledgment — open only for a WIZARD draft over a live view.
  const [supersedeOpen, setSupersedeOpen] = useState(false);

  const createDraft = useCreateDraft();
  const saveDraft = useSaveDraft();
  const publishDraft = usePublishDraft();

  const draft = record.data?.draft ?? null;
  const active = record.data?.active ?? null;

  /*
    Adopt the draft ONCE per entity type. The active view seeds a first draft, so editing
    a published view starts from what readers see rather than from an empty page.

    Guarded by a ref rather than by the fetched object's identity: a successful save
    writes the server's echo into the query cache, which hands this effect a new `draft`
    object and used to re-run `load()` — and `load()` spreads `INITIAL`, so every save
    threw the author back to the desktop frame with nothing selected. The save path
    already tells the store what it needs through `markSaved`.
  */
  const loadedFor = useRef<string | null>(null);
  useEffect(() => {
    if (loadedFor.current === entityTypeId) return;
    if (draft) {
      loadedFor.current = entityTypeId;
      actions.load({ entityTypeId, body: draft.definition, revision: draft.revision });
      return;
    }
    if (active) {
      loadedFor.current = entityTypeId;
      actions.load({ entityTypeId, body: active.definition, revision: 0 });
    }
  }, [actions, entityTypeId, draft, active]);

  /*
    Pointer only, deliberately. A `KeyboardSensor` with no `coordinateGetter` moves 25px
    per arrow press against 10px drop gaps, over targets that carry no accessible name —
    registering it would advertise a keyboard drag that cannot land. The required keyboard
    path is the ↑ / ↓ control on each section, which performs the same
    reordering operation through the model rather than through pointer geometry.
  */
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 8 } }));

  /*
    The sample list, read ONLY while the preview is open — and read HERE, above every early
    return, because a hook after a conditional return is a hook order that changes between
    renders.

    `useEntities` is not otherwise part of this page's read set, and that set is
    pinned at one request. Gating the FILTER on `previewOpen` is not enough on its own — the
    hook still runs — so the gate is the query's own `enabled`, and an author who never
    presses Preview never lists entities. The type filter is server-side, so the list is
    candidates for THIS view and nothing else.
  */
  const samples = useEntities({ type: entityTypeId }, { enabled: previewOpen });
  const sampleOptions = useMemo(
    () => (previewOpen ? rankSamples(samples.data) : []),
    [previewOpen, samples.data]
  );

  if (record.isPending) {
    return <div className="p-6 text-xs text-text-secondary" data-testid="builder-loading" />;
  }
  /*
    A failed READ is not an absent view — and a 404 is not a failed read.

    The query does not retry, so a 500 or a dropped connection leaves `data` undefined, and
    reporting that as "this entity type has no view yet" tells an author their work is gone
    when it is merely unreachable. The mirror mistake is just as wrong and is the one this
    branch was first written with: `ENTITYVIEW-006` (404) is the server SAYING there is no
    view in this partition, which is the "nothing to edit" state, not a failure. Deploying
    is what surfaced it — every shipped `person` view is platform-scoped, so the tenant read
    404s on a healthy environment.
  */
  const readFailed =
    record.isError && !(ApiError.isApiError(record.error) && record.error.status === 404);
  if (readFailed) {
    return (
      <Refusal
        title={t('VIEW_BUILDER.GATE.LOAD_FAILED_TITLE')}
        body={t('VIEW_BUILDER.GATE.LOAD_FAILED_BODY')}
        onRetry={() => void record.refetch()}
        retryLabel={t('VIEW_BUILDER.GATE.RETRY')}
      />
    );
  }
  if (body === null) {
    return (
      <Refusal
        title={t('VIEW_BUILDER.GATE.NO_VIEW_TITLE')}
        body={t('VIEW_BUILDER.GATE.NO_VIEW_BODY')}
      />
    );
  }

  const budget = budgetState(sectionsOf(body));
  /*
    Whether the library can add, in ONE place — the pane's disabled state and the click
    handler's refusal read the same expression rather than restating it.

    `!previewOpen` is the half that was missing. Preview unmounts the canvas, so a click still
    called `addSection` on a document nobody could see (and in `published` mode edited the
    working draft the author was not looking at), while a drag was simply dead because every
    `useDroppable` lives in `CompositionCanvas`.
  */
  const canAddFromLibrary = budget.canAdd && !previewOpen;
  const sample = resolveSample(previewSampleId, sampleOptions);
  const publishedAvailable = canPreviewPublished(record.data);
  /*
    `draft` previews the WORKING body, not the stored draft: an author previews what is on
    their canvas, including edits they have not saved. A preview of the last save would
    answer a question nobody asked.
  */
  const previewTarget = previewTargetFor(previewAs, body, record.data);

  /** Every edit lands here, so dirty tracking and selection have one funnel. */
  const commit = (next: ViewDefinitionBody) => actions.setBody(next);

  const handleWriteError = (error: unknown, sent: ViewDefinitionBody | null) => {
    if (ApiError.isApiError(error)) {
      if (error.status === 403) {
        // Any 403, not only ENTITYVIEW-009: the edge denies first with a generic code.
        setForbidden(true);
        return;
      }
      // The indices in the report name sections in the document the SERVER saw, which is
      // what was SENT — not necessarily what is on screen by the time the answer lands.
      const report = readFindings(
        error.details,
        (sent?.sections ?? []).map((section) => section.id)
      );
      actions.setFindings(report);
      setValidated(true);
      return;
    }
    logger.warn('[ViewBuilder] write failed for a non-API reason', { error: String(error) });
  };

  const onSave = () => {
    setForbidden(false);
    const sent = body;
    const onSuccess = (saved: { definition: ViewDefinitionBody; revision: number }) => {
      actions.markSaved({ body: saved.definition, revision: saved.revision, sent });
      actions.setFindings(NO_FINDINGS);
      setValidated(true);
    };
    const onError = (error: unknown) => handleWriteError(error, sent);
    if (revision === null || revision === 0) {
      createDraft.mutate(sent, { onSuccess, onError });
      return;
    }
    saveDraft.mutate({ entityTypeId, revision, definition: sent }, { onSuccess, onError });
  };

  const publish = () => {
    setForbidden(false);
    setSupersedeOpen(false);
    publishDraft.mutate(entityTypeId, {
      onSuccess: () => {
        actions.setFindings(NO_FINDINGS);
        setValidated(true);
        toast(t('VIEW_BUILDER.TOAST.PUBLISHED'));
      },
      onError: (error) => handleWriteError(error, body),
    });
  };

  /*
    A WIZARD draft going over a LIVE published view is acknowledged first.

    Scoped deliberately: the wizard composes a whole page from an archetype, so an author who
    arrived through it may not realise what publishing REPLACES. An author who opened the
    editor on the published body and changed a label knows exactly what they are replacing,
    and a confirm they see on every publish is one they stop reading — which is how an
    acknowledgment stops meaning anything.
  */
  const supersede = supersedeCheck(record.data, draft?.generationProvenance);

  const onPublish = () => {
    if (supersede.required) {
      setSupersedeOpen(true);
      return;
    }
    publish();
  };

  const onConfirmDelete = (sectionId: string) => {
    const result = deleteSection(body, sectionId);
    if (result.removed === null) return;
    const removed = result.removed;
    const label = removed.section.label || t(componentLabelKey(removed.section.component));
    commit(result.body);
    actions.armDelete(null);
    actions.select({ kind: 'view' });
    /*
      The undo restores to the ORIGINAL index — an "undo" that appends is not one — and
      it restores into the body as it is AT CLICK TIME, read from the store rather than
      captured here. The toast outlives the gesture by seconds, and a captured body would
      make Undo silently discard every section added in the meantime.
    */
    toast(t('VIEW_BUILDER.TOAST.SECTION_DELETED', { label }), {
      action: {
        label: t('VIEW_BUILDER.TOAST.UNDO'),
        onClick: () => {
          const live = readBuilderBody();
          if (live === null) return;
          commit(restoreSection(live, removed));
        },
      },
    });
  };

  /** Resolve a drop and apply it — the one place a slot becomes an index and a lane. */
  const handleDragEnd = (event: DragEndEvent) => {
    const { active: dragged, over } = event;
    if (!over) return;
    const slot = parseDropSlot(String(over.id));
    if (slot === null) return;
    const { index, groupId, zone } = resolveDropSlot(body, slot);

    const item = libraryItemFromDragId(String(dragged.id));
    if (item) {
      if (!budget.canAdd) return;
      const result = addSection(body, item.component, index);
      // The lane comes from the SLOT, not from the neighbouring index: at a band boundary
      // the two disagree, and the author pointed at one of them.
      const placed = setSectionGroup(result.body, result.section.id, groupId);
      commit(zone === null ? placed : setSectionZone(placed, result.section.id, zone));
      actions.select({ kind: 'section', sectionId: result.section.id });
      return;
    }

    const sectionId = sectionIdFromDragId(String(dragged.id));
    if (sectionId === null || sectionId === '') return;
    // `moveSectionBefore`, not `moveSection`: the slot is an insertion point, and the
    // destination index a raw move takes is one lower for every downward move.
    const moved = setSectionGroup(moveSectionBefore(body, sectionId, index), sectionId, groupId);
    // A drop that points at a column also puts the section in it. Only the ZONE moves: the
    // span and every other placement key travel with the section untouched.
    commit(zone === null ? moved : setSectionZone(moved, sectionId, zone));
  };

  const onAddFromLibrary = (component: Parameters<typeof addSection>[1]) => {
    if (!canAddFromLibrary) return;
    const result = addSection(body, component);
    commit(result.body);
    actions.select({ kind: 'section', sectionId: result.section.id });
  };

  /*
    Duplicating and un-hiding both ADD a visible section, so both answer to the same
    ceiling the library does. Gating only the library left two doors open to a composition
    the server refuses to publish — which is the exact outcome `MAX_SECTIONS` exists to
    prevent, since the editor's promise is that an author never builds an unpublishable
    page.
  */
  const onDuplicate = (sectionId: string) => {
    if (!budget.canAdd) return;
    const result = duplicateSection(body, sectionId);
    commit(result.body);
    if (result.section) actions.select({ kind: 'section', sectionId: result.section.id });
  };

  const onToggleVisible = (sectionId: string) => {
    const section = sectionById(body, sectionId);
    if (!section) return;
    const showing = section.visible === false;
    if (showing && !budget.canAdd) return;
    commit(setSectionVisible(body, sectionId, showing));
  };

  /*
    Publish needs a SAVED draft, not just the permission and a clean editor: publish reads
    the STORED draft. `revision === 0` is the seeded-from-active case — the author is
    editing what readers already see and has saved nothing yet — so there is no draft row
    for the server to promote and the button would fail every time it was pressed.
  */
  const publishable = canPublish && !dirty && revision !== null && revision > 0;

  return (
    <div className="flex h-[calc(100vh-5rem)] flex-col" data-testid="builder-shell">
      <EditorBar
        entityTypeId={entityTypeId}
        nextVersion={draft?.nextVersion ?? (active?.version ?? 0) + 1}
        dirty={dirty}
        saving={saveDraft.isPending || createDraft.isPending}
        publishing={publishDraft.isPending}
        canPublish={publishable}
        findings={validated ? findings : null}
        previewOpen={previewOpen}
        onSave={onSave}
        onTogglePreview={() => actions.setPreviewOpen(!previewOpen)}
        onPublish={onPublish}
        onBack={onExit}
      />
      {forbidden ? (
        <div
          className="border-b border-status-error-text bg-status-error-bg px-4 py-2 text-xs text-status-error-text"
          role="alert"
          data-testid="builder-forbidden-banner"
        >
          {t('VIEW_BUILDER.GATE.WRITE_FORBIDDEN')}
        </div>
      ) : null}

      {supersedeOpen ? (
        <Dialog
          isOpen
          onClose={() => setSupersedeOpen(false)}
          size="sm"
          aria-label={t('VIEW_BUILDER.SUPERSEDE.TITLE')}
        >
          <div data-testid="builder-supersede-confirm">
            <h2 className="text-base font-semibold text-[var(--color-text)]">
              {t('VIEW_BUILDER.SUPERSEDE.TITLE')}
            </h2>
            <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
              {/* A hand-seeded or installer ACTIVE row carries no numeric version, and the
                  acknowledgment is still required — interpolating '' printed "replaces version
                  ." So the versionless case gets its own sentence rather than a gap. */}
              {supersede.supersededVersion === null
                ? t('VIEW_BUILDER.SUPERSEDE.BODY_NO_VERSION')
                : t('VIEW_BUILDER.SUPERSEDE.BODY', {
                    version: supersede.supersededVersion,
                  })}
            </p>
            {/* States what SURVIVES as well as what changes: the version history is kept and
                rollback re-promotes it, which is the fact that makes this reversible and the
                reason the acknowledgment is a confirm rather than a warning. */}
            <p className="mt-2 text-xs text-[var(--color-text-secondary)]">
              {t('VIEW_BUILDER.SUPERSEDE.REVERSIBLE')}
            </p>
            <div className="mt-4 flex flex-wrap gap-2">
              <Button
                size="sm"
                variant="danger"
                isDisabled={publishDraft.isPending}
                onPress={publish}
                data-testid="builder-supersede-confirm-publish"
              >
                {t('VIEW_BUILDER.SUPERSEDE.CONFIRM')}
              </Button>
              <Button size="sm" variant="ghost" onPress={() => setSupersedeOpen(false)}>
                {t('VIEW_BUILDER.SUPERSEDE.CANCEL')}
              </Button>
            </div>
          </div>
        </Dialog>
      ) : null}

      <DndContext sensors={sensors} collisionDetection={gapUnderPointer} onDragEnd={handleDragEnd}>
        <div className="flex min-h-0 flex-1">
          {/* Inert while previewing, and it says so — see `canAddFromLibrary`. */}
          <LibraryPane
            canAdd={canAddFromLibrary}
            blockedReason={previewOpen ? t('VIEW_BUILDER.LIBRARY.PREVIEW_BLOCKED') : null}
            onAdd={(item) => onAddFromLibrary(item.component)}
          />
          <div className="flex min-w-0 flex-1 flex-col">
            <div className="flex items-center gap-3 border-b border-[var(--surface-border)] px-3.5 py-2">
              <DeviceToggle device={device} onChange={actions.setDevice} />
              {/*
                The budget is an AUTHORING readout — "n / 20 sections · payload OK" answers
                a question about the document, not about the page on screen — so it gives
                its place in the row to the preview's own two selects while previewing.
              */}
              {previewOpen ? (
                <PreviewControls
                  previewAs={previewAs}
                  canPreviewPublished={publishedAvailable}
                  onPreviewAsChange={actions.setPreviewAs}
                  options={sampleOptions}
                  sample={sample}
                  samplesPending={samples.isPending}
                  onSampleChange={actions.setPreviewSampleId}
                />
              ) : (
                <BudgetIndicator budget={budget} />
              )}
            </div>
            {previewOpen ? (
              <PreviewSurface
                body={previewTarget.body}
                previewAs={previewAs}
                unavailable={previewTarget.unavailable}
                version={previewTarget.version}
                entityTypeId={entityTypeId}
                sample={sample}
                samplesPending={samples.isPending}
                device={device}
              />
            ) : (
              <CompositionCanvas
                body={body}
                device={device}
                selection={selection}
                findings={findings}
                confirmingDeleteFor={confirmingDeleteFor}
                onSelect={actions.select}
                onMove={(sectionId, direction) => commit(nudgeSection(body, sectionId, direction))}
                onDuplicate={onDuplicate}
                onToggleVisible={onToggleVisible}
                onArmDelete={actions.armDelete}
                onConfirmDelete={onConfirmDelete}
              />
            )}
          </div>
          <InspectorPane
            body={body}
            entityTypeId={entityTypeId}
            selection={selection}
            findings={findings}
            // The AI run's provenance renders PRE-PUBLISH. Read off the DRAFT, not the
            // active view — an active view carries no lineage by contract, and the author
            // reviewing a generated page is looking at the draft.
            generation={draft?.generation ?? null}
            onSetLabel={(sectionId, label) => commit(setSectionLabel(body, sectionId, label))}
            onToggleVisible={onToggleVisible}
            onSetRail={(sectionId, rail) => commit(setSectionRail(body, sectionId, rail))}
            onSetGroup={(sectionId, groupId) => commit(setSectionGroup(body, sectionId, groupId))}
            onSetZone={(sectionId, zone) => commit(setSectionZone(body, sectionId, zone))}
            onSetSpan={(sectionId, span) => commit(setSectionSpan(body, sectionId, span))}
            onCreateGroup={() => {
              const result = createGroup(
                body,
                t('VIEW_BUILDER.INSPECTOR.NEW_GROUP_LABEL'),
                t('VIEW_BUILDER.INSPECTOR.OVERVIEW_LABEL')
              );
              commit(result.body);
              actions.select({ kind: 'group', groupId: result.group.id });
            }}
            onDeleteGroup={(groupId) => {
              commit(deleteGroup(body, groupId));
              actions.select({ kind: 'view' });
            }}
            onRenameGroup={(groupId, label) => commit(setGroupLabel(body, groupId, label))}
            onSetBinding={(sectionId, key, value) =>
              commit(setSectionBinding(body, sectionId, key, value))
            }
            onSetProfile={(sectionId, patch) =>
              commit(setRelationshipProfile(body, sectionId, patch))
            }
            onSetStyle={(sectionId, patch) => commit(setSectionStyle(body, sectionId, patch))}
            onSetInlineEditing={(sectionId, enabled) =>
              commit(setSectionInlineEditing(body, sectionId, enabled))
            }
            onSetEmptyFlag={(sectionId, flag, value) =>
              commit(setSectionEmptyFlag(body, sectionId, flag, value))
            }
            onSetSectionDefault={(flag, value) => commit(setSectionDefault(body, flag, value))}
            onSetGroupColumns={(groupId, columns) =>
              commit(setGroupColumns(body, groupId, columns))
            }
            onSetPageColumns={(columns) => commit(setPageColumns(body, columns))}
            onSetLinking={(sectionId, enabled) =>
              commit(setSectionLinking(body, sectionId, enabled))
            }
            onSetHelpText={(sectionId, patch) => commit(setSectionHelpText(body, sectionId, patch))}
            onSetHeaderBinding={(key, field) => commit(setHeaderBinding(body, key, field))}
            onSetHeaderList={(key, fields) => commit(setHeaderBindingList(body, key, fields))}
            onSetHeaderAspect={(aspect) => commit(setHeaderAspect(body, aspect))}
            onSetHeaderMediaSize={(mediaSize) => commit(setHeaderMediaSize(body, mediaSize))}
            onSetHeaderFlag={(key, enabled) => commit(setHeaderFlag(body, key, enabled))}
            onSetArrangement={(arrangement) => commit(setArrangement(body, arrangement))}
            onSetGraph={(patch) => commit(setGraph(body, patch))}
            onAddAction={(placement, sectionId) => {
              const result = addActionSlot(body, placement, sectionId);
              commit(result.body);
            }}
            onSetAction={(index, patch) => commit(setActionSlot(body, index, patch))}
            onRemoveAction={(index) => commit(removeActionSlot(body, index))}
          />
        </div>
      </DndContext>
    </div>
  );
}
