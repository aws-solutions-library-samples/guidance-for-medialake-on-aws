/**
 * RightMetadataPanel — Component Tests
 *
 * Verifies the per-asset-type tab set: timed media (video/audio) get the full
 * locked axis including Segment Metadata; non-timed assets (image/document/3D)
 * hide the tab, clamp a stale persisted `segment-metadata` selection back to
 * Asset Metadata (derived — never written to the store), and drop the
 * Entities → Segments cross-link wiring.
 */

import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// --- Mocks (shell + data-plane isolation) ---
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/hooks/useResizable', () => ({
  useResizable: ({ initialWidth }: { initialWidth: number }) => ({
    width: initialWidth,
    isResizing: false,
    resizeHandleProps: { onMouseDown: vi.fn() },
  }),
}));

vi.mock('framer-motion', () => {
  const passthrough =
    (Tag: 'div' | 'aside') =>
    ({ children, ...props }: Record<string, unknown> & { children?: React.ReactNode }) => {
      // eslint-disable-next-line @typescript-eslint/no-unused-vars
      const { initial, animate, exit, variants, transition, layout, ...rest } = props;
      return React.createElement(Tag, rest, children);
    };
  return {
    AnimatePresence: ({ children }: { children: React.ReactNode }) => <>{children}</>,
    motion: { div: passthrough('div'), aside: passthrough('aside') },
  };
});

// Tab bodies stubbed — this suite tests the panel's tab wiring, not the tabs.
vi.mock('../asset-metadata/AssetMetadataTab', () => ({
  AssetMetadataTab: () => <div data-testid="asset-metadata-body" />,
}));
vi.mock('../comments/CommentsReviewsTab', () => ({
  CommentsReviewsTab: () => <div data-testid="comments-body" />,
}));
vi.mock('../segment-metadata/SegmentMetadataTab', () => ({
  SegmentMetadataTab: () => <div data-testid="segment-body" />,
}));
vi.mock('../entities/EntitiesTab', () => ({
  EntitiesTab: ({ onOpenSegmentMetadata }: { onOpenSegmentMetadata?: () => void }) => (
    <div data-testid="entities-body" data-has-crosslink={onOpenSegmentMetadata ? 'yes' : 'no'} />
  ),
}));

const activeRightTabMock = vi.fn<() => string>(() => 'asset-metadata');
const setActiveRightTab = vi.fn();
const requestTransition = vi.fn(async (transition: () => void) => {
  transition();
  return true;
});
vi.mock('../../../context/SegmentEditorGuardContext', () => ({
  useSegmentEditorGuard: () => ({ requestTransition, isDirty: false, setDirty: vi.fn() }),
}));
vi.mock('../../../store/assetDetailStore', () => ({
  useRightPanelOpen: () => true,
  useRightPanelWidth: () => 320,
  useActiveRightTab: () => activeRightTabMock(),
  useAssetDetailActions: () => ({
    toggleRightPanel: vi.fn(),
    setRightPanelWidth: vi.fn(),
    setActiveRightTab,
  }),
}));

import { RightMetadataPanel } from '../RightMetadataPanel';
import type { Asset, AssetType } from '../../../types';

function makeAsset(type: AssetType): Asset {
  return { assetId: 'ast-1', type } as unknown as Asset;
}

const SEGMENT_TAB_NAME = /SEGMENT_METADATA/;

afterEach(() => {
  cleanup();
  activeRightTabMock.mockReturnValue('asset-metadata');
  setActiveRightTab.mockReset();
  requestTransition.mockClear();
});

describe('RightMetadataPanel — per-asset-type tab set', () => {
  it('renders the full locked axis for timed media (video)', () => {
    render(<RightMetadataPanel asset={makeAsset('video')} />);

    const tabs = screen.getAllByRole('tab');
    expect(tabs).toHaveLength(4);
    expect(screen.getByRole('tab', { name: SEGMENT_TAB_NAME })).toBeInTheDocument();
  });

  it('hides the Segment Metadata tab for non-timed assets (image)', () => {
    render(<RightMetadataPanel asset={makeAsset('image')} />);

    const tabs = screen.getAllByRole('tab');
    expect(tabs).toHaveLength(3);
    expect(screen.queryByRole('tab', { name: SEGMENT_TAB_NAME })).toBeNull();
  });

  it('shows Segment Metadata content for a persisted segment selection on a video', () => {
    activeRightTabMock.mockReturnValue('segment-metadata');
    render(<RightMetadataPanel asset={makeAsset('video')} />);

    expect(screen.getByTestId('segment-body')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: SEGMENT_TAB_NAME })).toHaveAttribute(
      'aria-selected',
      'true'
    );
  });

  it('clamps a persisted segment selection to Asset Metadata on an image — without writing the store', () => {
    activeRightTabMock.mockReturnValue('segment-metadata');
    render(<RightMetadataPanel asset={makeAsset('image')} />);

    expect(screen.getByTestId('asset-metadata-body')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /ASSET_METADATA/ })).toHaveAttribute(
      'aria-selected',
      'true'
    );
    // Derived clamp only — the persisted value must survive for the next video.
    expect(setActiveRightTab).not.toHaveBeenCalled();
  });

  it('routes tab changes through the unsaved-edit transition guard', async () => {
    render(<RightMetadataPanel asset={makeAsset('video')} />);

    await userEvent.click(screen.getByRole('tab', { name: 'DETAIL.SHELL.TABS.ENTITIES' }));

    expect(requestTransition).toHaveBeenCalledOnce();
    expect(setActiveRightTab).toHaveBeenCalledWith('entities');
  });

  it('wires the Entities → Segments cross-link only for timed media', () => {
    activeRightTabMock.mockReturnValue('entities');

    render(<RightMetadataPanel asset={makeAsset('audio')} />);
    expect(screen.getByTestId('entities-body')).toHaveAttribute('data-has-crosslink', 'yes');
    cleanup();

    render(<RightMetadataPanel asset={makeAsset('pdf')} />);
    expect(screen.getByTestId('entities-body')).toHaveAttribute('data-has-crosslink', 'no');
  });
});
