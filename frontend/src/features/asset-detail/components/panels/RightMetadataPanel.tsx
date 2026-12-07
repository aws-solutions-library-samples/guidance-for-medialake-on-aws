/**
 * RightMetadataPanel — the descriptive world (locked axis).
 *
 * Asset Metadata · Entities · Segment Metadata · Comments & Reviews, inside
 * the shared {@link TabbedSidePanel}. Right-rail labels wrap to two lines
 * ("Asset⏎Metadata"); the shared 52px tab minimum keeps both panel bodies
 * starting at the same y.
 *
 * Interim bodies: Asset Metadata renders the existing editable
 * Identity fields (real flat API — the card build is separate); Entities,
 * Segment Metadata, and Comments & Reviews render honest chrome +
 * empty states until their stories land. Never fake data.
 *
 * Segment Metadata only exists for timed media (video/audio) — segments are
 * time-coded, so images / documents / 3D hide the tab entirely rather than
 * showing a permanently-dead one. The persisted active tab is clamped to the
 * visible set per asset (derived — the stored value survives, so returning to
 * a video restores the segment selection), and the Entities → Segments
 * cross-link is only wired when the tab exists.
 */

import { memo, useMemo } from 'react';
import { LayoutList, Shapes, Rows3, MessageSquare } from 'lucide-react';
import { useI18n } from '@/i18n';
import { TabbedSidePanel, type PanelTabDescriptor } from '@/shared/components/panel';
import { AssetMetadataTab } from './asset-metadata/AssetMetadataTab';
import { CommentsReviewsTab } from './comments/CommentsReviewsTab';
import { EntitiesTab } from './entities/EntitiesTab';
import { SegmentMetadataTab } from './segment-metadata/SegmentMetadataTab';
import {
  useRightPanelOpen,
  useRightPanelWidth,
  useActiveRightTab,
  useAssetDetailActions,
} from '../../store/assetDetailStore';
import {
  normalizeRightPanelTab,
  supportsSegmentMetadata,
  type RightPanelTabId,
} from '../../constants';
import { useSegmentEditorGuard } from '../../context/SegmentEditorGuardContext';
import type { Asset } from '../../types';

export interface RightMetadataPanelProps {
  /** The asset (Asset Metadata tab owns its data plane from here). */
  asset: Asset;
  /** Route-aware selection handler; omitted in non-asset-detail consumers. */
  onTabChange?: (tab: RightPanelTabId) => void;
  /** Seek the player to an absolute time (transcript / segment chips). */
  onSeek?: (seconds: number) => void;
  /** Desktop renders under the row; narrow layouts use a focused drawer. */
  editorPlacement?: 'inline' | 'drawer';
  /** Fill a stacked tablet row without changing the stored desktop width. */
  fillWidth?: boolean;
  /** Optional className for additional styling */
  className?: string;
}

export const RightMetadataPanel = memo(function RightMetadataPanel({
  asset,
  onTabChange,
  onSeek,
  editorPlacement = 'inline',
  fillWidth = false,
  className,
}: RightMetadataPanelProps) {
  const { t } = useI18n(['assets', 'common']);
  const isOpen = useRightPanelOpen();
  const width = useRightPanelWidth();
  const activeTab = useActiveRightTab();
  const { toggleRightPanel, setRightPanelWidth, setActiveRightTab } = useAssetDetailActions();
  const selectTab = onTabChange ?? setActiveRightTab;
  const { requestTransition } = useSegmentEditorGuard();

  // Segments are time-coded — non-timed assets (image / document / 3D / …)
  // get no Segment Metadata tab and no Entities → Segments cross-link.
  const segmentsSupported = supportsSegmentMetadata(asset.type);

  const tabs = useMemo<PanelTabDescriptor[]>(
    () => [
      {
        id: 'asset-metadata',
        // Short visible label, full name as the accessible name: four tabs in a
        // ~320px rail leaves ~66px of text per tab, and "Asset Metadata" does
        // not fit. See PanelTabBar — one truncated line, `title` for the rest.
        label: t('DETAIL.SHELL.TABS.ASSET_METADATA_SHORT'),
        ariaLabel: t('DETAIL.SHELL.TABS.ASSET_METADATA'),
        icon: LayoutList,
        render: () => <AssetMetadataTab asset={asset} />,
      },
      {
        id: 'entities',
        label: t('DETAIL.SHELL.TABS.ENTITIES'),
        icon: Shapes,
        render: () => (
          <EntitiesTab
            assetId={asset.assetId}
            onSeek={onSeek}
            onOpenSegmentMetadata={
              segmentsSupported
                ? () => void requestTransition(() => selectTab('segment-metadata'))
                : undefined
            }
          />
        ),
      },
      ...(segmentsSupported
        ? [
            {
              id: 'segment-metadata',
              label: t('DETAIL.SHELL.TABS.SEGMENT_METADATA_SHORT'),
              ariaLabel: t('DETAIL.SHELL.TABS.SEGMENT_METADATA'),
              icon: Rows3,
              render: () => (
                <SegmentMetadataTab
                  assetId={asset.assetId}
                  onSeek={onSeek}
                  editorPlacement={editorPlacement}
                />
              ),
            } satisfies PanelTabDescriptor,
          ]
        : []),
      {
        id: 'comments-reviews',
        // Kept at full length, unlike its neighbours: "Comments" alone does not
        // convey the review half, and the tab strip now reserves two lines, so
        // this wraps rather than truncating.
        label: t('DETAIL.SHELL.TABS.COMMENTS_REVIEWS'),
        icon: MessageSquare,
        render: () => <CommentsReviewsTab asset={asset} onSeek={onSeek} />,
      },
    ],
    [t, asset, onSeek, selectTab, segmentsSupported, editorPlacement, requestTransition]
  );

  // Clamp the (persisted, asset-agnostic) active tab to this asset's tab set.
  // Derived, never written back — a video's segment selection survives a
  // detour through an image asset.
  const effectiveActiveTab = normalizeRightPanelTab(activeTab, asset.type);

  return (
    <TabbedSidePanel
      tabs={tabs}
      activeTab={effectiveActiveTab}
      onTabChange={(id) => void requestTransition(() => selectTab(normalizeRightPanelTab(id)))}
      tablistLabel={t('TABS.ARIA_LABEL')}
      isOpen={isOpen}
      onToggle={() => void requestTransition(toggleRightPanel)}
      width={width}
      onWidthChange={setRightPanelWidth}
      minWidth={280}
      maxWidth={500}
      defaultWidth={320}
      side="right"
      resizable={!fillWidth}
      fillWidth={fillWidth}
      elevated
      ariaLabel={t('ACCESSIBILITY.AI_METADATA_PANEL')}
      className={className}
      idPrefix="asset-detail-right-panel"
    />
  );
});
