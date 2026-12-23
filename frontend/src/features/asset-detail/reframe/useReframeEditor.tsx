/**
 * useReframeEditor — Reframe mode on the asset's video: pick a plan (a ratio and an optional
 * name), edit its crop boxes, and save, send for review or render it. Each step is optional:
 * Save makes the version current (unless the plan is held for review), and Render renders
 * what is on screen, saved or not.
 *
 * Returns two pieces for the VideoStage to place: `overlay` goes over the picture (the crop
 * box of the span under the playhead) and `toolbar` sits between the player and the marker
 * drawer (ratio, span strip, actions). One hook owns the working plan so both pieces edit the
 * same spans.
 *
 * Timing edits are split and merge only, so the spans stay contiguous by construction; the
 * Asset Service refuses a gap or overlap on save anyway. Every action is a button; the box
 * itself takes arrow keys and `[` / `]`.
 */
import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { clsx } from 'clsx';

import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { toast } from '@/shared/toast';
import { resolveAssetFrameRate } from '@/shared/utils/assetFrameRate';
import { frameToMs, msToFrame } from '@/shared/utils/timecode';

import {
  useDetailPlayerCurrentTime,
  useDetailPlayerDuration,
} from '../store/detailPlayerTimeStore';
import { RequestReviewDialog } from '@/features/review/components/request';
import { timeRangeExtent } from '@/features/review/utils/subjects';

import { executionKeys } from '@/features/pipelines/api/executions';

import { assetDetailKeys } from '../api/keys';
import { StaleBaseError } from '../api/segment-write';
import { useSelectedMarker } from '../store';
import { CropOverlay } from './CropOverlay';
import {
  PRESET_RATIOS,
  RatioError,
  fitBox,
  mergeWithNext,
  startingPlan,
  parseRatio,
  planNameSlug,
  planNamespace,
  samePlan,
  spanIndexAt,
  splitAt,
  withBox,
  type CropSpan,
  type PlanRef,
  type RatioSpec,
  type SourceSize,
} from './cropPlanModel';
import {
  useCropPlanLane,
  useCropPlans,
  usePromoteCropPlanDraft,
  useHoldCropPlanForReview,
  useInferCropPlan,
  useRenderCropPlan,
  useRenderOutcome,
  useSaveCropPlan,
} from './useCropPlan';

export interface ReframeEditorAsset {
  assetId: string;
  type?: string;
  typeMetadata?: unknown;
  /** The asset's owner, excluded from the reviewer picker. */
  ownerId?: string | null;
}

function sourceOf(typeMetadata: unknown): SourceSize | null {
  const meta = (typeMetadata ?? {}) as { width?: unknown; height?: unknown };
  const width = Number(meta.width);
  const height = Number(meta.height);
  return width > 0 && height > 0 ? { width, height } : null;
}

function fmt(ms: number): string {
  const total = Math.max(0, ms) / 1000;
  const m = Math.floor(total / 60);
  const s = total - m * 60;
  return `${m}:${s.toFixed(2).padStart(5, '0')}`;
}

/** Whether the lane's candidate is a draft newer than the current version. */
export function isDraftPending(draft: number | null, approved: number | null): boolean {
  return draft != null && (approved == null || draft > approved);
}

