/**
 * AssetPipelinesTab — Unit Tests.
 */

import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
// The stories summary fetches on its own (E-5); it has its own tests.
vi.mock('../AssetStoriesSummary', () => ({ AssetStoriesSummary: () => null }));

import { AssetPipelinesTab } from '../AssetPipelinesTab';
import type { Execution, ExecutionStatus } from '../../types';

function exec(id: string, status: ExecutionStatus, startTime = '2026-07-05T00:00:00Z'): Execution {
  return {
    executionId: id,
    pipelineId: 'p',
    pipelineName: `pipe-${id}`,
    status,
    startTime,
  } as Execution;
}

describe('AssetPipelinesTab', () => {
  it('shows empty state when no activity', () => {
    render(<AssetPipelinesTab executions={[]} />);
    expect(screen.getByTestId('asset-pipelines-empty')).toBeInTheDocument();
  });

  it('shows Now Processing for running + History for terminal', () => {
    render(<AssetPipelinesTab executions={[exec('live', 'running'), exec('done', 'succeeded')]} />);
    expect(screen.getByTestId('now-processing')).toBeInTheDocument();
    expect(screen.getByTestId('asset-history')).toBeInTheDocument();
    expect(screen.getByText('pipe-live')).toBeInTheDocument();
    expect(screen.getByText('pipe-done')).toBeInTheDocument();
  });

  it('omits Now Processing when nothing running', () => {
    render(<AssetPipelinesTab executions={[exec('done', 'succeeded')]} />);
    expect(screen.queryByTestId('now-processing')).toBeNull();
  });

  it('opens an execution on row click', () => {
    const onOpen = vi.fn();
    render(<AssetPipelinesTab executions={[exec('done', 'succeeded')]} onOpenExecution={onOpen} />);
    fireEvent.click(screen.getByText('pipe-done'));
    expect(onOpen).toHaveBeenCalledWith('done');
  });

  it('renders no focusable button without an open handler', () => {
    // A tabbable control that does nothing teaches keyboard users to
    // distrust the card — without a handler the card is plain content.
    render(<AssetPipelinesTab executions={[exec('done', 'succeeded')]} />);
    const card = screen.getByTestId('run-card');
    expect(card).toBeInTheDocument();
    // Scoped to the CARD: the section toolbar above it legitimately renders
    // buttons (filter chips), which a document-wide query would pick up.
    expect(card.querySelector('button')).toBeNull();
  });

  it('shows the labeled start date and the as-ran version pill, but no run number', () => {
    const run = { ...exec('done', 'succeeded'), pipelineVersion: 4 };
    render(<AssetPipelinesTab executions={[run]} />);

    // t() is mocked to echo keys — the card carries labeled, formatted parts.
    expect(screen.getByText('PIPELINES.EXECUTIONS.ASSET.STARTED')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.EXECUTIONS.ASSET.VERSION_PILL')).toBeInTheDocument();
    // The short run id was noise — it identified nothing a user could act on.
    expect(screen.queryByText('PIPELINES.EXECUTIONS.ASSET.RUN_SHORT')).toBeNull();
  });

  it('omits the version pill when the as-ran version is unknown', () => {
    render(<AssetPipelinesTab executions={[exec('done', 'succeeded')]} />);
    expect(screen.queryByText('PIPELINES.EXECUTIONS.ASSET.VERSION_PILL')).toBeNull();
  });

  // "run → Viewing Proxy v4" cross-links, now self-labelling.
  describe('produced cross-links', () => {
    const producedRun: Execution = {
      ...exec('run1', 'succeeded'),
      producedAssets: [
        {
          assetId: 'ast-1',
          kind: 'version',
          representationId: 'rep-proxy',
          purposes: ['proxy/viewing'],
          versionId: '01VER4',
          nodeRunId: 'nr-9',
          stepName: 'GenerateProxy',
        },
        // Different asset — filtered out by the lens scope.
        {
          assetId: 'ast-OTHER',
          kind: 'representation',
          representationId: 'rep-x',
          versionId: '01VER1',
        },
        // A net-new asset on THIS asset: still an artifact, just no rep to link.
        { assetId: 'ast-1', kind: 'asset' },
      ],
    };

    it('renders self-labelled chips for produced refs on THIS asset', () => {
      render(<AssetPipelinesTab executions={[producedRun]} assetId="ast-1" />);

      const chips = screen.getByTestId('produced-chips');
      // Both refs on this asset render; only the other asset's is filtered out.
      expect(chips.querySelectorAll('[data-testid="produced-asset-chip"]')).toHaveLength(2);
      // The label comes from the ref's own purposes — no injected name map.
      expect(screen.getByTestId('produced-rep-link')).toHaveAttribute(
        'href',
        '/assets/ast-1?rep=rep-proxy'
      );
    });

    it('links the artifact back to the step that made it', () => {
      render(<AssetPipelinesTab executions={[producedRun]} assetId="ast-1" />);
      expect(screen.getByTestId('produced-step-link')).toHaveAttribute(
        'href',
        '/workflows/executions?executionId=run1&step=GenerateProxy&tab=logs'
      );
    });

    it('renders no chips without produced refs or without assetId scope', () => {
      render(<AssetPipelinesTab executions={[exec('plain', 'succeeded')]} assetId="ast-1" />);
      expect(screen.queryByTestId('produced-chips')).toBeNull();

      render(<AssetPipelinesTab executions={[producedRun]} />);
      expect(screen.queryByTestId('produced-chips')).toBeNull();
    });

    it('threads the host\u2019s per-artifact slot down to each chip', () => {
      // The asset-detail lens uses this to put each representation's provenance
      // (produced-at, lineage) on the artifact row itself, instead of a separate
      // stack of cards below the run list that repeated this run's pipeline name
      // once per representation.
      render(
        <AssetPipelinesTab
          executions={[producedRun]}
          assetId="ast-1"
          renderProducedDetail={(ref) => (
            <span data-testid="produced-detail">{ref.representationId ?? 'no-rep'}</span>
          )}
        />
      );
      expect(screen.getAllByTestId('produced-detail').map((n) => n.textContent)).toEqual([
        'rep-proxy',
        'no-rep',
      ]);
    });

    it('opens each artifact\u2019s file list with the artifact', () => {
      // In the drawer a collapsed component list keeps a long run scannable, but
      // here the artifacts are already behind the run's own disclosure — a second
      // click to reach the files means opening two things to learn what a run made.
      const withFiles: Execution = {
        ...exec('run-files', 'succeeded'),
        producedAssets: [
          {
            assetId: 'ast-1',
            kind: 'representation',
            representationId: 'rep-scrub',
            components: [
              { componentId: 'comp-1', kind: 'image', format: 'jpg' },
              { componentId: 'comp-2', kind: 'text', format: 'vtt' },
            ],
          },
        ],
      } as Execution;
      render(<AssetPipelinesTab executions={[withFiles]} assetId="ast-1" />);
      expect(screen.getByTestId('produced-components')).toBeInTheDocument();
      expect(screen.getByTestId('produced-components-toggle')).toHaveAttribute(
        'aria-expanded',
        'true'
      );
    });
  });

  describe('run disclosure', () => {
    const withArtifacts = (id: string, startTime: string): Execution =>
      ({
        ...exec(id, 'succeeded', startTime),
        producedAssets: [
          {
            assetId: 'ast-1',
            kind: 'representation',
            representationId: `rep-${id}`,
            versionId: '01VER1',
          },
        ],
      }) as Execution;

    const newest = withArtifacts('newest', '2026-07-09T00:00:00Z');
    const older = withArtifacts('older', '2026-07-01T00:00:00Z');

    it('opens the newest run and leaves older ones collapsed', () => {
      // An asset through several pipelines otherwise opens as a wall of artifact
      // rows, burying the run history the tab exists to show.
      render(<AssetPipelinesTab executions={[older, newest]} assetId="ast-1" />);

      const toggles = screen.getAllByTestId('produced-disclosure-toggle');
      expect(toggles).toHaveLength(2);
      // History is newest-first, so the first toggle belongs to `newest`.
      expect(toggles[0]).toHaveAttribute('aria-expanded', 'true');
      expect(toggles[1]).toHaveAttribute('aria-expanded', 'false');
      expect(screen.getAllByTestId('produced-chips')).toHaveLength(1);
    });

    it('counts the artifacts on the collapsed toggle', () => {
      // The label has to say what is hidden, or a collapsed run reads as a run
      // that produced nothing.
      render(<AssetPipelinesTab executions={[newest]} assetId="ast-1" />);
      expect(screen.getByTestId('produced-disclosure-toggle')).toHaveTextContent(
        'PIPELINES.EXECUTIONS.ASSET.PRODUCED_DISCLOSURE'
      );
    });

    it('toggles one run without touching the others', () => {
      render(<AssetPipelinesTab executions={[older, newest]} assetId="ast-1" />);
      const toggles = screen.getAllByTestId('produced-disclosure-toggle');

      fireEvent.click(toggles[1]);
      expect(toggles[1]).toHaveAttribute('aria-expanded', 'true');
      expect(toggles[0]).toHaveAttribute('aria-expanded', 'true');
      expect(screen.getAllByTestId('produced-chips')).toHaveLength(2);
    });

    it('collapses and expands every run from the toolbar chevrons', () => {
      render(<AssetPipelinesTab executions={[older, newest]} assetId="ast-1" />);

      fireEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.COLLAPSE_ALL' }));
      expect(
        screen
          .getAllByTestId('produced-disclosure-toggle')
          .map((b) => b.getAttribute('aria-expanded'))
      ).toEqual(['false', 'false']);

      fireEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.EXPAND_ALL' }));
      expect(
        screen
          .getAllByTestId('produced-disclosure-toggle')
          .map((b) => b.getAttribute('aria-expanded'))
      ).toEqual(['true', 'true']);
    });

    it('re-applies collapse-all after a card was reopened by hand', () => {
      // The reason the command carries a nonce: a bare boolean would not change
      // on the second press, so the reopened card would stay open.
      render(<AssetPipelinesTab executions={[older, newest]} assetId="ast-1" />);

      fireEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.COLLAPSE_ALL' }));
      fireEvent.click(screen.getAllByTestId('produced-disclosure-toggle')[0]);
      expect(screen.getAllByTestId('produced-disclosure-toggle')[0]).toHaveAttribute(
        'aria-expanded',
        'true'
      );

      fireEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.COLLAPSE_ALL' }));
      expect(
        screen
          .getAllByTestId('produced-disclosure-toggle')
          .map((b) => b.getAttribute('aria-expanded'))
      ).toEqual(['false', 'false']);
    });

    it('shows no toggle for a run that produced nothing', () => {
      render(<AssetPipelinesTab executions={[exec('plain', 'succeeded')]} assetId="ast-1" />);
      expect(screen.queryByTestId('produced-disclosure-toggle')).toBeNull();
    });
  });
});
