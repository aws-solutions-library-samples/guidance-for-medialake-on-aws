import { useCallback, useEffect, useRef } from 'react';
import { normalizeRightPanelTab, type LeftPanelTabId, type RightPanelTabId } from '../constants';
import {
  useActiveLeftTab,
  useActiveRightTab,
  useAssetDetailActions,
} from '../store/assetDetailStore';
import type { AssetType } from '../types';

export interface AssetDetailTabSearchPatch {
  leftTab?: LeftPanelTabId;
  rightTab?: RightPanelTabId;
}

export interface AssetDetailTabSearchOptions {
  replace?: boolean;
  consumed?: boolean;
}

export interface UseAssetDetailTabSearchSyncOptions {
  assetId: string;
  assetType?: AssetType;
  leftTab?: LeftPanelTabId;
  rightTab?: RightPanelTabId;
  hasRepresentationFocus: boolean;
  searchConsumed?: boolean;
  setActivePanel: (panel: 'left' | 'right') => void;
  onSearchChange?: (
    patch: AssetDetailTabSearchPatch,
    options?: AssetDetailTabSearchOptions
  ) => void;
}

interface CanonicalTabs {
  assetId: string;
  leftTab: LeftPanelTabId;
  rightTab: RightPanelTabId;
}

/**
 * Keeps the asset inspector's URL and rendered Zustand state in sync.
 *
 * The address owns navigation history while Zustand remains the render source.
 * User actions update both together; Back/Forward updates Zustand from the URL.
 * Missing parameters are written once with `replace`, so old links become
 * canonical without adding a synthetic history entry.
 */
export function useAssetDetailTabSearchSync({
  assetId,
  assetType,
  leftTab,
  rightTab,
  hasRepresentationFocus,
  searchConsumed = false,
  setActivePanel,
  onSearchChange,
}: UseAssetDetailTabSearchSyncOptions) {
  const activeLeftTab = useActiveLeftTab();
  const activeRightTab = useActiveRightTab();
  const actions = useAssetDetailActions();
  const previousTabsRef = useRef<CanonicalTabs | null>(null);
  const pendingCanonicalRef = useRef<string | null>(null);
  const pendingConsumptionRef = useRef<string | null>(null);
  const derivedRightParamRef = useRef<{ assetId: string; value: RightPanelTabId } | null>(null);

  useEffect(() => {
    if (!assetType) return;

    const canonicalLeftTab = leftTab ?? (hasRepresentationFocus ? 'files' : activeLeftTab);
    const canonicalRightTab = normalizeRightPanelTab(rightTab ?? activeRightTab, assetType);
    const previous = previousTabsRef.current?.assetId === assetId ? previousTabsRef.current : null;
    const rightParamWasDerived =
      rightTab !== undefined &&
      derivedRightParamRef.current?.assetId === assetId &&
      derivedRightParamRef.current.value === rightTab;

    if ((leftTab !== undefined || hasRepresentationFocus) && activeLeftTab !== canonicalLeftTab) {
      actions.setActiveLeftTab(canonicalLeftTab);
    }
    if (rightTab !== undefined && !rightParamWasDerived && activeRightTab !== canonicalRightTab) {
      actions.setActiveRightTab(canonicalRightTab);
    }

    const leftTabChanged = previous ? previous.leftTab !== canonicalLeftTab : true;
    const rightTabChanged = previous ? previous.rightTab !== canonicalRightTab : true;
    const mayOpenPanel = !searchConsumed;
    if (mayOpenPanel && (leftTab !== undefined || hasRepresentationFocus) && leftTabChanged) {
      actions.setLeftPanelOpen(true);
    }
    if (mayOpenPanel && rightTab !== undefined && !rightParamWasDerived && rightTabChanged) {
      actions.setRightPanelOpen(true);
    }

    if (!previous) {
      // A direct link naming both sides deterministically foregrounds the right
      // inspector on single-panel layouts. Wide layouts render both regardless.
      if (rightTab !== undefined) setActivePanel('right');
      else if (leftTab !== undefined || hasRepresentationFocus) setActivePanel('left');
    } else {
      const leftChanged = previous.leftTab !== canonicalLeftTab;
      const rightChanged = previous.rightTab !== canonicalRightTab;
      if (rightChanged) setActivePanel('right');
      else if (leftChanged) setActivePanel('left');
    }

    previousTabsRef.current = {
      assetId,
      leftTab: canonicalLeftTab,
      rightTab: canonicalRightTab,
    };

    const needsCanonicalSearch = leftTab === undefined || rightTab !== canonicalRightTab;
    if (needsCanonicalSearch && onSearchChange) {
      const signature = `${assetId}:${canonicalLeftTab}:${canonicalRightTab}`;
      if (pendingCanonicalRef.current !== signature) {
        pendingCanonicalRef.current = signature;
        if (rightTab === undefined) {
          // Remember that this value came from rendered state. On a non-timed
          // asset, canonicalizing a persisted Segment Metadata preference to
          // Asset Metadata must not erase the preference for the next video.
          derivedRightParamRef.current = { assetId, value: canonicalRightTab };
        }
        onSearchChange(
          { leftTab: canonicalLeftTab, rightTab: canonicalRightTab },
          { replace: true, consumed: true }
        );
      }
    } else {
      pendingCanonicalRef.current = null;
      if (
        derivedRightParamRef.current?.assetId === assetId &&
        rightTab !== derivedRightParamRef.current.value
      ) {
        derivedRightParamRef.current = null;
      }

      if (searchConsumed) {
        pendingConsumptionRef.current = null;
      } else if (onSearchChange && (leftTab !== undefined || rightTab !== undefined)) {
        const signature = `${assetId}:${canonicalLeftTab}:${canonicalRightTab}`;
        if (pendingConsumptionRef.current !== signature) {
          pendingConsumptionRef.current = signature;
          onSearchChange({}, { replace: true, consumed: true });
        }
      }
    }
  }, [
    actions,
    activeLeftTab,
    activeRightTab,
    assetId,
    assetType,
    hasRepresentationFocus,
    leftTab,
    onSearchChange,
    rightTab,
    searchConsumed,
    setActivePanel,
  ]);

  const selectLeftTab = useCallback(
    (tab: LeftPanelTabId) => {
      if (onSearchChange) {
        if (leftTab !== tab) onSearchChange({ leftTab: tab });
        return;
      }
      actions.setActiveLeftTab(tab);
      actions.setLeftPanelOpen(true);
      setActivePanel('left');
    },
    [actions, leftTab, onSearchChange, setActivePanel]
  );

  const selectRightTab = useCallback(
    (tab: RightPanelTabId) => {
      const resolved = assetType ? normalizeRightPanelTab(tab, assetType) : tab;
      derivedRightParamRef.current = null;
      if (onSearchChange) {
        if (rightTab !== resolved) onSearchChange({ rightTab: resolved });
        return;
      }
      actions.setActiveRightTab(resolved);
      actions.setRightPanelOpen(true);
      setActivePanel('right');
    },
    [actions, assetType, onSearchChange, rightTab, setActivePanel]
  );

  return { selectLeftTab, selectRightTab };
}
