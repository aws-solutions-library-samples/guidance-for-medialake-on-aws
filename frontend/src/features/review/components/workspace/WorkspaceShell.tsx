/**
 * WorkspaceShell — the full-screen review workspace.
 *
 * Layout: viewer centre, segment rail (when segmented), annotation toolbar over
 * the viewer, and a tabbed side panel (details / conversation / checklist /
 * history) plus the decision panel. The shell resolves the viewer from the
 * registry and drives it ONLY through the {@link AssetViewerHandle} — it never
 * branches on asset type. It owns the wiring between overlay gesture
 * commits and annotation creation: defaulting `segmentId` to the active segment,
 * stamping video `frameContext`, and warning (never blocking)
 * on out-of-segment placement. Server state is TanStack Query; ephemeral
 * UI state is the workspace store.
 */

import { describeExtent } from '@/features/asset-bin/utils/toBinItem';
import { regionExtent, subjectKeyOf, subjectStatesOf, timePointExtent } from '../../utils/subjects';
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { ArrowLeft, RotateCcw, SkipForward } from 'lucide-react';
import {
  Button,
  Spinner,
  Surface,
  Tab,
  TabList,
  TabPanel,
  Tabs,
  toast,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useAuthUser } from '@/features/auth';
import { useAssetPlayback } from '@/features/asset-detail/api/playback';
import type { Review, ReviewType } from '../../types/review';
import {
  useAnnotations,
  useCreateAnnotation,
  useNextReview,
  useResubmitReview,
  useReviewTypes,
  useUpdateChecklist,
} from '../../api';
import {
  useActivePanel,
  useActiveSegmentId,
  useActiveTool,
  usePlaybackPositionMs,
  useToolColor,
  useWorkspaceActions,
  type WorkspacePanel,
} from '../../stores/workspaceStore';
import { isSegmented, isTerminalStatus, type ChecklistItemState } from '../../utils/decision-logic';
import {
  isIdentityReview,
  mergePayload,
  namingPayload,
  proposalPayload,
} from '../../utils/identity-logic';
import { IdentityProposalCard } from '../identity/IdentityProposalCard';
import { IdentityProposalDecision } from '../identity/IdentityProposalDecision';
import { resolveViewer } from '../viewers/registry';
import type { AssetViewerHandle } from '../viewers/types';
import type { CreateAnnotationInput, RankedMatch } from '../../types/review';
import {
  AnnotationOverlay,
  AnnotationToolbar,
  AnnotationPanel,
  type RegionCommit,
} from '../annotations';
import { ComparisonViewers } from './ComparisonViewers';
import { DetailsPanel } from './DetailsPanel';
import { ChecklistPanel } from './ChecklistPanel';
import { IdentityCandidatePanel } from './IdentityCandidatePanel';
import { IdentityDecisionPanel } from './IdentityDecisionPanel';
import { RevisionHistoryPanel } from './RevisionHistoryPanel';
import { DecisionPanel } from './DecisionPanel';
import { ClaimBar } from './ClaimBar';
import { useCapabilityReason } from '../../hooks/useCapabilityReason';
import { SegmentRail } from './SegmentRail';

interface WorkspaceShellProps {
  review: Review;
}

