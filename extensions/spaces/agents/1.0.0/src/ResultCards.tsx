/**
 * The search results of one tab, drawn with Console's own asset card.
 *
 * `AssetCard` inside a `VirtualCardGrid` is what Console's search results use
 * (`ContentResultList`), with the same data mapping (`transformSearchResultToCardData`) and the
 * same action set (`useAssetCardActions('search')`). Nothing here draws a card.
 *
 * - A press opens the asset in a tab of this Space (requirement 17), not Console's asset page.
 * - A moment hit (a clip of an asset) shows its owning asset's card, once per asset.
 * - A hit with no usable asset id gets no card: the card would open nothing.
 * - There is no selection checkbox and no "add to bin": Agents has no bin and no bulk actions.
 */
import { useMemo } from 'react';
import {
  AssetCard,
  CardConfigProvider,
  VirtualCardGrid,
  useAssetCardActions,
  type AssetCardData,
  type CardAction,
} from '@/shared/components/cards';
import { transformSearchResultToCardData } from '@/features/assets/utils/transformAsset';
import { useSpaceT } from '@/features/spaces/useSpaceT';
import { toAssetRows, type ResultHit } from './resultRows';

/**
 * The least card width in the results panel. The grid counts columns from its own width, so
 * this is the panel's width, not the window's. Console's widths (240 px for its default card
 * size) give one card per row in the 480 px panel; 200 gives two there (455 px inside), one in
 * the 360 px narrowest panel and the phone sheet, and three once the panel is about 660 px or wider.
 */
const PANEL_CARD_MIN_WIDTH = 200;

export function ResultCards({
  hits,
  canOpen,
  onOpenAsset,
}: {
  hits: readonly ResultHit[];
  canOpen: (assetId: string) => boolean;
  onOpenAsset: (assetId: string) => void;
}) {
  const t = useSpaceT();
  const rows = useMemo(() => toAssetRows(hits, canOpen), [hits, canOpen]);
  const ids = useMemo(() => rows.map((row) => row.id), [rows]);
  const { getActions, dialogs } = useAssetCardActions('search', ids);
  // "Details" opens the asset in this Space, like a press on the card; Console's own open
  // action would leave for Console's asset page.
  const actionsHere = (data: AssetCardData): CardAction[] =>
    getActions(data)
      .filter((action) => action.id !== 'addToBin')
      .map((action) =>
        action.id === 'open' ? { ...action, onAction: () => onOpenAsset(data.id) } : action
      );

  if (rows.length === 0) {
    return <p className="text-sm text-[var(--color-text-secondary)]">{t('RESULTS.NONE')}</p>;
  }
  return (
    <CardConfigProvider screenContext="search" orientation="vertical">
      <VirtualCardGrid
        items={rows}
        minColumnWidth={PANEL_CARD_MIN_WIDTH}
        aria-label={t('RESULTS.LIST_LABEL')}
        onOpen={(row) => onOpenAsset(row.id)}
        renderCard={(row, onPress) => (
          <AssetCard
            data={transformSearchResultToCardData(row.item)}
            getActions={actionsHere}
            onPress={onPress}
          />
        )}
      />
      {dialogs}
    </CardConfigProvider>
  );
}
