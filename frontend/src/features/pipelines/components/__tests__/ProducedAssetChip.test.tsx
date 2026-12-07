/**
 * ProducedAssetChip — Unit Tests.
 *
 * The load-bearing behaviours: naming the three artifact kinds apart, labelling a
 * representation from its own purposes, and producing shareable deep links to the
 * representation, its components, and the step that made it.
 */

import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

import { ProducedAssetChip, ProducedAssetList } from '../ProducedAssetChip';
import {
  producedAssetHref,
  producedByStepHref,
  producedForAsset,
  producedRefKey,
} from '../producedAssetModel';
import type { ProducedAssetRef } from '../../types';

const versionRef: ProducedAssetRef = {
  assetId: 'ast-7c21',
  kind: 'version',
  representationId: 'rep-8f3a',
  purposes: ['proxy/viewing'],
  versionId: '01VER4',
  sizeBytes: 43_800_000,
  nodeRunId: 'nr-9',
  stepName: 'GenerateProxy',
  components: [
    { componentId: 'comp-9f2a1c', kind: 'video', format: 'mp4' },
    { componentId: 'comp-3b8d70', kind: 'audio', format: 'm4a' },
  ],
};

describe('href builders', () => {
  it('deep-links to a representation, and to a component within it', () => {
    expect(producedAssetHref(versionRef)).toBe('/assets/ast-7c21?rep=rep-8f3a');
    expect(producedAssetHref(versionRef, 'comp-9f2a1c')).toBe(
      '/assets/ast-7c21?rep=rep-8f3a&comp=comp-9f2a1c'
    );
  });

  it('omits the rep param for a net-new asset that has no representation', () => {
    expect(producedAssetHref({ assetId: 'ast-new', kind: 'asset' })).toBe('/assets/ast-new');
  });

  it('links a step back to its inspector, opened on logs', () => {
    expect(producedByStepHref('run-1', 'GenerateProxy')).toBe(
      '/workflows/executions?executionId=run-1&step=GenerateProxy&tab=logs'
    );
  });
});

describe('ref keying and scoping', () => {
  it('keys two versions of one representation as distinct artifacts', () => {
    expect(producedRefKey({ ...versionRef, versionId: '01VER3' })).not.toBe(
      producedRefKey({ ...versionRef, versionId: '01VER4' })
    );
  });

  it('scopes refs to one asset for the asset-detail lens', () => {
    const refs: ProducedAssetRef[] = [
      versionRef,
      { assetId: 'ast-OTHER', kind: 'representation', representationId: 'rep-x' },
    ];
    expect(producedForAsset(refs, 'ast-7c21')).toEqual([versionRef]);
    // Without a scope there is nothing to filter against, so nothing is claimed.
    expect(producedForAsset(refs, undefined)).toEqual([]);
  });
});

