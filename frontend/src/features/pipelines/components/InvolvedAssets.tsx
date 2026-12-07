/**
 * InvolvedAssets — an execution's inputs and its catalog registrations.
 *
 * Two asymmetric halves, on purpose:
 *
 * - INPUTS are identity only ("this run consumed asset X"), so they stay simple
 *   chips with an in/out text tag and an optional Preview affordance.
 * - PRODUCED artifacts are labelled registrations — what kind of thing was
 *   created, which representation, and which step made it — so they render as
 *   `ProducedAssetChip`.
 *
 * Produced artifacts settle asynchronously, so until the set resolves the
 * produced section shows a "resolving" affordance rather than an empty state that
 * would read as "this run produced nothing".
 */

import { useI18n } from '@/i18n';
import { Chip } from '@/shared/components/ui/primitives';
import { ProducedAssetList } from './ProducedAssetChip';
import type { ProducedAssetRef } from '../types';
import { InAppLink } from '@/shared/components/navigation';

export interface AssetRef {
  assetId: string;
  representationId?: string;
  label?: string;
  /**
   * Whether the viewer may see the thumbnail/preview (asset ACL).
   *
   * DECLARED BUT NOT ENFORCED — no caller populates this, so it defaults to
   * permitted. Treat it as a hook for the two-lens model rather than a working
   * gate; wiring it needs a readable-asset-ids resolver on the execution read
   * path, applied to REST, WS subscribe and media-sign together.
   */
  permitted?: boolean;
  /** Displayable media → show a play affordance. */
  playable?: boolean;
}

export type AssetDirection = 'in' | 'out';

export function AssetChip({
  asset,
  direction,
  onPreview,
}: {
  asset: AssetRef;
  direction: AssetDirection;
  onPreview?: (asset: AssetRef) => void;
}) {
  const { t } = useI18n('workflows');
  const permitted = asset.permitted ?? true;
  const tagKey =
    direction === 'in'
      ? 'PIPELINES.EXECUTIONS.DETAIL.ASSET_IN'
      : 'PIPELINES.EXECUTIONS.DETAIL.ASSET_OUT';

  return (
    <Chip data-testid="asset-chip" data-direction={direction} className="gap-1.5">
      {/* in/out tag carries a text label (never arrow-only). */}
      <span className="text-text-secondary">{t(tagKey)}</span>
      {permitted ? (
        <InAppLink href={`/assets/${asset.assetId}`} className="text-primary hover:underline">
          {asset.label ?? asset.assetId}
        </InAppLink>
      ) : (
        <span className="text-text-secondary">{asset.label ?? asset.assetId}</span>
      )}
      {asset.playable && permitted && (
        <button
          type="button"
          onClick={() => onPreview?.(asset)}
          className="text-primary hover:underline"
        >
          {t('PIPELINES.EXECUTIONS.DETAIL.PREVIEW')}
        </button>
      )}
    </Chip>
  );
}

export interface InvolvedAssetsProps {
  inputSubjects: AssetRef[];
  producedAssets: ProducedAssetRef[];
  /** Owning execution — needed for the produced chips' "made by <step>" links. */
  executionId?: string;
  /** produced_assets still settling → show a resolving affordance. */
  producedResolving?: boolean;
  /**
   * Drop the asset link on each produced row.
   *
   * For a surface already scoped to that asset, where every row would otherwise
   * repeat the id the reader is looking at. Only the PRODUCED half: an input
   * chip is identity-only, and its whole content is which asset the run
   * consumed, so hiding that would leave an empty chip.
   */
  hideProducedAssetLink?: boolean;
  onPreview?: (asset: AssetRef) => void;
}

export function InvolvedAssets({
  inputSubjects,
  producedAssets,
  executionId,
  producedResolving = false,
  hideProducedAssetLink = false,
  onPreview,
}: InvolvedAssetsProps) {
  const { t } = useI18n('workflows');

  return (
    <div className="space-y-3" data-testid="involved-assets">
      <section>
        <h4 className="text-xs font-medium text-text-secondary">
          {t('PIPELINES.EXECUTIONS.DETAIL.INPUT_ASSETS')}
        </h4>
        <div className="mt-1 flex flex-wrap gap-2">
          {inputSubjects.length === 0 ? (
            <span className="text-xs text-text-secondary">—</span>
          ) : (
            inputSubjects.map((a) => (
              <AssetChip key={a.assetId} asset={a} direction="in" onPreview={onPreview} />
            ))
          )}
        </div>
      </section>

      <section>
        {/* Named for what it actually is. The step inspector on this same screen
            lists a step's RAW outputs, and the counts differ legitimately — a
            heading of just "Produced" would make them look contradictory. */}
        <h4 className="text-xs font-medium text-text-secondary">
          {t('PIPELINES.EXECUTIONS.DETAIL.REGISTERED_IN_CATALOG')}
        </h4>
        <div className="mt-1">
          <ProducedAssetList
            producedAssets={producedAssets}
            executionId={executionId}
            resolving={producedResolving}
            hideAssetLink={hideProducedAssetLink}
          />
        </div>
      </section>
    </div>
  );
}
