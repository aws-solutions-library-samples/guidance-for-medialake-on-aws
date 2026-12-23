/**
 * AssetBinPanel
 *
 * Browser-local bin of platform references — whole assets and asset segments
 * — with a pipeline launch flow:
 * item list (with selection) → PipelinePicker (eligible pipelines for the
 * selected items, favorites first) → TriggerForm (generated from the
 * pipeline's declaration) → launch via POST pipelines/run-groups → the Activity
 * side, where RunGroupsActivity tracks every launched run group (live counts over
 * WebSocket with poll fallback) beside the downloads a batch produces.
 *
 * Closing the panel never cancels anything — the run-group references live in
 * the store and counts live in the query cache, so reopening resumes the view.
 */

import { useLayoutEffect, useMemo, useState } from 'react';
import {
  X,
  Image,
  Video,
  Music,
  File,
  Check,
  ArchiveX,
  Play,
  ArrowLeft,
  Download,
  FolderPlus,
  Folder,
  Trash2,
  Scissors,
  ExternalLink,
  Tag,
  Database,
} from 'lucide-react';
import { clsx } from 'clsx';
import { SlidePanel } from '@/shared/components/SlidePanel';
import { ApiError } from '@/shared/api';
import {
  useAssetBinItems,
  useAssetBinIsOpen,
  useActiveRunGroup,
  useAssetBinActions,
  useAssetBinView,
  useActivityFocusId,
} from '../store';
import type { BinItem, BinItemDisplay, RunnablePipeline } from '../types';
import {
  runGroupListItems,
  toActiveRunGroup,
  useCreateRunGroup,
  useDismissRunGroup,
  useRunGroupList,
  useRunnablePipelines,
} from '../api/runGroups';
import {
  describeExtent,
  extentDurationMs,
  extentWindowMs,
  toLaunchSubject,
} from '../utils/toBinItem';
import { formatDuration } from '@/shared/utils/format';
import { useAssetPoster } from '@/shared/media/useAssetPoster';
import { serializeExtentParam } from '@/shared/types/ref';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import { useCollections, useAddItems } from '@/features/collections/api';
import { addFailureReasonKeys } from '@/features/collections/api/itemFailures';
import { PipelinePicker } from './PipelinePicker';
import { TriggerForm } from './TriggerForm';
import { RunGroupsActivity } from './RunGroupsActivity';
import { useRunningRunGroupCount } from '../hooks/useRunningRunGroupCount';
import { Button, Tooltip } from '@/config/design-system';
import {
  Checkbox,
  Select,
  SelectItem,
  Spinner,
  ToggleButton,
} from '@/shared/components/ui/primitives';
import { DownloadsActivity, useActiveDownloadCount, useDownloads } from '@/features/downloads';
import type { DownloadQuality } from '@/features/downloads';
import { binDownloadPlan } from '../utils/downloadItems';
import { binTierPlan } from '../utils/tierItems';
// Deep import: the asset-detail barrel would pull the whole detail page into the shell.
import { BulkStorageTierDialog } from '@/features/asset-detail/components/panels/files/BulkStorageTierDialog';
import { useStorageTieringPermissions } from '@/authorization';
import { useAuthUser } from '@/features/auth';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { toast } from '@/shared/components/ui/primitives';
import {
  TIMELINE_ASSET_DRAG_MIME,
  serializeTimelineAssetDrag,
  type TimelineAssetDragItem,
} from '@/shared/dnd';

// Empty = "not yet chosen": the eligibility query then runs unscoped and the
// effective environment is derived from the environments the eligible pipelines
// are actually deployed under. Hardcoding "production" hid pipelines deployed
// only under the "dev" alias.
const DEFAULT_ENVIRONMENT = '';

type BinStep = 'bin' | 'pick' | 'form' | 'collect';

/**
 * Render icon for asset type
 */
function renderAssetIcon(type: BinItemDisplay['type'], className: string) {
  switch (type) {
    case 'image':
      return <Image className={className} />;
    case 'video':
      return <Video className={className} />;
    case 'audio':
      return <Music className={className} />;
    default:
      return <File className={className} />;
  }
}

/**
 * The accessible name of an item states kind and extent FIRST, mirroring
 * `SegmentCard`: "Segment, 01:20.04 to 01:45.12, of Interview A" / "Pages 3 to 4 of
 * Contract.pdf" / "Region at 00:08 of Shot 12". A whole asset reads "video, Interview A".
 */
function itemAccessibleName(
  t: (key: string, opts?: Record<string, unknown>) => string,
  item: BinItem
) {
  const { ref, display } = item;
  if (ref.kind !== 'asset_segment') {
    return t('BIN.ITEM_ASSET_LABEL', { type: display.type, name: display.name });
  }
  const extent = describeExtent(ref.extent, display.frameRate);
  if (ref.extent.kind === 'page_range') {
    return t('BIN.ITEM_PAGES_LABEL', { extent, name: display.name });
  }
  if (ref.extent.kind === 'region') {
    return t('BIN.ITEM_REGION_LABEL', { extent, name: display.name });
  }
  return t('BIN.ITEM_SEGMENT_LABEL', { extent, name: display.name });
}

