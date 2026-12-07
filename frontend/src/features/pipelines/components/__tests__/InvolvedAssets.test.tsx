/**
 * InvolvedAssets — Unit Tests.
 */

import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));

import { InvolvedAssets, AssetChip } from '../InvolvedAssets';
import type { ProducedAssetRef } from '../../types';

describe('AssetChip', () => {
  it('shows an in/out text tag (never arrow-only)', () => {
    render(<AssetChip asset={{ assetId: 'a1', label: 'clip' }} direction="in" />);
    const chip = screen.getByTestId('asset-chip');
    expect(chip.getAttribute('data-direction')).toBe('in');
    expect(chip).toHaveTextContent('PIPELINES.EXECUTIONS.DETAIL.ASSET_IN');
    // links to the asset when permitted
    expect(screen.getByRole('link')).toHaveAttribute('href', '/assets/a1');
  });

  it('does not link when the ACL denies (no thumbnail/link)', () => {
    render(<AssetChip asset={{ assetId: 'secret', permitted: false }} direction="out" />);
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('fires preview only for playable+permitted media', () => {
    const onPreview = vi.fn();
    render(
      <AssetChip
        asset={{ assetId: 'a1', playable: true, permitted: true }}
        direction="in"
        onPreview={onPreview}
      />
    );
    fireEvent.click(screen.getByText('PIPELINES.EXECUTIONS.DETAIL.PREVIEW'));
    expect(onPreview).toHaveBeenCalledOnce();
  });
});

describe('InvolvedAssets', () => {
  const produced: ProducedAssetRef[] = [
    { assetId: 'out1', kind: 'representation', representationId: 'rep-1' },
  ];

  it('drops the asset link on produced rows for an asset-scoped surface', () => {
    // The asset-detail drawer is opened FROM a run card whose produced list is
    // this section, so every row otherwise repeated the id the reader is already
    // looking at.
    render(
      <InvolvedAssets
        inputSubjects={[{ assetId: 'in1' }]}
        producedAssets={[{ assetId: 'out1', kind: 'representation', representationId: 'rep-1' }]}
        hideProducedAssetLink
      />
    );
    const links = screen.getAllByRole('link').map((a) => a.getAttribute('href'));
    // The INPUT chip keeps its link: an input chip is identity-only, so hiding
    // the asset would leave an empty chip.
    expect(links).toContain('/assets/in1');
    expect(links).not.toContain('/assets/out1');
  });

  it('keeps the produced asset link by default (the run is the subject)', () => {
    render(
      <InvolvedAssets
        inputSubjects={[]}
        producedAssets={[{ assetId: 'out1', kind: 'representation', representationId: 'rep-1' }]}
      />
    );
    expect(screen.getAllByRole('link').map((a) => a.getAttribute('href'))).toContain(
      '/assets/out1'
    );
  });

  it('renders inputs as simple chips and produced artifacts as labelled ones', () => {
    render(<InvolvedAssets inputSubjects={[{ assetId: 'in1' }]} producedAssets={produced} />);

    // Inputs are identity only.
    const chips = screen.getAllByTestId('asset-chip');
    expect(chips.some((c) => c.getAttribute('data-direction') === 'in')).toBe(true);
    // Produced artifacts are catalog registrations, not just ids.
    expect(screen.getByTestId('produced-asset-chip')).toBeInTheDocument();
  });

  it('labels the produced section as a CATALOG registration', () => {
    // The step inspector on the same screen lists a step's RAW outputs and the
    // counts legitimately differ, so the heading has to distinguish the two.
    render(<InvolvedAssets inputSubjects={[]} producedAssets={produced} />);
    expect(
      screen.getByText('PIPELINES.EXECUTIONS.DETAIL.REGISTERED_IN_CATALOG')
    ).toBeInTheDocument();
  });

  it('shows the producing/resolving affordance until produced assets settle', () => {
    render(
      <InvolvedAssets inputSubjects={[{ assetId: 'in1' }]} producedAssets={[]} producedResolving />
    );
    expect(screen.getByTestId('produced-resolving')).toBeInTheDocument();
  });

  it('does not show resolving once settled', () => {
    render(
      <InvolvedAssets
        inputSubjects={[{ assetId: 'in1' }]}
        producedAssets={produced}
        producedResolving={false}
      />
    );
    expect(screen.queryByTestId('produced-resolving')).toBeNull();
  });
});
