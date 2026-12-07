/**
 * The COMPARISON layout: two evidence contexts side by side.
 *
 * `ReviewMode.comparison` has existed as a reserved enum value from the start and has never
 * rendered anything. `identity.merge` is its first real consumer — "are these two the same
 * person" is a question you cannot ask one pane at a time — so this is the reservation being
 * spent.
 *
 * Built as a **layout mode**, not a fork of the shell. The shell keeps its single shape and
 * swaps what fills its centre; everything else — the tabs, the decision panel, the header —
 * is untouched. A forked shell would double every future change to the workspace.
 *
 * **Why each pane is its own component.** `useAssetPlayback` is a hook, so resolving a URL
 * per asset cannot happen in a loop inside one component. Each pane also owns its own
 * `AssetViewerHandle`, which is what lets one side seek without moving the other.
 *
 * **Synchronised seeking is deliberately not offered.** Two identities' evidence comes from
 * different assets at unrelated timecodes; locking their playheads together would move one
 * pane to a moment that means nothing in it. The panes are independent, which is what a
 * reviewer comparing two faces actually wants.
 */

import { Suspense, useCallback, useState } from 'react';
import { useAssetPlayback } from '@/features/asset-detail/api/playback';
import { useI18n } from '@/i18n';
import { Spinner } from '@/shared/components/ui/primitives';
import type { ReviewAsset } from '../../types/review';
import { resolveViewer } from '../viewers/registry';
import type { AssetViewerHandle } from '../viewers/types';

export interface ComparisonViewersProps {
  /** Exactly the two evidence contexts. More than two is not a comparison. */
  assets: ReviewAsset[];
  /** Labels for the panes, in the same order — e.g. the two identities' names. */
  labels?: [string, string];
  /** Called with each pane's handle so the shell can seek the one a reviewer selected in. */
  onHandle?: (assetId: string, handle: AssetViewerHandle | null) => void;
}

function ViewerPane({
  asset,
  label,
  onHandle,
}: {
  asset: ReviewAsset;
  label: string;
  onHandle?: (assetId: string, handle: AssetViewerHandle | null) => void;
}) {
  const { t } = useI18n(['review', 'common']);
  const { data: playback } = useAssetPlayback(asset.assetId);
  const mediaUrl = playback?.url;
  const Viewer = resolveViewer(asset.type, playback?.format);
  // Held so the pane re-renders when the handle arrives; the shell is told through the
  // callback rather than reading a ref it cannot observe.
  const [, setHandle] = useState<AssetViewerHandle | null>(null);

  const handleRef = useCallback(
    (handle: AssetViewerHandle | null) => {
      setHandle(handle);
      onHandle?.(asset.assetId, handle);
    },
    [asset.assetId, onHandle]
  );

  return (
    <section
      className="relative flex min-w-0 flex-1 flex-col"
      aria-label={label}
      data-testid={`comparison-pane-${asset.assetId}`}
    >
      <h3 className="truncate border-b border-border bg-surface/60 px-3 py-1.5 text-xs font-semibold text-text">
        {label}
      </h3>
      <div className="relative min-h-0 flex-1 bg-black/40">
        {mediaUrl ? (
          <Suspense
            fallback={
              <div className="flex h-full items-center justify-center" role="status">
                <Spinner size="lg" />
                <span className="sr-only">{t('WORKSPACE.VIEWER.LOADING')}</span>
              </div>
            }
          >
            {/* eslint-disable-next-line react-hooks/static-components -- resolved from the registry by asset type */}
            <Viewer
              asset={{
                assetId: asset.assetId,
                url: mediaUrl,
                format: playback?.format,
                type: asset.type,
              }}
              handleRef={handleRef}
            />
          </Suspense>
        ) : (
          <div className="flex h-full items-center justify-center text-sm text-text-secondary">
            {t('WORKSPACE.VIEWER.NO_ASSET')}
          </div>
        )}
      </div>
    </section>
  );
}

export function ComparisonViewers({ assets, labels, onHandle }: ComparisonViewersProps) {
  const { t } = useI18n(['review', 'common']);

  // A comparison of one is not a comparison. Rather than render half a layout — which would
  // silently answer "are these the same person" with one face — say what is wrong: the
  // review was created with the wrong number of evidence contexts, which the API is supposed
  // to refuse.
  if (assets.length < 2) {
    return (
      <div
        className="flex h-full items-center justify-center p-6 text-center text-sm text-text-secondary"
        data-testid="comparison-incomplete"
      >
        {t('IDENTITY.MERGE.INCOMPLETE')}
      </div>
    );
  }

  const [left, right] = assets;

  return (
    <div className="flex min-h-0 flex-1 divide-x divide-border" data-testid="comparison-viewers">
      <ViewerPane asset={left} label={labels?.[0] ?? left.assetId} onHandle={onHandle} />
      <ViewerPane asset={right} label={labels?.[1] ?? right.assetId} onHandle={onHandle} />
    </div>
  );
}