/**
 * One item in the bin. An asset segment renders as a TIMECODED item (owner decision):
 * `in → out` and duration, the parent asset, and the originating lane when provenance is
 * present ("drawn" when it is absent).
 */
/**
 * The timeline drag source for a bin item, or null when it cannot become a clip: a whole
 * video asset, or a time-range segment of one.
 */
function timelineDragItem(item: BinItem): TimelineAssetDragItem | null {
  const { ref, display } = item;
  if (display.type !== 'video') return null;
  if (ref.kind === 'asset') return { ref, name: display.name, kind: 'video' };
  if (ref.kind === 'asset_segment' && ref.extent.kind === 'time_range') {
    return { ref, name: display.name, kind: 'video' };
  }
  return null;
}

function BinItemRow({
  item,
  dragItems,
  selected,
  onToggleSelect,
  onRemove,
}: {
  item: BinItem;
  /** Items a drag of this row carries, in bin order (the selection when this row is in it). */
  dragItems: BinItem[];
  selected: boolean;
  /** Toggles this row in the selection; the row's own checkbox is the keyboard path. */
  onToggleSelect: () => void;
  onRemove: () => void;
}) {
  const { t } = useI18n(['assets', 'common']);
  const { ref, display } = item;
  const isSegment = ref.kind === 'asset_segment';
  const assetId = ref.kind === 'entity' ? undefined : ref.assetId;
  // Video assets and time-range segments of them can be dragged onto the video-editor
  // timeline, each concatenated as a new clip. Dragging a selected row carries the whole
  // selection in bin order. A custom MIME type keeps the timeline drop target from
  // reacting to anything but our own drags.
  const isDraggable = Boolean(assetId) && timelineDragItem(item) !== null;
  const window = isSegment ? extentWindowMs(ref.extent) : null;
  const durationMs = isSegment ? extentDurationMs(ref.extent) : null;
  const extentLabel = isSegment ? describeExtent(ref.extent, display.frameRate) : null;
  const laneLabel = isSegment
    ? display.lane
      ? t('BIN.ITEM_LANE', { lane: display.lane })
      : t('BIN.ITEM_DRAWN')
    : null;
  const navigate = useNavigate();
  // A segment of a video shows the frame at its in point (several moments of one asset
  // are told apart at a glance); anything else its own poster.
  const framePoster = useAssetPoster({
    assetId,
    thumbnail: display.thumbnail,
    enabled: Boolean(window) && display.type === 'video' && Boolean(assetId),
    seconds: window ? window[0] / 1000 : undefined,
  });
  const poster = window && display.type === 'video' ? framePoster.url : display.thumbnail;
  // Open what the row names: a segment opens its asset AT the segment (seek + highlight).
  const openItem = () => {
    if (!assetId) return;
    void navigate({
      to: '/assets/$assetId',
      params: { assetId },
      search:
        ref.kind === 'asset_segment'
          ? {
              seg: serializeExtentParam(ref.extent),
              ...(item.provenance?.[0]?.namespace ? { lane: item.provenance[0].namespace } : {}),
            }
          : {},
    });
  };
  const accessibleName = itemAccessibleName(t, item);
  const overlaySummary = isSegment
    ? [
        display.name,
        extentLabel,
        durationMs !== null ? formatDuration(durationMs / 1000) : null,
        laneLabel,
      ]
        .filter(Boolean)
        .join(' · ')
    : undefined;

  return (
    <div
      role="group"
      aria-label={accessibleName}
      data-subject-kind={ref.kind}
      draggable={isDraggable}
      onDragStart={
        isDraggable
          ? (e) => {
              e.dataTransfer.effectAllowed = 'copy';
              e.dataTransfer.setData(
                TIMELINE_ASSET_DRAG_MIME,
                serializeTimelineAssetDrag({
                  items: dragItems
                    .map(timelineDragItem)
                    .filter((d): d is TimelineAssetDragItem => d !== null),
                })
              );
              // Some browsers only initiate a drag when text/plain is also set.
              e.dataTransfer.setData('text/plain', display.name);
            }
          : undefined
      }
      className={clsx(
        'group flex items-center gap-3 p-2.5 rounded-xl transition-all duration-200',
        'border bg-[var(--surface-bg)] border-border hover:bg-surface',
        isDraggable && 'cursor-grab active:cursor-grabbing'
      )}
      title={isDraggable ? t('BIN.DRAG_TO_TIMELINE_HINT') : overlaySummary}
    >
      {/* Selection: a real control so keyboard and screen-reader users can pick rows. */}
      <button
        type="button"
        role="checkbox"
        aria-checked={selected}
        aria-label={t('SELECTION.SELECT_ITEM', { name: accessibleName })}
        onClick={(e) => {
          e.stopPropagation();
          onToggleSelect();
        }}
        className={clsx(
          'w-4 h-4 shrink-0 rounded border flex items-center justify-center transition-all',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-secondary',
          selected ? 'bg-secondary border-secondary' : 'border-border'
        )}
      >
        {selected && <Check className="w-3 h-3 text-text-on-primary" aria-hidden="true" />}
      </button>

      {/* Thumbnail or Icon */}
      <div
        className={clsx(
          'relative h-10 rounded-lg shrink-0 flex items-center justify-center overflow-hidden',
          display.type === 'video' ? 'w-16' : 'w-10',
          'bg-surface'
        )}
      >
        {poster ? (
          <img src={poster} alt="" draggable={false} className="w-full h-full object-cover" />
        ) : ref.kind === 'entity' ? (
          <Tag className={clsx('w-5 h-5', 'text-text-secondary')} aria-hidden="true" />
        ) : (
          renderAssetIcon(display.type, clsx('w-5 h-5', 'text-text-secondary'))
        )}
        {isSegment && (
          <span
            className="absolute top-0 left-0 rounded-br-md bg-primary/90 p-0.5 text-text-on-primary"
            aria-hidden="true"
          >
            <Scissors className="w-3 h-3" />
          </span>
        )}
        {durationMs !== null && (
          <span
            className="absolute bottom-0 right-0 rounded-tl-md bg-black/75 px-1 text-[10px] leading-4 tabular-nums text-white"
            data-testid="bin-item-duration"
          >
            {formatDuration(durationMs / 1000)}
          </span>
        )}
      </div>

      {/* Info */}
      <div className="flex-1 min-w-0">
        {isSegment ? (
          <>
            <p
              className={clsx(
                'text-[13px] font-medium whitespace-nowrap tabular-nums',
                'text-text'
              )}
              data-testid="bin-item-extent"
            >
              {extentLabel}
            </p>
            <p className={clsx('text-xs truncate', 'text-text-secondary')}>
              {display.name}
              {laneLabel ? ` • ${laneLabel}` : ''}
            </p>
          </>
        ) : (
          <>
            <p className={clsx('text-sm font-medium truncate', 'text-text')}>{display.name}</p>
            <p className={clsx('text-xs truncate', 'text-text-secondary')}>
              {ref.kind === 'entity'
                ? t('BIN.ENTITY_ROW_TYPE', { type: display.entityType ?? '' })
                : display.size
                  ? `${display.size} • ${display.type}`
                  : display.type}
            </p>
          </>
        )}
      </div>

      {/* Open: a segment opens its asset at the segment. */}
      {assetId && (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            openItem();
          }}
          className={clsx(
            'opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 focus-visible:opacity-100',
            'p-1.5 rounded-lg transition-all duration-200 hover:bg-surface',
            'text-text-secondary hover:text-text'
          )}
          aria-label={t(isSegment ? 'BIN.PLAY_ITEM' : 'BIN.OPEN_ITEM', { name: accessibleName })}
          data-testid="bin-item-open"
        >
          {isSegment || display.type === 'video' || display.type === 'audio' ? (
            <Play className="w-4 h-4" />
          ) : (
            <ExternalLink className="w-4 h-4" />
          )}
        </button>
      )}

      {/* Remove button */}
      <button
        onClick={(e) => {
          e.stopPropagation();
          onRemove();
        }}
        className={clsx(
          'opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 focus-visible:opacity-100 p-1.5 rounded-lg',
          'transition-all duration-200',
          'hover:bg-surface',
          'text-text-secondary hover:text-status-error-text'
        )}
        aria-label={t('BIN.REMOVE_FROM_BIN', { name: accessibleName })}
      >
        <X className="w-4 h-4" />
      </button>
    </div>
  );
}