export function WorkspaceShell({ review }: WorkspaceShellProps) {
  const { t } = useI18n('review');
  const navigate = useNavigate();
  const authUser = useAuthUser();
  const currentUserId = authUser?.id ?? '';

  // --- ephemeral UI state (workspace store) ---
  const activeTool = useActiveTool();
  const toolColor = useToolColor();
  const activeSegmentId = useActiveSegmentId();
  const activePanel = useActivePanel();
  const playbackPositionMs = usePlaybackPositionMs();
  const actions = useWorkspaceActions();

  // --- server state (TanStack Query) ---
  const { data: reviewTypes } = useReviewTypes();
  const reviewType: ReviewType | null = useMemo(
    () => reviewTypes?.find((rt) => rt.typeId === review.typeId) ?? null,
    [reviewTypes, review.typeId]
  );

  const [selectedCycle, setSelectedCycle] = useState(review.revisionCycle);
  const { data: annotations = [], isLoading: annotationsLoading } = useAnnotations(review.reviewId);
  const createAnnotation = useCreateAnnotation(review.reviewId);

  // Next takes from this review's queue; only a member (or admin) gets a review back.
  const nextReview = useNextReview();

  // --- checklist (persisted with the review record) ---
  // Hydrated from the server's `review.checklist` ticks; each toggle updates
  // local state immediately and persists via a debounced PUT.
  const [checklist, setChecklist] = useState<ChecklistItemState[]>(() =>
    (review.checklist ?? []).map((c) => ({ itemId: c.itemId, checked: c.checked }))
  );
  const updateChecklist = useUpdateChecklist(review.reviewId);
  const persistTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => clearTimeout(persistTimer.current ?? undefined), []);

  const toggleChecklistItem = useCallback(
    (itemId: string, checked: boolean) => {
      setChecklist((prev) => {
        const rest = prev.filter((c) => c.itemId !== itemId);
        const next = [...rest, { itemId, checked }];
        // Debounced persistence — rapid ticking coalesces into one PUT.
        if (persistTimer.current) clearTimeout(persistTimer.current);
        persistTimer.current = setTimeout(() => {
          updateChecklist.mutate({ checklist: next });
        }, 600);
        return next;
      });
    },
    [updateChecklist]
  );

  // --- requester loop ---
  const resubmit = useResubmitReview(review.reviewId);
  const canResubmit = review.status === 'changes_requested' && review.createdBy === currentUserId;

  // --- the viewer handle ---
  // Held in STATE (not a ref) via a callback ref so the shell can read the
  // handle + capabilities at render time without touching `ref.current` during
  // render (React Compiler rule). Each viewer's handle is stable, so this state
  // is set once when the viewer mounts.
  const [viewer, setViewer] = useState<AssetViewerHandle | null>(null);
  const setViewerRef = useCallback((handle: AssetViewerHandle | null) => setViewer(handle), []);
  const [selectedAnnotationId, setSelectedAnnotationId] = useState<string | null>(null);
  // The annotation whose note editor is open next to its marker (UX-005).
  const [editingAnnotationId, setEditingAnnotationId] = useState<string | null>(null);
  /** A new marker opens its note editor straight away, at the marker. */
  const openEditorFor = useCallback((created: { annotationId: string }) => {
    setSelectedAnnotationId(created.annotationId);
    setEditingAnnotationId(created.annotationId);
  }, []);

  const primaryAsset = review.assets[0];
  const { data: playback } = useAssetPlayback(primaryAsset?.assetId);
  const mediaUrl = playback?.url;
  const Viewer = useMemo(
    () => resolveViewer(primaryAsset?.type, playback?.format),
    [primaryAsset?.type, playback?.format]
  );
  const capabilities = viewer?.capabilities ?? null;

  const segmented = isSegmented(review);
  const frozen = isTerminalStatus(review.status);
  // Drawing is for acting assignees (server-computed). Others keep the tools visible but
  // disabled, with the reason, instead of finding out from a 403 after drawing.
  const annotateCap = review.viewer?.annotate;
  const canAnnotate = annotateCap?.allowed ?? true;
  const capabilityReason = useCapabilityReason();
  const annotateReason = frozen ? null : capabilityReason(annotateCap);

  // Identity surfaces, keyed off the review's own purpose. Every
  // value here is null/false on a generic review, so the workspace renders exactly as it did
  // before — a review created without a purpose must not notice this feature exists.
  // An identity.proposal item has its own card and decision form.
  const proposal = proposalPayload(review);
  const identity = isIdentityReview(review) || proposal !== null;
  const naming = namingPayload(review);
  const merge = mergePayload(review);
  const [selectedOccurrenceId, setSelectedOccurrenceId] = useState<string | null>(null);
  const [prefilledEntityId, setPrefilledEntityId] = useState<string | null>(null);

  const useMatch = useCallback((match: RankedMatch) => {
    // Fills the decision form rather than submitting. A strong match is a suggestion, and a
    // review exists precisely so a person confirms it.
    setPrefilledEntityId(match.entityId);
  }, []);

  // A stale persisted tab must not leave the panel area blank: `identity` only exists on an
  // identity review, and `checklist` is replaced by the identity panel on one.
  const resolvedPanel: WorkspacePanel =
    activePanel === 'identity' && !identity
      ? 'details'
      : activePanel === 'checklist' && identity
        ? 'identity'
        : activePanel;

  const participants = useMemo(
    () =>
      Array.from(new Set([...review.assignees, ...review.mentionedUsers, review.createdBy])).filter(
        Boolean
      ),
    [review.assignees, review.mentionedUsers, review.createdBy]
  );

  const activeSegmentLabel = useMemo(() => {
    if (!activeSegmentId) return null;
    for (const asset of review.assets) {
      const seg = asset.subjects.find((s) => subjectKeyOf(s) === activeSegmentId);
      if (seg) return seg.label || describeExtent(seg.ref.extent);
    }
    return null;
  }, [activeSegmentId, review.assets]);

  /** Warn (never block) when an annotation lands outside the active segment. */
  const warnOutOfSegment = useCallback(
    (segmentId: string | null) => {
      if (!segmented || !segmentId) return;
      const known = review.assets.some((a) =>
        a.subjects.some((s) => subjectKeyOf(s) === segmentId)
      );
      if (!known) toast.warning(t('WORKSPACE.ANNOTATIONS.OUT_OF_SEGMENT'));
    },
    [segmented, review.assets, t]
  );

  /**
   * On a video viewer (frameStepping), the current frame a region belongs to and its
   * frameContext; a region extent carries the frame as `frameTime`. Null for
   * other viewers (an image region has no moment).
   */
  const videoFrame = useCallback((): {
    frameMs: number | null;
    frameContext?: CreateAnnotationInput['frameContext'];
  } => {
    if (!viewer?.capabilities.frameStepping) return { frameMs: null };
    return {
      frameMs: playbackPositionMs,
      frameContext: viewer.getFrameContext() ?? undefined,
    };
  }, [viewer, playbackPositionMs]);

  /** Commit a region gesture as a REGION annotation (gesture-commit POST). */
  const commitRegion = useCallback(
    ({ region }: RegionCommit) => {
      const { frameMs, frameContext } = videoFrame();
      const input: CreateAnnotationInput = {
        commentType: 'REGION',
        body: '',
        extent: regionExtent(region, frameMs),
        subjectKey: activeSegmentId,
        ...(frameContext ? { frameContext } : {}),
      };
      warnOutOfSegment(activeSegmentId);
      createAnnotation.mutate(input, {
        onSuccess: openEditorFor,
        onError: () => toast.error(t('WORKSPACE.ANNOTATIONS.CREATE_FAILED')),
      });
    },
    [activeSegmentId, createAnnotation, warnOutOfSegment, videoFrame, openEditorFor, t]
  );

  /** Commit a pin as a REGION annotation with a zero-size box at the point. */
  const commitPin = useCallback(
    (point: { x: number; y: number }) => {
      const { frameMs, frameContext } = videoFrame();
      const input: CreateAnnotationInput = {
        commentType: 'REGION',
        body: '',
        extent: regionExtent(
          {
            x: Math.min(point.x, 0.98),
            y: Math.min(point.y, 0.98),
            width: 0.02,
            height: 0.02,
          },
          frameMs
        ),
        subjectKey: activeSegmentId,
        ...(frameContext ? { frameContext } : {}),
      };
      warnOutOfSegment(activeSegmentId);
      createAnnotation.mutate(input, {
        onSuccess: openEditorFor,
        onError: () => toast.error(t('WORKSPACE.ANNOTATIONS.CREATE_FAILED')),
      });
    },
    [activeSegmentId, createAnnotation, warnOutOfSegment, videoFrame, openEditorFor, t]
  );

  /** Add a positional (timecode / page) annotation at the current viewer position. */
  const addPositional = useCallback(() => {
    const handle = viewer;
    if (!handle) return;
    const caps = handle.capabilities;
    let input: CreateAnnotationInput;
    if (caps.timeline) {
      input = {
        commentType: 'TIMECODE',
        body: '',
        extent: timePointExtent(playbackPositionMs),
        frameContext: caps.frameStepping ? (handle.getFrameContext() ?? undefined) : undefined,
        subjectKey: activeSegmentId,
      };
    } else {
      // Paged / generic → an ASSET note.
      input = { commentType: 'ASSET', body: '', subjectKey: activeSegmentId };
    }
    warnOutOfSegment(activeSegmentId);
    createAnnotation.mutate(input, {
      onError: () => toast.error(t('WORKSPACE.ANNOTATIONS.CREATE_FAILED')),
    });
  }, [viewer, playbackPositionMs, activeSegmentId, createAnnotation, warnOutOfSegment, t]);

  const goNext = useCallback(async () => {
    // Not a member of this queue (or it is gone): nothing to take from here.
    const next: Review | null = await nextReview.mutateAsync(review.queueId).catch(() => null);
    if (next?.reviewId) {
      actions.reset();
      navigate({ to: '/review/$reviewId', params: { reviewId: next.reviewId } });
    } else {
      toast(t('NEXT_REVIEW.EMPTY'));
      navigate({ to: '/review' });
    }
  }, [nextReview, review.queueId, actions, navigate, t]);

  const regionAnnotations = useMemo(
    () =>
      annotations.filter((a) => a.extent?.kind === 'region' && a.revisionCycle === selectedCycle),
    [annotations, selectedCycle]
  );

  return (
    <div className="flex h-[calc(100vh-4rem)] w-full flex-col">
      {/* Header */}
      {/*
        `min-w-0` on the title group is what lets `truncate` work: without it a flex child
        never shrinks below its content, so a long title pushed Next Review off screen.
      */}
      <div className="flex items-center justify-between gap-3 border-b border-border px-4 py-2">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <Button
            variant="ghost"
            size="sm"
            className="shrink-0 whitespace-nowrap"
            onPress={() => navigate({ to: '/review' })}
          >
            <ArrowLeft size={16} />
            {t('DETAIL.BACK')}
          </Button>
          <h1 className="min-w-0 truncate text-lg font-semibold text-text" title={review.title}>
            {review.title}
          </h1>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {canResubmit && (
            <Button
              variant="primary"
              size="sm"
              isDisabled={resubmit.isPending}
              onPress={() =>
                resubmit.mutate(
                  {},
                  {
                    onSuccess: () => toast.success(t('WORKSPACE.RESUBMIT.SUCCESS')),
                    onError: () => toast.error(t('WORKSPACE.RESUBMIT.FAILED')),
                  }
                )
              }
            >
              <RotateCcw size={16} />
              {t('WORKSPACE.RESUBMIT.ACTION')}
            </Button>
          )}
          <Button variant="ghost" size="sm" onPress={goNext} isDisabled={nextReview.isPending}>
            <SkipForward size={16} />
            {t('NEXT_REVIEW.ACTION')}
          </Button>
        </div>
      </div>

      <ClaimBar review={review} frozen={frozen} />

      <div className="flex min-h-0 flex-1">
        {/* Segment rail (segmented only) */}
        {segmented && (
          <aside className="w-56 shrink-0 border-r border-border">
            <SegmentRail
              assets={review.assets}
              segmentStates={subjectStatesOf(review)}
              activeSegmentId={activeSegmentId}
              viewer={viewer}
              onActivate={actions.setActiveSegmentId}
            />
          </aside>
        )}

        {/* Centre: viewer + overlay + toolbar */}
        <main className="flex min-w-0 flex-1 flex-col">
          {/*
            The annotation toolbar is single-viewer only. In comparison mode a drawn box has
            no unambiguous target — two faces, one gesture — so the tool surface is withheld
            rather than left armed over an ambiguous canvas.
          */}
          {merge ? null : (
            <div className="border-b border-border px-3 py-2">
              <AnnotationToolbar
                capabilities={capabilities}
                activeTool={activeTool}
                color={toolColor}
                activeSegmentLabel={activeSegmentLabel}
                disabled={frozen || !canAnnotate}
                disabledReason={annotateReason}
                onToolChange={actions.setActiveTool}
                onColorChange={actions.setToolColor}
              />
            </div>
          )}
          {merge ? (
            <ComparisonViewers
              assets={review.assets}
              labels={[
                merge.evidence?.left?.name || merge.leftEntityId,
                merge.evidence?.right?.name || merge.rightEntityId,
              ]}
            />
          ) : (
            <div className="relative min-h-0 flex-1 bg-black/40">
              {primaryAsset && mediaUrl ? (
                <Suspense
                  fallback={
                    <div className="flex h-full items-center justify-center" role="status">
                      <Spinner size="lg" />
                      <span className="sr-only">{t('WORKSPACE.VIEWER.LOADING')}</span>
                    </div>
                  }
                >
                  {/* eslint-disable-next-line react-hooks/static-components -- Viewer is dynamically selected from the registry by asset type */}
                  <Viewer
                    asset={{
                      assetId: primaryAsset.assetId,
                      url: mediaUrl,
                      format: playback?.format,
                      type: primaryAsset.type,
                    }}
                    handleRef={setViewerRef}
                    events={{
                      onTimeUpdate: actions.setPlaybackPositionMs,
                    }}
                  />
                </Suspense>
              ) : (
                <div className="flex h-full items-center justify-center text-sm text-text-secondary">
                  {t('WORKSPACE.VIEWER.NO_ASSET')}
                </div>
              )}

              <AnnotationOverlay
                viewer={viewer}
                activeTool={frozen || !canAnnotate ? null : activeTool}
                color={toolColor}
                annotations={regionAnnotations}
                selectedId={selectedAnnotationId}
                onCommitRegion={commitRegion}
                onCommitPin={commitPin}
                onSelect={(id) => {
                  setSelectedAnnotationId(id);
                  // The author can reopen their own note at the marker; others read it in
                  // the Notes tab.
                  const a = annotations.find((x) => x.annotationId === id);
                  if (!frozen && a?.author.id === currentUserId) setEditingAnnotationId(id);
                }}
                reviewId={review.reviewId}
                editingId={frozen ? null : editingAnnotationId}
                onCloseEditor={() => setEditingAnnotationId(null)}
              />
            </div>
          )}
        </main>

        {/* Right: tabbed panels + decision panel */}
        <aside className="flex w-96 shrink-0 flex-col border-l border-border">
          <Tabs
            selectedKey={resolvedPanel}
            onSelectionChange={(key) => actions.setActivePanel(key as WorkspacePanel)}
            className="flex min-h-0 flex-1 flex-col"
          >
            <TabList
              aria-label={t('WORKSPACE.PANELS.ARIA_LABEL')}
              className="border-b border-border"
            >
              <Tab id="details">{t('WORKSPACE.PANELS.DETAILS')}</Tab>
              <Tab id="conversation">{t('WORKSPACE.PANELS.CONVERSATION')}</Tab>
              {/*
                The identity panel REPLACES the checklist rather than joining it. A
                generic tick-list is not how an identity decision is made, and offering both
                would suggest the checklist governs whether the decision can be submitted —
                which for an identity review it does not.
              */}
              {identity ? (
                <Tab id="identity">{t('WORKSPACE.PANELS.IDENTITY')}</Tab>
              ) : (
                <Tab id="checklist">{t('WORKSPACE.PANELS.CHECKLIST')}</Tab>
              )}
              <Tab id="history">{t('WORKSPACE.PANELS.HISTORY')}</Tab>
            </TabList>
            <div className="min-h-0 flex-1 overflow-auto">
              <TabPanel id="details">
                <DetailsPanel review={review} reviewType={reviewType} />
              </TabPanel>
              <TabPanel id="conversation" className="h-full">
                <AnnotationPanel
                  reviewId={review.reviewId}
                  revisionCycle={selectedCycle}
                  currentUserId={currentUserId}
                  participants={participants}
                  annotations={annotations}
                  isLoading={annotationsLoading}
                  frozen={frozen || selectedCycle !== review.revisionCycle}
                  selectedId={selectedAnnotationId}
                  onSelect={setSelectedAnnotationId}
                  onAddPositional={addPositional}
                  canAddPositional={
                    canAnnotate && Boolean(capabilities?.timeline || capabilities?.pages)
                  }
                />
              </TabPanel>
              {identity ? (
                <TabPanel id="identity">
                  {proposal ? (
                    <div className="p-3">
                      <IdentityProposalCard review={review} showDecision={false} />
                    </div>
                  ) : naming ? (
                    <IdentityCandidatePanel
                      payload={naming}
                      viewer={viewer}
                      selectedOccurrenceId={selectedOccurrenceId}
                      onSelectOccurrence={setSelectedOccurrenceId}
                      onUseMatch={useMatch}
                    />
                  ) : (
                    // A merge review's evidence is the two panes themselves, so there is no
                    // third gallery to show — the panel says what the reviewer is comparing.
                    <div className="space-y-1 p-3 text-sm text-text-secondary">
                      <p>{t('IDENTITY.MERGE.PANEL_HINT')}</p>
                    </div>
                  )}
                </TabPanel>
              ) : (
                <TabPanel id="checklist">
                  <ChecklistPanel
                    reviewType={reviewType}
                    checklist={checklist}
                    disabled={frozen}
                    onToggle={toggleChecklistItem}
                  />
                </TabPanel>
              )}
              <TabPanel id="history">
                <RevisionHistoryPanel
                  currentCycle={review.revisionCycle}
                  selectedCycle={selectedCycle}
                  decisions={review.decisions ?? []}
                  onSelectCycle={setSelectedCycle}
                />
              </TabPanel>
            </div>
          </Tabs>

          {/* Shown on every open review. Actions this caller may not take are disabled with
              the server's reason (review.viewer), so the panel never changes shape. */}
          {!frozen && (
            <Surface variant="panel" className="border-t border-border">
              {/*
                Identity reviews do not resolve through the generic approve/reject vocabulary
                (they carry a structured identity decision), so the decision surface is replaced rather than extended.
                Keeping both would let a reviewer approve an identity review without saying
                who the person is — which is the only thing the review was asking.
              */}
              {proposal ? (
                <div className="p-3">
                  <IdentityProposalDecision
                    reviewId={review.reviewId}
                    payload={proposal}
                    onDecided={goNext}
                  />
                </div>
              ) : identity ? (
                <IdentityDecisionPanel
                  review={review}
                  prefilledEntityId={prefilledEntityId}
                  onDecided={goNext}
                  onNextCandidate={goNext}
                />
              ) : (
                <DecisionPanel
                  review={review}
                  reviewType={reviewType}
                  checklist={checklist}
                  activeSegmentId={activeSegmentId}
                  activeSegmentLabel={activeSegmentLabel}
                  onDecided={goNext}
                />
              )}
            </Surface>
          )}
        </aside>
      </div>
    </div>
  );
}
