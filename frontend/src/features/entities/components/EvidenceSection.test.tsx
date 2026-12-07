/**
 * Tests for EvidenceSection — the generic evidence bindings on an identity.
 *
 * A governance surface, so the tests are about provenance and about when the panel
 * appears at all:
 *
 * * **Every row states what authorised it** — a review id or a policy ref, the same
 *   contract stored faces carry, and a binding with neither is surfaced as unknown
 *   rather than blanked.
 * * **Rendering is modality-generic.** A voice binding renders from its pointer's own
 *   fields with no frontend change — the deal the reserved vocabulary bought — so the
 *   test drives an unknown-to-the-frontend modality through the same path.
 * * **No bindings means NO panel.** The face summary already has its own panel; an
 *   empty list here would be noise on every person in every deployment.
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseEntityEvidence = vi.fn();
const mockUseAsset = vi.fn();

vi.mock('../api', () => ({
  useEntityEvidence: () => mockUseEntityEvidence(),
}));

vi.mock('@/features/asset-detail/api/queries', () => ({
  useAsset: (assetId: string) => mockUseAsset(assetId),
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
  Badge: ({ children }: any) => <span data-testid="badge">{children}</span>,
}));

vi.mock('@/shared/utils', () => ({
  formatDateTime: (value: string) => value,
}));

import { EvidenceSection } from './EvidenceSection';

function binding(overrides: Record<string, unknown> = {}) {
  return {
    modality: 'celebrity',
    evidenceKey: 'aws-rekognition/1JANE',
    pointer: { provider: 'aws-rekognition', celebrity_id: '1JANE' },
    status: 'active',
    attachedAt: '2026-09-07T00:00:00Z',
    sourceAssetId: 'asset-1',
    authorizedBy: { reviewId: 'rev-1' },
    ...overrides,
  };
}

function evidence(items: unknown[]) {
  return {
    data: { entityId: 'e-1', items, faceCount: 0, faceCollectionId: '' },
    isLoading: false,
    isError: false,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mockUseAsset.mockReturnValue({ data: { name: 'Evening Bulletin' } });
});

describe('EvidenceSection', () => {
  it('renders a binding with its pointer fields and review authorization', () => {
    mockUseEntityEvidence.mockReturnValue(evidence([binding()]));
    render(<EvidenceSection entityId="e-1" />);

    expect(screen.getByText('EVIDENCE.TITLE')).toBeInTheDocument();
    expect(screen.getByText('celebrity')).toBeInTheDocument();
    expect(screen.getByText('1JANE')).toBeInTheDocument();
    expect(screen.getByText('aws-rekognition')).toBeInTheDocument();
    expect(screen.getByText('EVIDENCE.AUTHORIZED_BY_REVIEW {"value":"rev-1"}')).toBeInTheDocument();
  });

  it('states a policy authorization when a machine bound it', () => {
    mockUseEntityEvidence.mockReturnValue(
      evidence([binding({ authorizedBy: { policyRef: 'policy/unattended-1' } })])
    );
    render(<EvidenceSection entityId="e-1" />);
    expect(
      screen.getByText('EVIDENCE.AUTHORIZED_BY_POLICY {"value":"policy/unattended-1"}')
    ).toBeInTheDocument();
  });

  it('surfaces a binding with no recorded authorization instead of blanking it', () => {
    mockUseEntityEvidence.mockReturnValue(evidence([binding({ authorizedBy: {} })]));
    render(<EvidenceSection entityId="e-1" />);
    expect(screen.getByText('EVIDENCE.AUTHORIZED_BY_UNKNOWN')).toBeInTheDocument();
  });

  it('renders an unfamiliar modality generically from its pointer fields', () => {
    mockUseEntityEvidence.mockReturnValue(
      evidence([
        binding({
          modality: 'voice',
          evidenceKey: 'idx-1/vec-9',
          pointer: { vector_index_id: 'idx-1', vector_key: 'vec-9' },
        }),
      ])
    );
    render(<EvidenceSection entityId="e-1" />);
    expect(screen.getByText('voice')).toBeInTheDocument();
    expect(screen.getByText('idx-1')).toBeInTheDocument();
    expect(screen.getByText('vec-9')).toBeInTheDocument();
  });

  it('marks a deactivated binding', () => {
    mockUseEntityEvidence.mockReturnValue(evidence([binding({ status: 'deactivated' })]));
    render(<EvidenceSection entityId="e-1" />);
    expect(screen.getByText('EVIDENCE.DEACTIVATED')).toBeInTheDocument();
  });

  it('renders nothing when the identity holds no generic bindings', () => {
    mockUseEntityEvidence.mockReturnValue(evidence([]));
    const { container } = render(<EvidenceSection entityId="e-1" />);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing when the read fails', () => {
    mockUseEntityEvidence.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    const { container } = render(<EvidenceSection entityId="e-1" />);
    expect(container).toBeEmptyDOMElement();
  });

  it('names the source asset when it resolves', () => {
    mockUseEntityEvidence.mockReturnValue(evidence([binding()]));
    render(<EvidenceSection entityId="e-1" />);
    expect(screen.getByText('EVIDENCE.SEEN_IN {"asset":"Evening Bulletin"}')).toBeInTheDocument();
  });
});