/**
 * CollectionQuickAdd — inline collection picker (the bin's quick link for
 * adding to collections; replaces the old center modal in this flow). Takes the bin's
 * items as collection items: a segment lands as a segment.
 */
function CollectionQuickAdd({ items: all, onDone }: { items: BinItem[]; onDone: () => void }) {
  const { t } = useI18n(['assets', 'common']);
  // Collections hold assets and asset segments; an entity has no place in one.
  const items = all.filter((item) => item.ref.kind !== 'entity');
  const { data: collections, isLoading } = useCollections();
  const bulkAdd = useAddItems();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const handleConfirm = async () => {
    if (!selectedId || items.length === 0) return;
    setIsSubmitting(true);
    try {
      const result = await bulkAdd.mutateAsync({
        collectionId: selectedId,
        data: { items: items.map((item) => item.ref) },
      });
      const failed = result.summary.failed;
      if (failed === 0) {
        toast.success(t('CARD_ACTIONS.ADD_TO_COLLECTION_SUCCESS'));
      } else {
        const reasons = addFailureReasonKeys(result.results).map((key) => t(key));
        const headline =
          failed < items.length
            ? t('CARD_ACTIONS.ADD_TO_COLLECTION_PARTIAL')
            : t('CARD_ACTIONS.ADD_TO_COLLECTION_FAILED');
        const message = [headline, ...reasons].join(' ');
        if (failed < items.length) toast.warning(message);
        else toast.error(message);
      }
      onDone();
    } catch {
      toast.error(t('CARD_ACTIONS.ADD_TO_COLLECTION_FAILED'));
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="space-y-3">
      <p className="text-sm font-medium text-text">{t('CARD_ACTIONS.ADD_TO_COLLECTION_TITLE')}</p>
      {items.length === 0 && (
        <p className="text-xs text-text-secondary" role="note">
          {t('BIN.NO_ASSETS_FOR_COLLECTION')}
        </p>
      )}

      {isLoading ? (
        <div className="flex justify-center py-6">
          <Spinner />
        </div>
      ) : !collections || collections.length === 0 ? (
        <p className="py-4 text-sm text-text-secondary">
          {t('CARD_ACTIONS.ADD_TO_COLLECTION_EMPTY')}
        </p>
      ) : (
        <ul className="space-y-1" role="listbox">
          {collections.map((collection) => (
            <li key={collection.id}>
              <button
                type="button"
                role="option"
                aria-selected={selectedId === collection.id}
                onClick={() => setSelectedId(collection.id)}
                className={clsx(
                  'flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm',
                  'transition-colors duration-150',
                  selectedId === collection.id
                    ? 'bg-[var(--color-primary-subtle)] text-[var(--color-primary-text)]'
                    : 'text-text hover:bg-[var(--surface-bg-hover)]'
                )}
              >
                <Folder className="h-4 w-4 shrink-0" aria-hidden="true" />
                <span className="truncate">{collection.name}</span>
                <span className="ml-auto shrink-0 text-xs text-text-secondary">
                  {collection.counts.itemCount}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}

      <Button
        variant="primary"
        className="w-full"
        onPress={() => void handleConfirm()}
        isDisabled={!selectedId || isSubmitting || items.length === 0}
      >
        <FolderPlus className="w-4 h-4" />
        {t('CARD_ACTIONS.ADD_TO_COLLECTION')}
      </Button>
    </div>
  );
}

/**
 * AssetBinPanel - Asset selection bin + pipeline launch flow
 */
export function AssetBinPanel() {
  const user = useAuthUser();
  const { setProfileId } = useAssetBinActions();
  const identityKey = JSON.stringify([user?.id ?? '', user?.tenantId ?? '']);

  // Hand off identity before paint so persisted state from a previous account
  // or tenant cannot become render-visible.
  useLayoutEffect(() => {
    setProfileId(user?.id ?? null, user?.tenantId ?? null);
  }, [user?.id, user?.tenantId, setProfileId]);

  // Remount only the panel's transient workflow state at identity boundaries.
  return <AssetBinPanelContent key={identityKey} />;
}

function AssetBinPanelContent() {
  const { t } = useI18n(['assets', 'common']);
  const isOpen = useAssetBinIsOpen();
  const items = useAssetBinItems();
  const activeRunGroup = useActiveRunGroup();
  // The user's run groups, from the server: the same list on every device.
  const runGroupList = useRunGroupList(isOpen);
  const runGroupRows = useMemo(() => runGroupListItems(runGroupList.data), [runGroupList.data]);
  const recentRunGroups = useMemo(() => runGroupRows.map(toActiveRunGroup), [runGroupRows]);
  const dismissRunGroupMutation = useDismissRunGroup();
  const {
    closeBin,
    removeItem,
    clearBin,
    setActiveRunGroup,
    clearActiveRunGroup,
    setPanelWidth,
    setView,
    showActivity,
  } = useAssetBinActions();
  const view = useAssetBinView();
  const activityFocusId = useActivityFocusId();
  const activeDownloads = useActiveDownloadCount();
  const runningRunGroups = useRunningRunGroupCount(runGroupRows);
  const dismissRunGroup = (runGroupId: string) => {
    if (activeRunGroup?.runGroupId === runGroupId) clearActiveRunGroup();
    dismissRunGroupMutation.mutate(runGroupId, {
      onError: (error) => {
        logger.error('[AssetBinPanel] Failed to dismiss run group', { error, runGroupId });
        toast.error(t('ACTIVITY.DISMISS_RUN_GROUP_FAILED'));
      },
    });
  };
  // The Activity tab counts everything still working on the user's behalf: pipeline
  // runs launched from the bin and downloads being prepared.
  const activeJobs = activeDownloads + runningRunGroups;
  const onActivity = view === 'activity';

  // Selection is by canonical ref key: a whole asset and a segment of it are two items.
  const [selectedKeys, setSelectedKeys] = useState<Set<string>>(new Set());
  const [step, setStep] = useState<BinStep>('bin');
  const [environmentId, setEnvironmentId] = useState(DEFAULT_ENVIRONMENT);
  const [selectedPipeline, setSelectedPipeline] = useState<RunnablePipeline | null>(null);

  // Items targeted for a launch: the selection, or the whole bin.
  const targetItems =
    selectedKeys.size > 0 ? items.filter((item) => selectedKeys.has(item.refKey)) : items;
  // Eligibility is only resolved while the picker/form steps are visible.
  const runnableQuery = useRunnablePipelines(
    step === 'pick' || step === 'form' ? targetItems : [],
    environmentId
  );

  const createRunGroup = useCreateRunGroup();

  // Effective environment: the user's explicit choice, else the first
  // environment the eligible pipelines are deployed under (derived from the
  // query result — no set-state-in-effect). Empty until results arrive.
  const effectiveEnvironmentId = environmentId || runnableQuery.data?.environments?.[0] || '';

  const toggleSelected = (refKey: string) =>
    setSelectedKeys((prev) => {
      const next = new Set(prev);
      if (next.has(refKey)) next.delete(refKey);
      else next.add(refKey);
      return next;
    });

  const handleSelectAll = () => {
    if (selectedKeys.size === items.length) {
      setSelectedKeys(new Set());
    } else {
      setSelectedKeys(new Set(items.map((item) => item.refKey)));
    }
  };

  const handleEnvironmentChange = (nextEnvironmentId: string) => {
    setEnvironmentId(nextEnvironmentId);
    // Eligibility (and frozen versions) are per-environment — reselect.
    setSelectedPipeline(null);
  };

  const handleSelectPipeline = (pipeline: RunnablePipeline) => {
    setSelectedPipeline(pipeline);
    setStep('form');
  };

  // Subset runs on mixed bins: launch only the intersection of the chosen items with
  // the pipeline's compatible set, as SUBJECTS (ref + provenance + type).
  const compatibleKeys = new Set(selectedPipeline?.compatibleSubjectKeys ?? []);
  const launchItems = selectedPipeline
    ? targetItems.filter((item) => compatibleKeys.has(item.refKey))
    : [];
  const excludedCount = selectedPipeline ? targetItems.length - launchItems.length : 0;
  // Collections take assets and segments, never entities.
  const collectableCount = targetItems.filter((item) => item.ref.kind !== 'entity').length;
  // Download the selection (or the whole bin): whole assets as they are, time-range
  // segments of video and audio as rendered clips, one zip for several files. Items that
  // cannot be downloaded yet (entities, points, regions, pages) are named, not dropped.
  const { download, canDownload, isStarting: isStartingDownload } = useDownloads();
  const [includeMetadata, setIncludeMetadata] = useState(false);
  const [quality, setQuality] = useState<DownloadQuality>('viewing');
  const downloadPlan = binDownloadPlan(targetItems);
  const handleDownload = () =>
    void download(downloadPlan.items, {
      includeMetadata,
      ...(downloadPlan.segmentCount > 0 ? { quality } : {}),
    });

  // Move the selection's (or the whole bin's) assets to a storage tier. Only whole
  // assets have files to move; segments and entities are named, not dropped. Hidden
  // without assets:tier, as on the Files rail.
  const { canTier } = useStorageTieringPermissions();
  const tierPlan = binTierPlan(targetItems);
  const [isTierDialogOpen, setTierDialogOpen] = useState(false);

  const handleLaunch = (triggerFormValues: Record<string, unknown>) => {
    if (!selectedPipeline) return;
    const subjects = launchItems.map(toLaunchSubject);
    if (subjects.length === 0) return;

    createRunGroup.mutate(
      {
        pipelineId: selectedPipeline.pipelineId,
        environmentId: effectiveEnvironmentId,
        subjects,
        triggerFormValues,
      },
      {
        onSuccess: (data) => {
          logger.info('[AssetBinPanel] Run group created', {
            runGroupId: data.runGroupId,
            pipelineId: data.pipelineId,
            totalSubjects: data.totalSubjects,
          });
          setActiveRunGroup({
            runGroupId: data.runGroupId,
            pipelineId: data.pipelineId,
            pipelineName: data.pipelineName,
            totalSubjects: data.totalSubjects,
          });
          toast.success(
            t('BIN.WORKFLOW_STARTED', { count: data.totalSubjects, name: data.pipelineName })
          );
          // Tracking lives on the Activity side, beside the downloads the batch will
          // produce: open it on the run just launched and return the bin to its list.
          setStep('bin');
          showActivity(data.runGroupId);
        },
        onError: (error) => {
          logger.error('[AssetBinPanel] Failed to create run group', { error });
          // A 403 here is a decision written for the user (e.g. "starting this pipeline
          // would run 'Batch-Download' on your behalf, and you lack assets:download"):
          // a generic "try again" would hide the one thing they can act on.
          if (ApiError.isApiError(error) && error.status === 403 && error.message) {
            toast.error(error.message);
          } else {
            toast.error(t('BIN.LAUNCH_FAILED'));
          }
        },
      }
    );
  };

  // Compact single-line header mirroring the notifications center: title on the
  // left with an item-count badge. A second line only appears when there is an
  // active selection (single row by default, two rows when assets
  // are selected).
  // The panel's two sides: the bin's items, and Activity (the jobs the user started).
  const viewSwitch = (
    <div
      role="group"
      aria-label={t('ACTIVITY.SWITCH_LABEL')}
      className="flex items-center gap-1"
      data-testid="bin-view-switch"
    >
      <ToggleButton
        size="sm"
        isSelected={!onActivity}
        onChange={() => setView('bin')}
        data-testid="bin-view-bin"
      >
        {t('BIN.TITLE')}
        {items.length > 0 && (
          <span
            className="ml-1.5 min-w-[18px] h-[18px] px-1 inline-flex items-center justify-center rounded-full text-[10px] font-semibold bg-primary/15 text-primary"
            aria-hidden="true"
          >
            {items.length}
          </span>
        )}
      </ToggleButton>
      <ToggleButton
        size="sm"
        isSelected={onActivity}
        onChange={() => setView('activity')}
        data-testid="bin-view-activity"
        aria-label={
          activeJobs > 0
            ? t('ACTIVITY.TITLE_WITH_ACTIVE', { count: activeJobs })
            : t('ACTIVITY.TITLE')
        }
      >
        {t('ACTIVITY.TITLE')}
        {activeJobs > 0 && (
          <span
            className={clsx(
              'ml-1.5 min-w-[18px] h-[18px] px-1 inline-flex items-center justify-center rounded-full text-[10px] font-semibold',
              // Readable on the selected (primary-filled) tab as well as the plain one.
              onActivity ? 'bg-background/90 text-primary' : 'bg-secondary/20 text-secondary'
            )}
            aria-hidden="true"
            data-testid="bin-view-activity-count"
          >
            {activeJobs}
          </span>
        )}
      </ToggleButton>
    </div>
  );

  const headerContent = (
    <div className="flex flex-col gap-0.5">
      {viewSwitch}
      {!onActivity && selectedKeys.size > 0 && (
        <p className="text-xs text-text-secondary truncate">
          {t('BIN.SELECTED_COUNT', { count: selectedKeys.size })}
        </p>
      )}
    </div>
  );

  const headerActions = (
    <div className="flex items-center gap-1">
      {!onActivity && step !== 'bin' && (
        <Tooltip>
          <Tooltip.Trigger>
            <Button
              isIconOnly
              size="sm"
              onPress={() => setStep(step === 'form' ? 'pick' : 'bin')}
              aria-label={t('common:ACTIONS.BACK')}
            >
              <ArrowLeft className="w-4 h-4" />
            </Button>
          </Tooltip.Trigger>
          <Tooltip.Content>{t('common:ACTIONS.BACK')}</Tooltip.Content>
        </Tooltip>
      )}
      {/* Clear All: a bare text button (like the notifications center), shown
          only while there are items in the bin. */}
      {!onActivity && step === 'bin' && items.length > 0 && (
        <button
          type="button"
          onClick={() => {
            clearBin();
            setSelectedKeys(new Set());
          }}
          className={clsx(
            'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-medium',
            'text-text-secondary hover:text-text transition-colors',
            'hover:bg-[var(--surface-bg-hover)]',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
          )}
          aria-label={t('BIN.CLEAR_ALL')}
        >
          <Trash2 className="w-3.5 h-3.5" />
          {t('BIN.CLEAR_ALL')}
        </button>
      )}
    </div>
  );

  const footer =
    !onActivity && step === 'bin' && items.length > 0 ? (
      <div className="space-y-3">
        {/* Runs are tracked on the Activity side; say so, and take the user there. */}
        {recentRunGroups.length > 0 && (
          <button
            type="button"
            className="w-full text-center text-xs text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded"
            onClick={() =>
              showActivity(activeRunGroup?.runGroupId ?? recentRunGroups[0]?.runGroupId)
            }
            data-testid="bin-see-runs-in-activity"
          >
            {t('ACTIVITY.SEE_RUNS_IN_ACTIVITY', { count: recentRunGroups.length })}
          </button>
        )}
        {/* Quick link: add the selection (or the whole bin) to a collection. Disabled when
            the target holds only entities, which collections do not take. */}
        <Button
          variant="outline"
          className="w-full"
          onPress={() => setStep('collect')}
          isDisabled={collectableCount === 0}
        >
          <FolderPlus className="w-4 h-4" />
          {t('CARD_ACTIONS.ADD_TO_COLLECTION')}
        </Button>
        {/* Download the selection (or the whole bin): one file is presigned straight
            away, several are zipped. Greyed out without assets:download. */}
        <div className="flex items-center gap-2">
          <Button
            variant="outline"
            className="flex-1"
            onPress={handleDownload}
            isDisabled={!canDownload || downloadPlan.items.length === 0 || isStartingDownload}
            aria-describedby={!canDownload ? 'bin-download-forbidden' : undefined}
            data-testid="bin-download"
          >
            <Download className="w-4 h-4" />
            {t('DOWNLOADS.DOWNLOAD_COUNT', { count: downloadPlan.items.length })}
          </Button>
          <Checkbox
            isSelected={includeMetadata}
            onChange={setIncludeMetadata}
            isDisabled={!canDownload}
            data-testid="bin-download-metadata"
          >
            <span className="text-xs">{t('DOWNLOADS.INCLUDE_METADATA')}</span>
          </Checkbox>
        </div>
        {downloadPlan.segmentCount > 0 && (
          <Select
            label={t('DOWNLOADS.CLIP_QUALITY')}
            items={[
              { id: 'viewing', label: t('DOWNLOADS.CLIP_QUALITY_VIEWING') },
              { id: 'original', label: t('DOWNLOADS.CLIP_QUALITY_ORIGINAL') },
            ]}
            selectedKey={quality}
            onSelectionChange={(key) => setQuality(key === 'original' ? 'original' : 'viewing')}
            isDisabled={!canDownload}
            data-testid="bin-download-quality"
          >
            {(option) => (
              <SelectItem key={option.id} id={option.id} textValue={option.label}>
                {option.label}
              </SelectItem>
            )}
          </Select>
        )}
        {downloadPlan.skippedCount > 0 && (
          <p className="text-xs text-text-tertiary" data-testid="bin-download-skipped">
            {t('DOWNLOADS.BIN_NOT_DOWNLOADABLE', { count: downloadPlan.skippedCount })}
          </p>
        )}
        {!canDownload && (
          <p id="bin-download-forbidden" className="text-xs text-text-tertiary">
            {t('DOWNLOADS.NO_PERMISSION')}
          </p>
        )}
        {canTier && (
          <>
            <Button
              variant="outline"
              className="w-full"
              onPress={() => setTierDialogOpen(true)}
              isDisabled={tierPlan.assetIds.length === 0}
              data-testid="bin-move-to-tier"
            >
              <Database className="w-4 h-4" />
              {t('BIN.MOVE_TO_TIER', { count: tierPlan.assetIds.length })}
            </Button>
            {tierPlan.skippedCount > 0 && (
              <p className="text-xs text-text-tertiary" data-testid="bin-tier-skipped">
                {t('BIN.TIER_SKIPPED', { count: tierPlan.skippedCount })}
              </p>
            )}
          </>
        )}
        {/* Enter the pipeline launch flow */}
        <Button variant="primary" className="w-full" onPress={() => setStep('pick')}>
          <Play className="w-4 h-4" />
          {t('BIN.RUN_PIPELINE_COUNT', { count: targetItems.length })}
        </Button>
      </div>
    ) : null;

  return (
    <>
      {isTierDialogOpen && (
        <BulkStorageTierDialog
          isOpen
          onClose={() => setTierDialogOpen(false)}
          assetIds={tierPlan.assetIds}
          names={tierPlan.names}
        />
      )}
      <SlidePanel
        isOpen={isOpen}
        onClose={closeBin}
        title={t('BIN.TITLE')}
        headerContent={headerContent}
        headerActions={headerActions}
        headerClassName="py-2.5"
        closeButtonClassName={clsx(
          // Bare icon (no box) that turns primary + glows on hover, matching the
          // notifications center and the top-bar icons' hover language.
          'w-7 h-7 flex items-center justify-center rounded-lg cursor-pointer transition-all duration-300',
          'text-text-secondary hover:text-primary hover:[filter:drop-shadow(0_0_6px_var(--color-primary))]',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
        )}
        footer={footer}
        initialWidth={380}
        minWidth={320}
        maxWidth={500}
        zIndex={45}
        onWidthChange={setPanelWidth}
        ariaLabel={t('BIN.ARIA_LABEL')}
      >
        <div className="p-4">
          {onActivity && (
            <div className="space-y-5">
              <RunGroupsActivity
                runGroups={recentRunGroups}
                hasMore={Boolean(runGroupList.hasNextPage)}
                isLoadingMore={runGroupList.isFetchingNextPage}
                onLoadMore={() => void runGroupList.fetchNextPage()}
                focusRunGroupId={
                  recentRunGroups.some((g) => g.runGroupId === activityFocusId)
                    ? activityFocusId
                    : null
                }
                onDismiss={dismissRunGroup}
              />
              <DownloadsActivity
                focusJobId={
                  recentRunGroups.some((g) => g.runGroupId === activityFocusId)
                    ? null
                    : activityFocusId
                }
                onNavigateAway={closeBin}
              />
            </div>
          )}

          {/* Step: collection quick-add */}
          {!onActivity && step === 'collect' && (
            <CollectionQuickAdd items={targetItems} onDone={() => setStep('bin')} />
          )}

          {/* Step: pipeline picker */}
          {!onActivity && step === 'pick' && (
            <PipelinePicker
              data={runnableQuery.data}
              isLoading={runnableQuery.isLoading}
              isError={runnableQuery.isError}
              environmentId={effectiveEnvironmentId}
              onEnvironmentChange={handleEnvironmentChange}
              onSelectPipeline={handleSelectPipeline}
            />
          )}

          {/* Step: trigger form */}
          {!onActivity && step === 'form' && selectedPipeline && (
            <div className="space-y-3">
              <div>
                <p className="text-sm font-medium text-text">{selectedPipeline.name}</p>
                <p className="text-xs text-text-secondary">
                  {t('BIN.RUNS_ON', {
                    compatible: selectedPipeline.compatibleSubjectKeys.length,
                    total: selectedPipeline.totalSubjects,
                  })}
                </p>
              </div>
              {/* Exclusions are stated explicitly BEFORE the launch button. */}
              {excludedCount > 0 && (
                <p
                  className="rounded-lg border border-border bg-status-warning-bg px-3 py-2 text-xs text-status-warning-text"
                  role="note"
                >
                  {t('BIN.EXCLUDED_NOTE', { count: excludedCount })}
                </p>
              )}
              {/* Said BEFORE the launch button: this run acts as the person starting it. */}
              {selectedPipeline.changesCollections && (
                <p
                  className="rounded-lg border border-border bg-status-warning-bg px-3 py-2 text-xs text-status-warning-text"
                  role="note"
                >
                  {t('BIN.ACTS_AS_YOU_NOTE')}
                </p>
              )}
              <TriggerForm
                fields={selectedPipeline.triggerForm}
                isSubmitting={createRunGroup.isPending}
                onSubmit={handleLaunch}
                onBack={() => setStep('pick')}
              />
            </div>
          )}

          {/* Step: bin list */}
          {!onActivity &&
            step === 'bin' &&
            (items.length === 0 ? (
              <div className="text-center py-12 text-text-secondary">
                <ArchiveX className="w-12 h-12 mx-auto mb-3 opacity-50" />
                <h4 className="text-lg font-medium mb-1">{t('BIN.EMPTY_STATE.TITLE')}</h4>
                <p className="text-sm opacity-70 max-w-[240px] mx-auto">
                  {t('BIN.EMPTY_STATE.DESCRIPTION')}
                </p>
                {recentRunGroups.length > 0 && (
                  <div className="mt-6">
                    <Button
                      variant="outline"
                      onPress={() =>
                        showActivity(activeRunGroup?.runGroupId ?? recentRunGroups[0]?.runGroupId)
                      }
                    >
                      {t('ACTIVITY.SEE_RUNS_IN_ACTIVITY', { count: recentRunGroups.length })}
                    </Button>
                  </div>
                )}
              </div>
            ) : (
              <div className="space-y-2">
                {/* Select all toggle */}
                <div className="flex items-center justify-between mb-3">
                  <button
                    onClick={handleSelectAll}
                    className="flex items-center gap-2 text-sm text-text-secondary hover:text-text transition-colors"
                  >
                    <div
                      className={clsx(
                        'w-4 h-4 rounded border flex items-center justify-center transition-all',
                        selectedKeys.size === items.length
                          ? 'bg-secondary border-secondary'
                          : 'border-border'
                      )}
                    >
                      {selectedKeys.size === items.length && (
                        <Check className="w-3 h-3 text-text-on-primary" />
                      )}
                    </div>
                    <span>{t('ACTIONS.SELECT_ALL')}</span>
                  </button>
                  <span className="text-xs text-text-secondary">
                    {selectedKeys.size > 0
                      ? t('LABELS.SELECTED_COUNT', { count: selectedKeys.size })
                      : t('LABELS.NONE_SELECTED')}
                  </span>
                </div>

                {/* Item list */}
                {items.map((item) => (
                  <div
                    key={item.refKey}
                    // Pointer convenience: clicking anywhere on the row toggles it. The
                    // row's checkbox carries the same action for keyboard users.
                    onClick={() => toggleSelected(item.refKey)}
                    className={clsx(
                      'cursor-pointer transition-all duration-200',
                      selectedKeys.has(item.refKey) && 'ring-2 ring-secondary/50 rounded-xl'
                    )}
                  >
                    <BinItemRow
                      item={item}
                      dragItems={
                        selectedKeys.has(item.refKey) && selectedKeys.size > 1
                          ? items.filter((i) => selectedKeys.has(i.refKey))
                          : [item]
                      }
                      selected={selectedKeys.has(item.refKey)}
                      onToggleSelect={() => toggleSelected(item.refKey)}
                      onRemove={() => {
                        removeItem(item.refKey);
                        const newSelected = new Set(selectedKeys);
                        newSelected.delete(item.refKey);
                        setSelectedKeys(newSelected);
                      }}
                    />
                  </div>
                ))}
              </div>
            ))}
        </div>
      </SlidePanel>
    </>
  );
}