export function useReframeEditor(
  asset: ReframeEditorAsset,
  onSeek: (seconds: number) => void
): { overlay: ReactNode; toolbar: ReactNode } {
  const { t } = useI18n(['assets']);
  const source = sourceOf(asset.typeMetadata);
  const frameRate = resolveAssetFrameRate(asset);
  const frameMs = frameRate ? 1000 / frameRate.value : 40;
  const currentMs = useDetailPlayerCurrentTime() * 1000;
  const durationMs = useDetailPlayerDuration() * 1000;

  // Open on the plan already in view: a crop-plan segment selected in the Segments tab or
  // on its lane, else the first preset ratio's default plan.
  const plans = useCropPlans(asset.assetId);
  const selection = useSelectedMarker(asset.assetId);
  const [plan, setPlan] = useState<PlanRef>(() => {
    const bar = selection ? plans.find((p) => p.barIds.includes(selection.barId)) : null;
    return bar?.plan ?? { ratio: PRESET_RATIOS[0], name: '' };
  });
  const ratio = plan.ratio;
  const [customText, setCustomText] = useState('');
  const [customError, setCustomError] = useState<string | null>(null);
  const [nameText, setNameText] = useState(plan.name);
  const [nameError, setNameError] = useState<string | null>(null);
  const [preview, setPreview] = useState(false);

  const lane = useCropPlanLane(asset.assetId, plan);
  // A draft is only pending when it is NEWER than the approved version: promoting a draft
  // moves `production` but leaves `candidate` where it was, so after an approval the
  // candidate alias still names the version just approved, or an older one.
  const draftPending = isDraftPending(lane.draft.version, lane.approved.version);
  const loaded = draftPending ? lane.draft : lane.approved;
  const loadedAlias: 'candidate' | 'production' = draftPending ? 'candidate' : 'production';
  const [spans, setSpans] = useState<CropSpan[]>([]);
  const [loadedKey, setLoadedKey] = useState<string>('');

  // What the editor starts from: the newest saved version (draft, else approved), or a new
  // plan when the ratio has none, so there is no empty state to get past first.
  const isNewPlan = !lane.isLoading && loaded.version == null;
  const base = startingPlan(loaded, durationMs, source, ratio);
  // Load it whenever the ratio or version changes. Adjusted during render rather than in an
  // effect, so the plan and the version it came from can never be one render apart.
  const key = `${lane.namespace}@${loaded.version ?? 'new'}`;
  if (!lane.isLoading && !lane.isFetchingMore && base && key !== loadedKey) {
    setLoadedKey(key);
    setSpans(base);
  }

  const save = useSaveCropPlan(asset.assetId);
  const promoteDraft = usePromoteCropPlanDraft(asset.assetId);
  const render = useRenderCropPlan(asset.assetId);
  const infer = useInferCropPlan(asset.assetId);
  const queryClient = useQueryClient();
  // While an inference run is pending, re-read the lane every 10 s (up to 20 minutes) so
  // its draft appears without a reload.
  const [inferWaitingFrom, setInferWaitingFrom] = useState<{
    version: number | null;
    at: number;
  } | null>(null);
  useEffect(() => {
    if (!inferWaitingFrom) return;
    const timer = window.setInterval(() => {
      if (Date.now() - inferWaitingFrom.at > 20 * 60 * 1000) {
        setInferWaitingFrom(null);
        return;
      }
      void queryClient.invalidateQueries({
        predicate: (query) => query.queryKey.includes(lane.namespace),
      });
    }, 10_000);
    return () => window.clearInterval(timer);
  }, [inferWaitingFrom, queryClient, lane.namespace]);
  if (
    inferWaitingFrom &&
    lane.draft.version != null &&
    lane.draft.version !== inferWaitingFrom.version
  ) {
    setInferWaitingFrom(null);
    toast.success(t('REFRAME.INFER_DONE', { version: lane.draft.version }));
  }

  // A started render is followed until it settles, so a failure says why (the job's own
  // error) instead of leaving the person to find it in Pipelines.
  const [rendering, setRendering] = useState<{ runGroupId: string; at: number } | null>(null);
  useRenderOutcome(rendering, (outcome) => {
    setRendering(null);
    if (outcome.state === 'succeeded') {
      toast.success(t('REFRAME.RENDER_DONE'));
      void queryClient.invalidateQueries({ queryKey: assetDetailKeys.detail(asset.assetId) });
      // The Files tab's "running" banner reads the asset's executions: refresh it too, so it
      // does not still say running beside the "done" toast.
      void queryClient.invalidateQueries({ queryKey: executionKeys.lists() });
    } else if (outcome.state === 'failed') {
      void queryClient.invalidateQueries({ queryKey: executionKeys.lists() });
      toast.error(t('REFRAME.RENDER_JOB_FAILED'), {
        description: outcome.message ?? t('REFRAME.RENDER_JOB_FAILED_NO_REASON'),
      });
    }
  });

  // An untouched new plan is not a change: switching ratio away from it asks nothing.
  const dirty = base ? !samePlan(spans, base) : false;
  const activeIndex = spanIndexAt(spans, currentMs);
  const active = activeIndex >= 0 ? spans[activeIndex] : null;
  const sizeMismatch =
    !!loaded.source &&
    !!source &&
    (loaded.source.width !== source.width || loaded.source.height !== source.height);
  // Held for a review: a save lands as a draft, and the version under review becomes current
  // when the review is approved, not from here.
  const hold = lane.reviewHold;
  // An unedited draft (an Inference draft) can be made current as it is.
  const canUseDraft = !dirty && draftPending && !hold;
  const canSave = !sizeMismatch && (dirty || isNewPlan || canUseDraft);
  const canSendForReview = !sizeMismatch && !hold && spans.length > 0;
  const [reviewVersion, setReviewVersion] = useState<number | null>(null);
  const holdForReview = useHoldCropPlanForReview(asset.assetId);
  const canRender = !sizeMismatch && spans.length > 0;

  const snap = (ms: number) => (frameRate ? frameToMs(msToFrame(ms, frameRate), frameRate) : ms);

  const choosePlan = (next: PlanRef) => {
    if (planNamespace(next) === lane.namespace) return;
    if (dirty && !window.confirm(t('REFRAME.DISCARD_CONFIRM'))) return;
    setPlan(next);
    setNameText(next.name);
    setNameError(null);
    setLoadedKey('');
  };
  // A ratio keeps the plan's name: "TikTok" on 9:16, then "TikTok" on 1:1.
  const chooseRatio = (next: RatioSpec) => choosePlan({ ratio: next, name: plan.name });

  const applyName = () => {
    try {
      planNameSlug(nameText);
      setNameError(null);
      choosePlan({ ratio, name: nameText.trim() });
    } catch (error) {
      setNameError(error instanceof RatioError ? error.message : String(error));
    }
  };

  const applyCustom = () => {
    try {
      const parsed = parseRatio(customText);
      setCustomError(null);
      chooseRatio(parsed);
    } catch (error) {
      setCustomError(error instanceof RatioError ? error.message : String(error));
    }
  };

  const updateActiveBox = (box: CropSpan['box']) => {
    if (activeIndex < 0) return;
    setSpans((current) => current.map((s, i) => (i === activeIndex ? withBox(s, box) : s)));
  };

  const baseRef = loaded.version != null ? { alias: loadedAlias, version: loaded.version } : null;
  const saveFailed = (error: unknown) =>
    toast.error(error instanceof StaleBaseError ? t('REFRAME.STALE') : t('REFRAME.SAVE_FAILED'), {
      description: error instanceof Error ? error.message : undefined,
    });

  const doSave = async () => {
    if (!source) return;
    try {
      if (canUseDraft && lane.draft.version != null) {
        // Nothing edited: make the draft current instead of writing a copy of it.
        await promoteDraft.mutateAsync({ namespace: lane.namespace, version: lane.draft.version });
        toast.success(t('REFRAME.DRAFT_USED', { version: lane.draft.version }));
        return;
      }
      const result = await save.mutateAsync({ plan, spans, source, base: baseRef });
      toast.success(
        result?.alias === 'candidate'
          ? t('REFRAME.SAVED_IN_REVIEW', { version: result?.version ?? '' })
          : t('REFRAME.SAVED_CURRENT', { version: result?.version ?? '' })
      );
    } catch (error) {
      saveFailed(error);
    }
  };

  // A review pins a saved version, so unsaved edits are saved first, as a draft: the plan
  // stays as it was until the review approves them.
  const doSendForReview = async () => {
    if (!source) return;
    if (!dirty && !isNewPlan && loaded.version != null) {
      setReviewVersion(loaded.version);
      return;
    }
    try {
      const result = await save.mutateAsync({
        plan,
        spans,
        source,
        base: baseRef,
        destination: 'candidate',
      });
      if (result?.version != null) setReviewVersion(result.version);
    } catch (error) {
      saveFailed(error);
    }
  };

  // The review's one subject is the whole clip, pinned to the version being reviewed: the
  // hold reads the version from the review, so what is reviewed is what is published.
  const reviewSubjects =
    reviewVersion != null
      ? [
          {
            ref: {
              kind: 'asset_segment' as const,
              assetId: asset.assetId,
              extent: timeRangeExtent(0, Math.max(1, Math.round(durationMs))),
            },
            label: t('REFRAME.REVIEW_SUBJECT', {
              ratio: plan.name ? `${ratio.label} · ${plan.name}` : ratio.label,
              version: reviewVersion,
            }),
            metadata: {
              include: 'all' as const,
              versions: { [lane.namespace]: reviewVersion },
            },
          },
        ]
      : [];

  const holdAfterCreate = async (review: { reviewId: string }) => {
    try {
      await holdForReview.mutateAsync({ namespace: lane.namespace, reviewId: review.reviewId });
    } catch (error) {
      toast.error(t('REFRAME.REVIEW_HOLD_FAILED'), {
        description: error instanceof Error ? error.message : undefined,
      });
    }
  };

  const doInfer = async () => {
    if (dirty && !window.confirm(t('REFRAME.DISCARD_CONFIRM'))) return;
    try {
      await infer.mutateAsync({ ratio });
      setInferWaitingFrom({ version: lane.draft.version, at: Date.now() });
      toast.success(t('REFRAME.INFER_STARTED'));
    } catch (error) {
      toast.error(t('REFRAME.INFER_FAILED'), {
        description: error instanceof Error ? error.message : undefined,
      });
    }
  };

  // What is on screen: the saved version when nothing is edited (so the rendition names it),
  // else the spans themselves. Neither saving nor review is needed.
  const doRender = async () => {
    if (!source) return;
    try {
      if (!dirty && loaded.version != null) {
        const launched = await render.mutateAsync({ plan, version: loaded.version });
        if (launched?.runGroupId) setRendering({ runGroupId: launched.runGroupId, at: Date.now() });
        toast.success(t('REFRAME.RENDER_STARTED', { version: loaded.version }));
      } else {
        const launched = await render.mutateAsync({ plan, spans, source });
        if (launched?.runGroupId) setRendering({ runGroupId: launched.runGroupId, at: Date.now() });
        toast.success(t('REFRAME.RENDER_STARTED_UNSAVED'));
      }
    } catch (error) {
      toast.error(t('REFRAME.RENDER_FAILED'), {
        description: error instanceof Error ? error.message : undefined,
      });
    }
  };

  const spanStrip = useMemo(() => {
    const total = Math.max(durationMs, spans[spans.length - 1]?.endMs ?? 0, 1);
    return spans.map((span, i) => ({
      span,
      i,
      left: (span.startMs / total) * 100,
      width: ((span.endMs - span.startMs) / total) * 100,
    }));
  }, [spans, durationMs]);

  if (!source) {
    return {
      overlay: null,
      toolbar: (
        <div className="px-3 py-2 text-sm text-text-secondary" data-testid="reframe-toolbar">
          {t('REFRAME.NO_SOURCE_SIZE')}
        </div>
      ),
    };
  }

  const overlay = active ? (
    <CropOverlay
      box={active.box}
      source={source}
      ratio={ratio}
      onChange={updateActiveBox}
      preview={preview}
      label={t('REFRAME.BOX_LABEL', {
        index: activeIndex + 1,
        count: spans.length,
        start: fmt(active.startMs),
        end: fmt(active.endMs),
      })}
    />
  ) : null;

  const busy =
    save.isPending ||
    promoteDraft.isPending ||
    render.isPending ||
    infer.isPending ||
    holdForReview.isPending;
  // Inference drafts the preset ratios' default plans (the lanes Smart-Crop-Analyze writes).
  const inferButton =
    ratio.smartCrop && ratio.preset && !plan.name ? (
      <Button
        size="sm"
        variant="outline"
        isDisabled={busy || inferWaitingFrom != null}
        onPress={() => void doInfer()}
      >
        {inferWaitingFrom ? t('REFRAME.INFER_WAITING') : t('REFRAME.INFER')}
      </Button>
    ) : null;
  const sourceLabel = (s: CropSpan['source']) => t(`REFRAME.SOURCE_${s.toUpperCase()}`);
  function planLabel(p: PlanRef): string {
    return p.name
      ? `${p.ratio.label} · ${p.name}`
      : t('REFRAME.PLAN_DEFAULT', { ratio: p.ratio.label });
  }

  const toolbar = (
    <div
      className="flex w-full flex-col gap-2 border-y border-border bg-surface-variant px-3 py-2"
      data-testid="reframe-toolbar"
      role="region"
      aria-label={t('REFRAME.TITLE')}
    >
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-1 text-sm">
          <span className="font-medium">{t('REFRAME.PLAN')}</span>
          <select
            className="rounded border border-border bg-surface px-2 py-1 text-sm"
            value={lane.namespace}
            data-testid="reframe-plan-picker"
            onChange={(e) => {
              const picked = plans.find((p) => p.namespace === e.target.value);
              if (picked) choosePlan(picked.plan);
            }}
          >
            {plans.some((p) => p.namespace === lane.namespace) ? null : (
              <option value={lane.namespace}>{planLabel(plan)}</option>
            )}
            {plans.map((p) => (
              <option key={p.namespace} value={p.namespace}>
                {planLabel(p.plan)}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-1 text-sm">
          <span className="sr-only">{t('REFRAME.PLAN_NAME')}</span>
          <input
            className="w-40 rounded border border-border bg-surface px-2 py-1 text-sm"
            value={nameText}
            placeholder={t('REFRAME.PLAN_NAME_PLACEHOLDER')}
            aria-label={t('REFRAME.PLAN_NAME')}
            aria-invalid={nameError != null}
            data-testid="reframe-plan-name"
            onChange={(e) => setNameText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') applyName();
            }}
          />
          <Button
            size="sm"
            variant="ghost"
            isDisabled={nameText.trim() === plan.name}
            onPress={applyName}
          >
            {t('REFRAME.PLAN_USE')}
          </Button>
        </label>
        {nameError ? (
          <span className="text-xs text-danger" role="alert">
            {nameError}
          </span>
        ) : null}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-medium">{t('REFRAME.RATIO')}</span>
        <div className="flex flex-wrap gap-1" role="radiogroup" aria-label={t('REFRAME.RATIO')}>
          {PRESET_RATIOS.map((preset) => (
            <Button
              key={preset.key}
              size="sm"
              variant={ratio.key === preset.key ? 'primary' : 'outline'}
              onPress={() => chooseRatio(preset)}
              aria-pressed={ratio.key === preset.key}
            >
              {preset.label}
            </Button>
          ))}
          {!ratio.preset ? (
            <Button size="sm" variant="primary" aria-pressed>
              {ratio.label}
            </Button>
          ) : null}
        </div>
        <label className="flex items-center gap-1 text-sm">
          <span className="sr-only">{t('REFRAME.CUSTOM')}</span>
          <input
            className="w-20 rounded border border-border bg-surface px-2 py-1 text-sm"
            value={customText}
            placeholder={t('REFRAME.CUSTOM_PLACEHOLDER')}
            aria-invalid={customError != null}
            onChange={(e) => setCustomText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') applyCustom();
            }}
          />
          <Button size="sm" variant="ghost" onPress={applyCustom}>
            {t('REFRAME.CUSTOM_USE')}
          </Button>
        </label>
        {customError ? (
          <span className="text-xs text-danger" role="alert">
            {customError}
          </span>
        ) : null}
        <span className="ml-auto text-xs text-text-secondary" data-testid="reframe-status">
          {isNewPlan
            ? t('REFRAME.NEW_PLAN_STATUS')
            : t('REFRAME.STATUS', {
                draft: draftPending ? lane.draft.version : '—',
                approved: lane.approved.version ?? '—',
              })}
          {dirty ? ` · ${t('REFRAME.UNSAVED')}` : ''}
          {hold ? (
            <>
              {' · '}
              <Link
                className="underline"
                to="/review/$reviewId"
                params={{ reviewId: hold.reviewId }}
                data-testid="reframe-review-hold"
              >
                {hold.status === 'rejected'
                  ? t('REFRAME.REVIEW_REJECTED', { version: hold.version })
                  : hold.status === 'approved'
                    ? t('REFRAME.REVIEW_APPROVED', { version: hold.version })
                    : t('REFRAME.IN_REVIEW', { version: hold.version })}
              </Link>
            </>
          ) : null}
        </span>
      </div>

      {sizeMismatch && loaded.source ? (
        <div className="text-sm text-danger" role="alert">
          {t('REFRAME.SIZE_MISMATCH', {
            drawn: `${loaded.source.width}x${loaded.source.height}`,
            actual: `${source.width}x${source.height}`,
          })}
        </div>
      ) : null}

      {spans.length === 0 ? (
        // Only while the lane or the media's duration is still loading.
        <div className="text-sm">{t('REFRAME.LOADING')}</div>
      ) : (
        <>
          <div
            className="relative h-7 w-full overflow-hidden rounded bg-surface"
            data-testid="reframe-spans"
          >
            {spanStrip.map(({ span, i, left, width }) => (
              <button
                key={`${span.startMs}-${i}`}
                type="button"
                className={clsx(
                  'absolute top-0 h-full border-r border-border px-1 text-left text-[11px]',
                  i === activeIndex ? 'bg-amber-400/40' : 'bg-surface-bg hover:bg-amber-400/20',
                  span.source === 'inference' && 'italic'
                )}
                style={{ left: `${left}%`, width: `${width}%` }}
                aria-current={i === activeIndex}
                aria-label={t('REFRAME.SPAN_LABEL', {
                  index: i + 1,
                  start: fmt(span.startMs),
                  end: fmt(span.endMs),
                  source: sourceLabel(span.source),
                })}
                onClick={() => onSeek(span.startMs / 1000)}
              >
                <span className="truncate">{sourceLabel(span.source)}</span>
              </button>
            ))}
            <div
              className="pointer-events-none absolute top-0 h-full w-px bg-white"
              style={{
                left: `${(currentMs / Math.max(durationMs, spans[spans.length - 1].endMs, 1)) * 100}%`,
              }}
            />
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              variant="outline"
              onPress={() => setSpans((s) => splitAt(s, snap(currentMs), frameMs))}
            >
              {t('REFRAME.SPLIT')}
            </Button>
            <Button
              size="sm"
              variant="outline"
              isDisabled={activeIndex < 0 || activeIndex >= spans.length - 1}
              onPress={() => setSpans((s) => mergeWithNext(s, activeIndex))}
            >
              {t('REFRAME.MERGE')}
            </Button>
            <Button
              size="sm"
              variant="outline"
              isDisabled={!active}
              onPress={() => updateActiveBox(fitBox(source, ratio))}
            >
              {t('REFRAME.RESET_BOX')}
            </Button>
            <Button
              size="sm"
              variant={preview ? 'primary' : 'outline'}
              aria-pressed={preview}
              onPress={() => setPreview((p) => !p)}
            >
              {t('REFRAME.PREVIEW')}
            </Button>
            {inferButton}
            <Button
              size="sm"
              variant="ghost"
              isDisabled={!dirty || busy}
              onPress={() => {
                setSpans(base ?? loaded.spans);
              }}
            >
              {t('REFRAME.DISCARD')}
            </Button>
            <div className="ml-auto flex gap-2">
              <Button
                size="sm"
                variant="primary"
                // A new plan can be saved as it opened (the centred box), and an unedited
                // draft can be made current.
                isDisabled={!canSave || busy}
                onPress={() => void doSave()}
              >
                {t('REFRAME.SAVE')}
              </Button>
              <Button
                size="sm"
                variant="outline"
                isDisabled={!canSendForReview || busy}
                onPress={() => void doSendForReview()}
              >
                {t('REFRAME.SEND_FOR_REVIEW')}
              </Button>
              <Button
                size="sm"
                variant="secondary"
                isDisabled={!canRender || busy}
                onPress={() => void doRender()}
              >
                {t('REFRAME.RENDER')}
              </Button>
            </div>
          </div>
        </>
      )}
      {reviewVersion != null ? (
        <RequestReviewDialog
          isOpen
          onClose={() => setReviewVersion(null)}
          assetId={asset.assetId}
          assetType={asset.type ?? null}
          ownerId={asset.ownerId ?? null}
          fixedSubjects={reviewSubjects}
          onCreated={holdAfterCreate}
        />
      ) : null}
    </div>
  );

  return { overlay, toolbar };
}