describe('ProducedAssetChip', () => {
  it('names WHAT was produced, not just that something was', () => {
    render(<ProducedAssetChip producedRef={versionRef} executionId="run-1" />);
    expect(screen.getByTestId('produced-asset-chip')).toHaveAttribute('data-kind', 'version');
    expect(screen.getByTestId('produced-kind')).toHaveTextContent(
      'PIPELINES.EXECUTIONS.DETAIL.PRODUCED_KINDS.VERSION'
    );
  });

  it('labels a version ref as a new version of the representation', () => {
    render(<ProducedAssetChip producedRef={versionRef} executionId="run-1" />);
    // No injected name map — the ref carries a production-time snapshot.
    const link = screen.getByTestId('produced-rep-link');
    expect(link).toHaveTextContent(
      'PIPELINES.EXECUTIONS.DETAIL.PRODUCED_REP_VERSION Viewing Proxy'
    );
    expect(link).toHaveAttribute('href', '/assets/ast-7c21?rep=rep-8f3a');
  });

  it('labels a non-version ref with the representation alone', () => {
    render(
      <ProducedAssetChip
        producedRef={{ ...versionRef, kind: 'representation', versionId: '01VER1' }}
      />
    );
    const text = screen.getByTestId('produced-rep-link').textContent ?? '';
    expect(text).toContain('PIPELINES.EXECUTIONS.DETAIL.PRODUCED_REP Viewing Proxy');
    expect(text).not.toContain('PRODUCED_REP_VERSION');
  });

  it('falls back to the representation id when a ref carries no purposes', () => {
    // Ugly but honest; a blank label would just look broken.
    render(
      <ProducedAssetChip
        producedRef={{ assetId: 'a1', kind: 'representation', representationId: 'rep-bare' }}
      />
    );
    expect(screen.getByTestId('produced-rep-link')).toHaveTextContent('rep-bare');
  });

  it('renders no representation pill for a net-new asset', () => {
    render(<ProducedAssetChip producedRef={{ assetId: 'ast-new', kind: 'asset' }} />);
    expect(screen.queryByTestId('produced-rep-link')).toBeNull();
    expect(screen.getByTestId('produced-asset-chip')).toHaveAttribute('data-kind', 'asset');
  });

  it('links each component to itself inside the Files deck', () => {
    render(<ProducedAssetChip producedRef={versionRef} executionId="run-1" defaultExpanded />);
    expect(screen.getByTestId('produced-component-comp-9f2a1c')).toHaveAttribute(
      'href',
      '/assets/ast-7c21?rep=rep-8f3a&comp=comp-9f2a1c'
    );
    expect(screen.getByTestId('produced-component-comp-3b8d70')).toHaveTextContent('audio');
  });

  it('links to the step that made it', () => {
    render(<ProducedAssetChip producedRef={versionRef} executionId="run-1" />);
    expect(screen.getByTestId('produced-step-link')).toHaveAttribute(
      'href',
      '/workflows/executions?executionId=run-1&step=GenerateProxy&tab=logs'
    );
  });

  it('omits the step link when the node run was never resolved to a step', () => {
    // Both writers are async, so an unresolved step name is normal — better no
    // link than a dead one.
    render(
      <ProducedAssetChip producedRef={{ ...versionRef, stepName: undefined }} executionId="run-1" />
    );
    expect(screen.queryByTestId('produced-step-link')).toBeNull();
  });

  it('omits the step link when there is no execution to link into', () => {
    render(<ProducedAssetChip producedRef={versionRef} />);
    expect(screen.queryByTestId('produced-step-link')).toBeNull();
  });

  it('drops the asset link on a surface already scoped to that asset', () => {
    render(<ProducedAssetChip producedRef={versionRef} hideAssetLink />);
    expect(screen.queryByText('ast-7c21')).toBeNull();
    // The representation is still reachable.
    expect(screen.getByTestId('produced-rep-link')).toBeInTheDocument();
  });

  it('renders no links at all when the asset ACL denies the viewer', () => {
    render(<ProducedAssetChip producedRef={{ ...versionRef, permitted: false }} />);
    expect(screen.queryByTestId('produced-rep-link')).toBeNull();
    expect(screen.queryByTestId('produced-components')).toBeNull();
    expect(screen.getByText('ast-7c21')).toBeInTheDocument();
  });

  it('treats an unpopulated permitted flag as not-denied', () => {
    // `permitted` is declared but nothing populates it yet; reading undefined as
    // denied would hide every chip.
    render(<ProducedAssetChip producedRef={versionRef} />);
    expect(screen.getByTestId('produced-rep-link')).toBeInTheDocument();
  });
});

describe('ProducedAssetList', () => {
  it('keeps two versions of one representation as distinct artifacts', () => {
    render(
      <ProducedAssetList
        producedAssets={[
          { ...versionRef, versionId: '01VER3' },
          { ...versionRef, versionId: '01VER4' },
        ]}
        executionId="run-1"
      />
    );
    expect(screen.getAllByTestId('produced-asset-chip')).toHaveLength(2);
  });

  it('shows a resolving affordance rather than an empty state while settling', () => {
    // produced_assets arrives via SQS, so "empty" right after a run goes terminal
    // would read as "produced nothing".
    render(<ProducedAssetList producedAssets={[]} resolving />);
    expect(screen.getByTestId('produced-resolving')).toBeInTheDocument();
  });

  it('shows an empty marker once settled with nothing produced', () => {
    render(<ProducedAssetList producedAssets={[]} />);
    expect(screen.queryByTestId('produced-resolving')).toBeNull();
    expect(screen.getByText('—')).toBeInTheDocument();
  });
});

