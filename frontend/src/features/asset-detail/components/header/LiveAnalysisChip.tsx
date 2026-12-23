/**
 * LiveAnalysisChip — "Live analysis" on an asset while one of its interviews is still being
 * analysed.
 *
 * The live-hour pipeline writes an interview's lane row with its `progress` field `live`
 * while the interview runs and turns it `final` when it settles, so the chip shows exactly while any
 * row of the asset's interview lane is in progress. It is the hour-level half of the row's
 * "In progress" chip and sits beside the asset's status in the header.
 *
 * Reads through the SAME shared lane query the Segment Metadata tab and the player use
 * (`useNamespaceSegments`, production alias), so it adds no request when the tab is open and
 * cannot disagree with the rows it summarises. Only a live-source asset (one with a media
 * timeline) can hold a live row, so nothing is read for any other asset.
 */

import { useI18n } from '@/i18n';
import { useNamespaceFieldDisplay } from '../../api/namespace-catalog';
import { useMarkerBars, useNamespaceSegments, segmentsFromPages } from '../../api/segments';
import { rowInProgress } from '../panels/segment-metadata/segment-model';
import { isLiveSourceAsset } from '../../utils/liveSource';
import type { Asset } from '../../types';

/**
 * The interview lane. `editorial.interviews` is the default of the pipelines' configurable
 * lane variable; a dotted child (`editorial.interviews.lowerthirds`) is the same shape.
 */
const INTERVIEW_LANE = 'editorial.interviews';

function isInterviewLane(namespace: string): boolean {
  return namespace === INTERVIEW_LANE || namespace.startsWith(`${INTERVIEW_LANE}.`);
}

export function LiveAnalysisChip({ asset }: { asset: Asset }) {
  const { t } = useI18n(['assets']);
  const live = isLiveSourceAsset(asset);
  const { data: bars } = useMarkerBars(live ? asset.assetId : undefined);
  const lanes = (bars ?? []).filter(
    (bar) => bar.alias === 'production' && isInterviewLane(bar.namespace)
  );
  // The shared default first, so a tenant writing both reads the lane most pipelines write.
  const namespace =
    lanes.find((bar) => bar.namespace === INTERVIEW_LANE)?.namespace ?? lanes[0]?.namespace ?? '';
  const { data } = useNamespaceSegments(asset.assetId, namespace, namespace ? 'production' : null, {
    enabled: live && namespace !== '',
  });
  // The lane's `progress` job names the field that reads `live`; a lane that holds none never
  // shows the chip, whatever it calls its fields.
  const display = useNamespaceFieldDisplay(namespace);
  if (!segmentsFromPages(data).some((item) => rowInProgress(item, display))) return null;

  return (
    <span
      // Fixed width, and only the dot below a 16rem header section (the label shows once
      // the section is wider; the title carries it always): a full-width chip squeezed
      // the asset name below its floor and the name painted across it (found on a dev deployment
      // at 1600 px in the balanced layout, worst in French).
      className="inline-flex flex-shrink-0 items-center gap-1 rounded-full bg-primary/10 px-2 py-0.5 text-xs font-medium text-primary"
      title={`${t('DETAIL.LIVE_ANALYSIS')}. ${t('DETAIL.LIVE_ANALYSIS_HINT')}`}
      data-testid="asset-live-analysis-chip"
    >
      <span
        aria-hidden="true"
        className="h-1.5 w-1.5 flex-shrink-0 animate-pulse rounded-full bg-current"
      />
      {/* Read once, whether or not the label is shown. */}
      <span aria-hidden="true" className="hidden @[16rem]:inline">
        {t('DETAIL.LIVE_ANALYSIS')}
      </span>
      <span className="sr-only">
        {t('DETAIL.LIVE_ANALYSIS')}. {t('DETAIL.LIVE_ANALYSIS_HINT')}
      </span>
    </span>
  );
}
