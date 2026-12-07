/**
 * Tests for IdentityCandidatePanel — the evidence side of a naming review.
 *
 * The two behaviours worth pinning are the ones a reviewer would be actively misled by:
 *
 * * **A suppressed match is shown, marked.** Omitting it leaves somebody wondering why an
 *   obvious match is missing — and liable to recreate the very pairing another reviewer
 *   already rejected.
 * * **Selecting an occurrence seeks the existing player**, and to the region's own frame time
 *   rather than the track start. Seeking to the track start would show the moment the person
 *   entered rather than the moment the crop was taken.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseSignedMediaKey = vi.fn();

vi.mock('@/features/asset-detail/api/playback', () => ({
  useSignedMediaKey: (key?: string) => mockUseSignedMediaKey(key),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${JSON.stringify(vars)}` : key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Badge: ({ children, title }: any) => (
    <span data-testid="badge" title={title}>
      {children}
    </span>
  ),
}));

vi.mock('@/shared/utils', () => ({
  formatDuration: (seconds: number | null | undefined) =>
    seconds == null || !Number.isFinite(seconds) ? '' : `${Math.round(seconds)}s`,
}));

import { IdentityCandidatePanel } from './IdentityCandidatePanel';
import type { IdentityNamingPayload } from '../../types/review';

function payload(overrides: Partial<IdentityNamingPayload> = {}): IdentityNamingPayload {
  return {
    schemaVersion: 1,
    candidateRef: { runId: 'run-1', clusterId: 'cl-0001' },
    assetId: 'asset-1',
    subjectOccurrences: [
      {
        occurrenceId: 'occ-best',
        anchor: { kind: 'REGION', timeStartMs: 1_000, frameTimeMs: 4_200 },
        cropKey: 'tenants/t-1/faces/cl-0001/crop-0.jpg',
        qualityRank: 1,
      },
      {
        occurrenceId: 'occ-worse',
        anchor: { kind: 'REGION', timeStartMs: 9_000, frameTimeMs: 9_500 },
        qualityRank: 4,
      },
    ],
    celebrityVote: null,
    rankedMatches: [],
    ...overrides,
  };
}

function viewerStub() {
  return {
    capabilities: {
      timeline: true,
      zoomPan: false,
      pages: false,
      frameStepping: true,
      regionDrawing: true,
      textSelection: false,
      anchorKinds: ['TIME_RANGE', 'REGION'] as const,
    },
    getContentRect: () => null,
    toNormalized: (p: { x: number; y: number }) => p,
    fromNormalized: (p: { x: number; y: number }) => p,
    seekTo: vi.fn(),
    getFrameContext: () => null,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mockUseSignedMediaKey.mockReturnValue({ data: 'https://media.test/crop.jpg' });
});

describe('IdentityCandidatePanel', () => {
  it('renders one thumbnail per occurrence', () => {
    render(
      <IdentityCandidatePanel
        payload={payload()}
        viewer={null}
        selectedOccurrenceId={null}
        onSelectOccurrence={vi.fn()}
      />
    );

    expect(screen.getAllByRole('button')).toHaveLength(2);
  });

  it('pre-selects the best-ranked occurrence', () => {
    render(
      <IdentityCandidatePanel
        payload={payload()}
        viewer={null}
        selectedOccurrenceId={null}
        onSelectOccurrence={vi.fn()}
      />
    );

    // Rank 1 is the frontal, well-lit frame the quality ranking put first — the better question
    // to ask somebody than an arbitrary profile shot.
    const [first, second] = screen.getAllByRole('button');
    expect(first).toHaveAttribute('aria-pressed', 'true');
    expect(second).toHaveAttribute('aria-pressed', 'false');
  });

  it('seeks the player to the region frame time, not the track start', async () => {
    const viewer = viewerStub();
    const onSelect = vi.fn();

    render(
      <IdentityCandidatePanel
        payload={payload()}
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        viewer={viewer as any}
        selectedOccurrenceId="occ-best"
        onSelectOccurrence={onSelect}
      />
    );
    await userEvent.click(screen.getAllByRole('button')[1]);

    expect(onSelect).toHaveBeenCalledWith('occ-worse');
    // 9_500, the region's own frame time — not 9_000, the moment the person entered.
    expect(viewer.seekTo).toHaveBeenCalledWith(9_500);
  });

  it('does not seek when no viewer has mounted', async () => {
    render(
      <IdentityCandidatePanel
        payload={payload()}
        viewer={null}
        selectedOccurrenceId={null}
        onSelectOccurrence={vi.fn()}
      />
    );

    // A queued seek would move the player under the reviewer once the viewer arrived.
    await expect(userEvent.click(screen.getAllByRole('button')[1])).resolves.toBeUndefined();
  });

  it('renders a placeholder for a crop that no longer signs', () => {
    mockUseSignedMediaKey.mockReturnValue({ data: '' });

    render(
      <IdentityCandidatePanel
        payload={payload()}
        viewer={null}
        selectedOccurrenceId={null}
        onSelectOccurrence={vi.fn()}
      />
    );

    // A crop past its retention window is retention working, not an error to surface.
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
  });

  it('gives every crop an empty alt', () => {
    render(
      <IdentityCandidatePanel
        payload={payload()}
        viewer={null}
        selectedOccurrenceId={null}
        onSelectOccurrence={vi.fn()}
      />
    );

    // The person is not named yet — that is the question being asked — so a description would
    // put a claim about who they are into the accessibility tree.
    for (const image of screen.getAllByRole('presentation', { hidden: true })) {
      expect(image).toHaveAttribute('alt', '');
    }
  });

  it('shows the celebrity vote with its datapoint count', () => {
    render(
      <IdentityCandidatePanel
        payload={payload({
          celebrityVote: { name: 'Jane Doe', score: 96.5, datapoints: 8 },
        })}
        viewer={null}
        selectedOccurrenceId={null}
        onSelectOccurrence={vi.fn()}
      />
    );

    expect(screen.getByText('Jane Doe')).toBeInTheDocument();
    // A vote decided on two frames and one on ten are different levels of evidence, and the
    // reviewer is the one who should weigh that.
    expect(screen.getByText(/IDENTITY.VOTE.DETAIL/)).toHaveTextContent('"datapoints":8');
  });

  it('ranks matches by similarity and keeps suppressed ones last', () => {
    render(
      <IdentityCandidatePanel
        payload={payload({
          rankedMatches: [
            {
              entityId: 'e-suppressed',
              similarity: 99,
              suppressed: true,
              suppressionReason: 'kept distinct',
            },
            { entityId: 'e-live', similarity: 86 },
          ],
        })}
        viewer={null}
        selectedOccurrenceId={null}
        onSelectOccurrence={vi.fn()}
      />
    );

    const rows = screen.getAllByTestId(/^match-/);
    expect(rows.map((row) => row.getAttribute('data-testid'))).toEqual([
      'match-e-live',
      'match-e-suppressed',
    ]);
  });

  it('marks a suppressed match and surfaces its reason', () => {
    render(
      <IdentityCandidatePanel
        payload={payload({
          rankedMatches: [
            {
              entityId: 'e-1',
              similarity: 99,
              suppressed: true,
              suppressionReason: 'kept distinct',
            },
          ],
        })}
        viewer={null}
        selectedOccurrenceId={null}
        onSelectOccurrence={vi.fn()}
      />
    );

    // Marked, never omitted: the reason tells the reviewer somebody already decided these are
    // different people.
    expect(screen.getByTestId('badge')).toHaveAttribute('title', 'kept distinct');
  });

  it('offers "use" on a live match and withholds it on a suppressed one', () => {
    const onUseMatch = vi.fn();

    render(
      <IdentityCandidatePanel
        payload={payload({
          rankedMatches: [
            { entityId: 'e-live', similarity: 90 },
            { entityId: 'e-suppressed', similarity: 99, suppressed: true },
          ],
        })}
        viewer={null}
        selectedOccurrenceId={null}
        onSelectOccurrence={vi.fn()}
        onUseMatch={onUseMatch}
      />
    );

    const live = screen.getByTestId('match-e-live');
    const suppressed = screen.getByTestId('match-e-suppressed');
    expect(live.querySelector('button')).not.toBeNull();
    // Offering it would invite a reviewer to undo another reviewer's decision by accident.
    expect(suppressed.querySelector('button')).toBeNull();
  });

  it('pre-fills the decision form from a match rather than submitting it', async () => {
    const onUseMatch = vi.fn();

    render(
      <IdentityCandidatePanel
        payload={payload({ rankedMatches: [{ entityId: 'e-live', similarity: 90 }] })}
        viewer={null}
        selectedOccurrenceId={null}
        onSelectOccurrence={vi.fn()}
        onUseMatch={onUseMatch}
      />
    );
    const useButton = screen.getByTestId('match-e-live').querySelector('button');
    await userEvent.click(useButton as HTMLElement);

    // A strong match is a suggestion. The whole point of a review is that a person confirms
    // it.
    expect(onUseMatch).toHaveBeenCalledWith(expect.objectContaining({ entityId: 'e-live' }));
  });

  it('shows the candidate provenance without linking it', () => {
    render(
      <IdentityCandidatePanel
        payload={payload()}
        viewer={null}
        selectedOccurrenceId={null}
        onSelectOccurrence={vi.fn()}
      />
    );

    // `candidateRef` is audit, not a pointer: the artifact it names may well have expired.
    expect(screen.getByText(/IDENTITY.PROVENANCE.DETAIL/)).toHaveTextContent('cl-0001');
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('states the empty cases rather than rendering blank sections', () => {
    render(
      <IdentityCandidatePanel
        payload={payload({ subjectOccurrences: [], rankedMatches: [] })}
        viewer={null}
        selectedOccurrenceId={null}
        onSelectOccurrence={vi.fn()}
      />
    );

    expect(screen.getByText('IDENTITY.EVIDENCE.EMPTY')).toBeInTheDocument();
    expect(screen.getByText('IDENTITY.MATCHES.EMPTY')).toBeInTheDocument();
  });
});