describe('component file list', () => {
  it('is collapsed by default and opens on the toggle', () => {
    render(<ProducedAssetChip producedRef={versionRef} executionId="run-1" />);

    const toggle = screen.getByTestId('produced-components-toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('produced-components')).toBeNull();

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('produced-components')).toBeInTheDocument();
  });

  it('starts open when the host asks for it', () => {
    render(<ProducedAssetChip producedRef={versionRef} executionId="run-1" defaultExpanded />);
    expect(screen.getByTestId('produced-components')).toBeInTheDocument();
  });

  it('renders the list OUTSIDE the row that holds "made by <step>"', () => {
    // The actual fix. While the list lived inside that flex row it shared the
    // width with "made by GenerateProxy", leaving it 103px in a 320px rail —
    // enough to wrap a 13-character component id onto two lines. Sharing the row
    // with the toggle is fine; sharing it with the LIST is not.
    render(<ProducedAssetChip producedRef={versionRef} executionId="run-1" defaultExpanded />);

    const list = screen.getByTestId('produced-components');
    const stepLink = screen.getByTestId('produced-step-link');
    expect(list.contains(stepLink)).toBe(false);
    expect(stepLink.parentElement?.contains(list)).toBe(false);
    // Toggle and step link still share their row, so a collapsed chip is no
    // taller than it was.
    const toggle = screen.getByTestId('produced-components-toggle');
    expect(toggle.parentElement).toBe(stepLink.parentElement);
  });

  it('keeps the component id on one line', () => {
    render(<ProducedAssetChip producedRef={versionRef} executionId="run-1" defaultExpanded />);
    const id = screen.getByText('comp-9f2a1c');
    expect(id).toHaveClass('whitespace-nowrap');
    // And it does not shrink, so the kind label to its left gives up space first
    // rather than the id gaining an ellipsis.
    expect(id).toHaveClass('shrink-0');
  });

  it('shows no toggle for an artifact with no components', () => {
    render(
      <ProducedAssetChip producedRef={{ assetId: 'ast-new', kind: 'asset' }} executionId="run-1" />
    );
    expect(screen.queryByTestId('produced-components-toggle')).toBeNull();
    expect(screen.queryByTestId('produced-components')).toBeNull();
  });
});

describe('per-artifact detail slot', () => {
  /**
   * A slot rather than more props: what belongs under a produced artifact depends
   * on the host, and the executions API does not have it. The asset-detail
   * Pipelines lens fills it with each representation's provenance (when it was
   * produced, its lineage) — facts that previously lived in a separate stack of
   * cards below the run list, each repeating the run's own pipeline name.
   */
  it('renders the slot as the chip\u2019s own last row', () => {
    render(
      <ProducedAssetChip
        producedRef={versionRef}
        executionId="run-1"
        detail={<span data-testid="slot-content">produced at …</span>}
      />
    );
    const chip = screen.getByTestId('produced-asset-chip');
    const slot = screen.getByTestId('slot-content');
    expect(chip).toContainElement(slot);
    // Last child, so it reads as a footnote to the artifact above it rather than
    // interrupting the identity row.
    expect(chip.lastElementChild).toBe(slot);
  });

  it('changes nothing when no slot is supplied', () => {
    render(<ProducedAssetChip producedRef={versionRef} executionId="run-1" />);
    expect(screen.queryByTestId('slot-content')).toBeNull();
  });

  it('gives the list a slot per artifact, keyed to that artifact', () => {
    render(
      <ProducedAssetList
        producedAssets={[
          { ...versionRef, representationId: 'rep-a' },
          { ...versionRef, representationId: 'rep-b' },
        ]}
        executionId="run-1"
        renderDetail={(ref) => <span data-testid="slot-content">{ref.representationId}</span>}
      />
    );
    const slots = screen.getAllByTestId('slot-content');
    expect(slots.map((s) => s.textContent)).toEqual(['rep-a', 'rep-b']);
  });

  it('lets the slot opt out per artifact', () => {
    // The asset-detail lens returns null for a net-new asset with no
    // representation — there is no representation to have provenance for.
    render(
      <ProducedAssetList
        producedAssets={[
          { ...versionRef, representationId: 'rep-a' },
          { assetId: 'ast-new', kind: 'asset' },
        ]}
        executionId="run-1"
        renderDetail={(ref) => (ref.representationId ? <span data-testid="slot-content" /> : null)}
      />
    );
    expect(screen.getAllByTestId('slot-content')).toHaveLength(1);
  });
});
