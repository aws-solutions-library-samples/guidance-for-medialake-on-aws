/**
 * FilesTab — one VersionDeck per representation.
 *
 * Shared {@link PanelSectionToolbar} (filter + collapse/expand + one chip per
 * purpose) over decks that derive entirely from the tree read; the History fan
 * lazily hits the versions API. Running pipeline activity is summarised once at
 * tab level and links to the Pipelines lens for the full run detail.
 */

import { memo, useMemo, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { ExternalLink, Loader2, Workflow } from 'lucide-react';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import { useI18n } from '@/i18n';
import {
  ALL_CHIP_ID,
  PanelSectionToolbar,
  useDisclosureCommander,
} from '@/shared/components/panel';
import { Button } from '@/shared/components/ui/primitives';
import { VersionDeck } from './VersionDeck';
import {
  deckName,
  displayPurpose,
  humanizePurpose,
  isRendition,
  orderRenditions,
  renditionName,
} from './deck-utils';
import type { Asset, OriginSourceRendition } from '../../../types';
import type { AssetFocus } from '../../../store/assetDetailStore';
import type { Execution } from '@/features/pipelines';

const EMPTY_REPRESENTATIONS: NonNullable<Asset['representations']> = [];
const EMPTY_ORIGIN: OriginSourceRendition[] = [];

/** The group chip that narrows the tab to the source renditions. */
export const RENDITIONS_CHIP_ID = '__renditions__';

/** Opens the origin asset. Its own component, so only a derived asset's tab needs a router. */
function OpenOriginButton({ originAssetId }: { originAssetId: string }) {
  const { t } = useI18n(['assets']);
  const navigate = useNavigate();
  return (
    <Button
      variant="ghost"
      size="sm"
      onPress={() => navigate({ to: '/assets/$assetId', params: { assetId: originAssetId } })}
      className="ml-auto h-6 min-w-0 gap-1 px-2 text-[10px]"
      data-testid="files-open-origin"
    >
      <ExternalLink size={10} aria-hidden="true" />
      {t('DETAIL.SHELL.FILES.RENDITIONS.OPEN_ORIGIN')}
    </Button>
  );
}

function GroupTitle({ children }: { children: ReactNode }) {
  return (
    <h4 className="text-[10px] font-extrabold uppercase tracking-widest text-text-tertiary">
      {children}
    </h4>
  );
}

export interface FilesTabProps {
  asset: Asset;
  /** The representation the player resolved (▶ In player pill). */
  inPlayerRepId?: string | null;
  /**
   * Deep-link target from `?rep=&comp=&v=`. Forwarded only to the deck it names,
   * so exactly one deck can be the highlighted one.
   */
  focus?: AssetFocus | null;
  /** Asset-lens executions used for the tab-level activity summary. */
  executions?: Execution[];
  /** Switch the left rail to the Pipelines tab. */
  onOpenPipelines?: () => void;
}

export const FilesTab = memo(function FilesTab({
  asset,
  inPlayerRepId,
  focus,
  executions = [],
  onOpenPipelines,
}: FilesTabProps) {
  const { t } = useI18n(['assets']);
  const [query, setQuery] = useState('');
  const [purpose, setPurpose] = useState<string>(ALL_CHIP_ID);
  const { command: disclosure, collapseAll, expandAll } = useDisclosureCommander();

  const reps = asset.representations ?? EMPTY_REPRESENTATIONS;
  const runningExecutions = executions
    .filter((execution) => String(execution.status).toLowerCase() === 'running')
    .sort(
      (left, right) =>
        Number(right.startTime ?? 0) - Number(left.startTime ?? 0) ||
        right.executionId.localeCompare(left.executionId)
    );
  const running = runningExecutions[0] ?? null;

  // One chip per purpose actually present, de-duplicated and in first-seen order
  // so the row is stable rather than reordering as data arrives.
  const hasRenditions = reps.some(isRendition);
  const origin = asset.originSourceRenditions ?? null;
  const originReps = origin?.representations ?? EMPTY_ORIGIN;
  const purposeChips = useMemo(() => {
    const seen = new Map<string, string>();
    for (const rep of reps) {
      const key = displayPurpose(rep.purposes);
      if (key && !seen.has(key)) seen.set(key, humanizePurpose(key));
    }
    const chips = Array.from(seen, ([id, label]) => ({ id, label }));
    // The renditions group gets a chip of its own: the purpose chips stay the
    // functional ones, and every rendition shares `source/original`.
    return hasRenditions || originReps.length > 0
      ? [
          { id: RENDITIONS_CHIP_ID, label: t('DETAIL.SHELL.FILES.RENDITIONS.GROUP_TITLE') },
          ...chips,
        ]
      : chips;
  }, [reps, hasRenditions, originReps.length, t]);

  const matches = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return (rep: (typeof reps)[number]) => {
      const repPurpose = displayPurpose(rep.purposes);
      if (purpose === RENDITIONS_CHIP_ID && !isRendition(rep)) return false;
      if (purpose !== ALL_CHIP_ID && purpose !== RENDITIONS_CHIP_ID && repPurpose !== purpose) {
        return false;
      }
      if (!needle) return true;
      const name = isRendition(rep) ? renditionName(rep) : deckName(rep.purposes, rep.technical);
      return (
        name.toLowerCase().includes(needle) ||
        repPurpose.toLowerCase().includes(needle) ||
        rep.representationId.toLowerCase().includes(needle) ||
        (rep.sourceRendition?.externalId ?? '').toLowerCase().includes(needle)
      );
    };
  }, [query, purpose]);

  const playingExternalId = asset.sourceRenditions?.playingExternalId ?? null;
  const visibleRenditions = useMemo(
    () => orderRenditions(reps.filter(isRendition).filter(matches), playingExternalId),
    [reps, matches, playingExternalId]
  );
  const visibleFiles = useMemo(
    () => reps.filter((rep) => !isRendition(rep)).filter(matches),
    [reps, matches]
  );
  const visibleOrigin = useMemo(
    () => orderRenditions(originReps.filter(matches), origin?.playingExternalId ?? null),
    [originReps, matches, origin?.playingExternalId]
  );
  const nothingVisible =
    visibleRenditions.length === 0 && visibleFiles.length === 0 && visibleOrigin.length === 0;

  if (reps.length === 0 && originReps.length === 0) {
    return <p className="p-2 text-sm text-text-tertiary">{t('DETAIL.SHELL.FILES.EMPTY')}</p>;
  }

  return (
    <div className="flex flex-col gap-4 pb-2">
      <PanelSectionToolbar
        query={query}
        onQueryChange={setQuery}
        filterPlaceholder={t('DETAIL.SHELL.FILES.FILTER_PLACEHOLDER')}
        onCollapseAll={collapseAll}
        onExpandAll={expandAll}
        chips={purposeChips}
        activeChip={purpose}
        onChipChange={setPurpose}
        chipGroupLabel={t('DETAIL.SHELL.FILES.CHIP_GROUP_LABEL')}
      />

      {running && (
        <Button
          variant="unstyled"
          onPress={onOpenPipelines}
          isDisabled={!onOpenPipelines}
          className={clsx(
            'flex w-full items-center gap-2 rounded-lg border border-warning/40 bg-warning/10',
            'px-2.5 py-2 text-left text-[11px] font-semibold text-warning',
            'transition-colors duration-150 hover:bg-warning/20',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
          )}
          data-testid="files-running-activity"
        >
          <Loader2 size={12} className="shrink-0 animate-spin" aria-hidden="true" />
          <span className="min-w-0 flex-1">
            {t(
              runningExecutions.length > 1
                ? 'DETAIL.SHELL.FILES.ENCODING_BANNER_MORE'
                : 'DETAIL.SHELL.FILES.ENCODING_BANNER',
              {
                pipeline: running.pipelineName ?? running.pipelineId,
                run: running.executionId.slice(-8),
                count: runningExecutions.length - 1,
              }
            )}
          </span>
          <Workflow size={12} className="shrink-0" aria-hidden="true" />
        </Button>
      )}

      {nothingVisible ? (
        <div className="flex flex-col items-start gap-1 p-2" data-testid="files-no-matches">
          <p className="text-sm text-text-tertiary">{t('DETAIL.SHELL.FILES.NO_MATCHES')}</p>
        </div>
      ) : (
        <>
          {visibleRenditions.length > 0 && (
            <section className="flex flex-col gap-2" data-testid="files-renditions-group">
              <GroupTitle>{t('DETAIL.SHELL.FILES.RENDITIONS.GROUP_TITLE')}</GroupTitle>
              {visibleRenditions.map((rep) => (
                <VersionDeck
                  key={rep.representationId}
                  assetId={asset.assetId}
                  rep={rep}
                  inPlayer={rep.representationId === inPlayerRepId}
                  focus={focus?.representationId === rep.representationId ? focus : null}
                  disclosure={disclosure}
                  renditionMarks={{
                    playing:
                      playingExternalId !== null &&
                      rep.sourceRendition?.externalId === playingExternalId,
                  }}
                />
              ))}
            </section>
          )}
          {visibleFiles.length > 0 && (
            <div className="flex flex-col gap-2">
              {visibleFiles.map((rep) => (
                <VersionDeck
                  key={rep.representationId}
                  assetId={asset.assetId}
                  rep={rep}
                  inPlayer={rep.representationId === inPlayerRepId}
                  focus={focus?.representationId === rep.representationId ? focus : null}
                  disclosure={disclosure}
                />
              ))}
            </div>
          )}
          {origin && visibleOrigin.length > 0 && (
            <section className="flex flex-col gap-2" data-testid="files-origin-renditions-group">
              <div className="flex items-center gap-2">
                <GroupTitle>{t('DETAIL.SHELL.FILES.RENDITIONS.ORIGIN_GROUP_TITLE')}</GroupTitle>
                <OpenOriginButton originAssetId={origin.originAssetId} />
              </div>
              {visibleOrigin.map((rep) => (
                <VersionDeck
                  key={rep.representationId}
                  assetId={origin.originAssetId}
                  rep={rep}
                  inPlayer={false}
                  disclosure={disclosure}
                  readOnly
                  renditionMarks={{
                    playing:
                      origin.playingExternalId != null &&
                      rep.sourceRendition?.externalId === origin.playingExternalId,
                    covers: rep.coversRange ?? false,
                    madeFrom: rep.madeFrom ?? false,
                  }}
                />
              ))}
            </section>
          )}
        </>
      )}
    </div>
  );
});
