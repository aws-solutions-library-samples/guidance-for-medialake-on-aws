/**
 * Tests for FaceProfileSection — the stored face templates on an identity.
 *
 * This panel is a governance surface, so the tests are mostly about provenance and about
 * when the panel appears at all:
 *
 * * **Every row states what authorised it** — a review id (a person decided) or a policy
 *   ref (an unattended run did). That is required on every stored biometric, and an
 *   attachment with neither is the one case worth noticing rather than blanking.
 * * **The panel survives enrollment being turned off.** That flag stops new vectors being
 *   stored; it does not delete what is already there, and that set is exactly what an
 *   erasure has to clear. Hiding it would hide the thing an operator turning the flag off
 *   most needs to see.
 * * **The crop is optional.** A crop whose retention window has passed is the system
 *   working, not an error.
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseEntityFaces = vi.fn();
const mockUseFaceCollection = vi.fn();
const mockUseSignedMediaKey = vi.fn();
const mockUseAsset = vi.fn();
const mockUseFaceAppearances = vi.fn();
const mockRemove = vi.fn();
const mockConfirm = vi.fn();
const mockCan = vi.fn();

vi.mock('../api', () => ({
  useEntityFaces: () => mockUseEntityFaces(),
  useFaceCollection: () => mockUseFaceCollection(),
  useFaceAppearances: () => mockUseFaceAppearances(),
  useRemoveFaceEvidence: () => ({ mutate: mockRemove, isPending: false }),
}));

const mockCanReadFaces = vi.fn(() => true);

vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: mockCan }),
  useEntityFacePermissions: () => ({ canRead: mockCanReadFaces() }),
}));

vi.mock('@/shared/components/feedback', () => ({
  confirm: (options: unknown) => mockConfirm(options),
}));

vi.mock('@/features/asset-detail/api/playback', () => ({
  useSignedMediaKey: (key?: string) => mockUseSignedMediaKey(key),
}));

vi.mock('@/features/asset-detail/api/queries', () => ({
  useAsset: (assetId: string) => mockUseAsset(assetId),
}));

vi.mock('@tanstack/react-router', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Link: ({ children, params }: any) => <a href={`/assets/${params?.assetId}`}>{children}</a>,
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
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Button: ({ children, onPress, isDisabled }: any) => (
    <button type="button" onClick={onPress} disabled={isDisabled}>
      {children}
    </button>
  ),
  toast: { success: vi.fn(), error: vi.fn() },
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Meter: ({ label, value, maxValue }: any) => (
    <div data-testid="meter" data-value={value} data-max={maxValue}>
      {label}
    </div>
  ),
}));

vi.mock('@/shared/utils', () => ({
  formatDateTime: (value: string) => value,
  formatDuration: (seconds: number | null | undefined) =>
    seconds == null || !Number.isFinite(seconds) ? '' : `${Math.round(seconds)}s`,
}));

import { FaceProfileSection } from './FaceProfileSection';

function face(overrides: Record<string, unknown> = {}) {
  return {
    faceId: 'face-1',
    collectionId: 'mlake-dev-t-tenant-1-abc',
    faceModelVersion: '7.0',
    status: 'active',
    indexedAt: '2026-01-01T00:00:00Z',
    sourceAssetId: 'asset-1',
    frameTimeMs: 41_200,
    cropKey: 'tenants/tenant-1/faces/e-1/crop-0.jpg',
    authorizedBy: { reviewId: 'rev-1' },
    ...overrides,
  };
}

function faces(items: Array<Record<string, unknown>>, faceCount = items.length) {
  return {
    data: { entityId: 'e-1', faceCount, items },
    isLoading: false,
    isError: false,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mockUseSignedMediaKey.mockReturnValue({ data: 'https://media.test/crop.jpg' });
  mockUseAsset.mockReturnValue({ data: { name: 'Evening News' } });
  mockUseFaceCollection.mockReturnValue({ data: { enrollmentEnabled: true } });
  mockUseFaceAppearances.mockReturnValue({ data: undefined, isSuccess: false });
  mockCan.mockReturnValue(true);
  mockCanReadFaces.mockReturnValue(true);
  mockConfirm.mockResolvedValue(true);
});

describe('FaceProfileSection', () => {
  it('draws nothing and starts no read without entities.faces:read (the built-in Viewer)', () => {
    mockCanReadFaces.mockReturnValue(false);
    mockUseEntityFaces.mockReturnValue(faces([face()]));

    const { container } = render(<FaceProfileSection entityId="e-1" />);

    expect(container).toBeEmptyDOMElement();
    // None of the panel's reads is made, so the console never logs a refused request.
    expect(mockUseEntityFaces).not.toHaveBeenCalled();
    expect(mockUseFaceCollection).not.toHaveBeenCalled();
    expect(mockUseFaceAppearances).not.toHaveBeenCalled();
  });

  it('names the review that authorised a human-decided attachment', () => {
    mockUseEntityFaces.mockReturnValue(faces([face()]));

    render(<FaceProfileSection entityId="e-1" />);

    expect(screen.getByText(/FACES.AUTHORIZED_BY_REVIEW/)).toHaveTextContent('rev-1');
  });

  it('names the policy that authorised an unattended attachment', () => {
    mockUseEntityFaces.mockReturnValue(
      faces([face({ authorizedBy: { policyRef: 'faces/unattended-resolve@v1' } })])
    );

    render(<FaceProfileSection entityId="e-1" />);

    expect(screen.getByText(/FACES.AUTHORIZED_BY_POLICY/)).toHaveTextContent(
      'faces/unattended-resolve@v1'
    );
  });

  it('says so when an attachment records no authority at all', () => {
    mockUseEntityFaces.mockReturnValue(faces([face({ authorizedBy: {} })]));

    render(<FaceProfileSection entityId="e-1" />);

    // Not supposed to be reachable — the repository requires one — which is exactly why it
    // is surfaced instead of rendering as a blank line.
    expect(screen.getByText('FACES.AUTHORIZED_BY_UNKNOWN')).toBeInTheDocument();
  });

  it('renders the crop when it signs, and a placeholder when it does not', () => {
    mockUseEntityFaces.mockReturnValue(faces([face()]));
    const { rerender } = render(<FaceProfileSection entityId="e-1" />);
    expect(screen.getByRole('presentation', { hidden: true })).toBeInTheDocument();

    mockUseSignedMediaKey.mockReturnValue({ data: '' });
    rerender(<FaceProfileSection entityId="e-1" />);

    // A crop past its retention window is retention working, not an error to shout about.
    expect(screen.queryByRole('presentation', { hidden: true })).not.toBeInTheDocument();
  });

  it('gives the crop an empty alt rather than describing the face', () => {
    mockUseEntityFaces.mockReturnValue(faces([face()]));

    render(<FaceProfileSection entityId="e-1" />);

    // The person may not be named yet. Inventing a description would put a claim about
    // who they are into the accessibility tree.
    const image = screen.getByRole('presentation', { hidden: true });
    expect(image).toHaveAttribute('alt', '');
  });

  it('links the crop back to the asset and moment it came from', () => {
    mockUseEntityFaces.mockReturnValue(faces([face({ frameTimeMs: 41_200 })]));

    render(<FaceProfileSection entityId="e-1" />);

    expect(screen.getByRole('link', { name: 'Evening News' })).toHaveAttribute(
      'href',
      '/assets/asset-1'
    );
    expect(screen.getByText('41s')).toBeInTheDocument();
  });

  it('shows no face-capacity meter — there is no per-identity limit', () => {
    mockUseEntityFaces.mockReturnValue(faces([face()], 4));

    render(<FaceProfileSection entityId="e-1" />);

    expect(screen.queryByTestId('meter')).not.toBeInTheDocument();
    expect(screen.queryByText('FACES.CAPACITY')).not.toBeInTheDocument();
  });

  it('keeps showing stored faces after enrollment is switched off', () => {
    mockUseEntityFaces.mockReturnValue(faces([face()]));
    mockUseFaceCollection.mockReturnValue({ data: { enrollmentEnabled: false } });

    render(<FaceProfileSection entityId="e-1" />);

    expect(screen.getByText('FACES.ENROLLMENT_OFF')).toBeInTheDocument();
    // The set is exactly what an erasure has to clear, so it must stay visible.
    expect(screen.getByText(/FACES.AUTHORIZED_BY_REVIEW/)).toBeInTheDocument();
  });

  it('renders nothing when nothing is stored and nothing can be', () => {
    mockUseEntityFaces.mockReturnValue(faces([], 0));
    mockUseFaceCollection.mockReturnValue({ data: { enrollmentEnabled: false } });

    const { container } = render(<FaceProfileSection entityId="e-1" />);

    // No fact to show, and an empty panel on every person in a deployment that does not do
    // face matching is noise.
    expect(container).toBeEmptyDOMElement();
  });

  it('shows the empty state when nothing is stored but something could be', () => {
    mockUseEntityFaces.mockReturnValue(faces([], 0));
    mockUseFaceCollection.mockReturnValue({ data: { enrollmentEnabled: true } });

    render(<FaceProfileSection entityId="e-1" />);

    expect(screen.getByText('FACES.EMPTY')).toBeInTheDocument();
  });

  it('renders nothing when the face read fails', () => {
    mockUseEntityFaces.mockReturnValue({ data: undefined, isLoading: false, isError: true });

    const { container } = render(<FaceProfileSection entityId="e-1" />);

    expect(container).toBeEmptyDOMElement();
  });

  it('still renders when the collection lookup fails', () => {
    mockUseEntityFaces.mockReturnValue(faces([face()]));
    // `faces.enabled` off for the deployment makes this read raise while the face list
    // above still succeeds — so it must never gate the panel.
    mockUseFaceCollection.mockReturnValue({ data: undefined });

    render(<FaceProfileSection entityId="e-1" />);

    expect(screen.getByText(/FACES.AUTHORIZED_BY_REVIEW/)).toBeInTheDocument();
    expect(screen.queryByText('FACES.ENROLLMENT_OFF')).not.toBeInTheDocument();
  });

  it('flags a face that is no longer active', () => {
    mockUseEntityFaces.mockReturnValue(faces([face({ status: 'inactive' })]));

    render(<FaceProfileSection entityId="e-1" />);

    expect(screen.getByTestId('badge')).toHaveTextContent('inactive');
  });

  describe('home index (tenant-face-indexes Req 7.6)', () => {
    function homed(indexCount: number) {
      mockUseEntityFaces.mockReturnValue({
        ...faces([face()]),
        data: {
          ...faces([face()]).data,
          homeIndexSlug: 'cast',
          homeIndexDisplayName: 'Cast',
        },
      });
      mockUseFaceCollection.mockReturnValue({ data: { enrollmentEnabled: true, indexCount } });
    }

    it('names the home index when the tenant has more than one', () => {
      homed(2);

      render(<FaceProfileSection entityId="e-1" />);

      expect(screen.getByText(/FACES.HOME_INDEX/)).toHaveTextContent('Cast');
    });

    it('stays quiet in a single-index tenant — "default" is the only answer', () => {
      homed(1);

      render(<FaceProfileSection entityId="e-1" />);

      expect(screen.queryByText(/FACES.HOME_INDEX/)).not.toBeInTheDocument();
    });

    it('stays quiet when the identity has no home yet', () => {
      mockUseEntityFaces.mockReturnValue(faces([], 0));
      mockUseFaceCollection.mockReturnValue({ data: { enrollmentEnabled: true, indexCount: 3 } });

      render(<FaceProfileSection entityId="e-1" />);

      expect(screen.queryByText(/FACES.HOME_INDEX/)).not.toBeInTheDocument();
    });
  });

  describe('sources, recurring faces and where the face was seen', () => {
    function appearances(page: Record<string, unknown>, hasNextPage = false) {
      mockUseFaceAppearances.mockReturnValue({
        data: {
          pages: [
            {
              entityId: 'e-1',
              mode: 'persistent',
              clusters: [],
              faceSources: {},
              items: [],
              ...page,
            },
          ],
        },
        isSuccess: true,
        hasNextPage,
        isFetchingNextPage: false,
        fetchNextPage: vi.fn(),
      });
    }

    it('names where each stored face came from', () => {
      mockUseEntityFaces.mockReturnValue(faces([face()]));
      appearances({ faceSources: { 'face-1': 'card' } });

      render(<FaceProfileSection entityId="e-1" />);

      expect(screen.getByText('FACE_PROFILE.SOURCE.CARD')).toBeInTheDocument();
    });

    it('lists the recurring faces bound to the person with their number', () => {
      mockUseEntityFaces.mockReturnValue(faces([face()]));
      appearances({
        clusters: [{ globalFaceId: 'fc_12', number: 12, status: 'active', boundVia: 'voice' }],
      });

      render(<FaceProfileSection entityId="e-1" />);

      expect(screen.getByTestId('global-face-fc_12')).toHaveTextContent('"number":12');
      expect(screen.getByText('FACE_PROFILE.VIA_VOICE')).toBeInTheDocument();
    });

    it('lists where the face was seen, and says so when nowhere yet', () => {
      mockUseEntityFaces.mockReturnValue(faces([face()]));
      appearances({ items: [{ scopeAssetId: 'hour-1', via: 'registry', seenAt: 'now' }] });
      const { unmount } = render(<FaceProfileSection entityId="e-1" />);
      // The stored face links to its own source too; one link goes to the hour seen.
      const hrefs = screen
        .getAllByRole('link', { name: 'Evening News' })
        .map((link) => link.getAttribute('href'));
      expect(hrefs).toContain('/assets/hour-1');
      unmount();

      appearances({});
      render(<FaceProfileSection entityId="e-1" />);
      expect(screen.getByText('FACE_PROFILE.SEEN_IN_EMPTY')).toBeInTheDocument();
    });

    it('shows recurring faces even with no stored face and enrollment off', () => {
      mockUseEntityFaces.mockReturnValue(faces([]));
      mockUseFaceCollection.mockReturnValue({ data: { enrollmentEnabled: false } });
      appearances({
        clusters: [{ globalFaceId: 'fc_12', number: 12, status: 'active', boundVia: 'card' }],
      });

      render(<FaceProfileSection entityId="e-1" />);

      expect(screen.getByTestId('global-face-fc_12')).toBeInTheDocument();
      expect(
        screen.getByRole('button', { name: 'FACE_PROFILE.REMOVE_FACE_DATA' })
      ).toBeInTheDocument();
    });

    it('says when the tenant tracks faces within the hour only', () => {
      mockUseEntityFaces.mockReturnValue(faces([face()]));
      appearances({ mode: 'hour_only' });

      render(<FaceProfileSection entityId="e-1" />);

      expect(screen.getByText('FACE_PROFILE.MODE_HOUR_ONLY')).toBeInTheDocument();
    });

    it('removes face data only after the confirmation', async () => {
      mockUseEntityFaces.mockReturnValue(faces([face()]));
      appearances({});
      render(<FaceProfileSection entityId="e-1" />);

      screen.getByRole('button', { name: 'FACE_PROFILE.REMOVE_FACE_DATA' }).click();
      await vi.waitFor(() => expect(mockRemove).toHaveBeenCalledTimes(1));
      expect(mockConfirm).toHaveBeenCalledWith(
        expect.objectContaining({ title: 'FACE_PROFILE.REMOVE_FACE_DATA_CONFIRM_TITLE' })
      );
    });

    it('offers no removal without the right to update the person', () => {
      mockUseEntityFaces.mockReturnValue(faces([face()]));
      mockCan.mockReturnValue(false);
      appearances({});

      render(<FaceProfileSection entityId="e-1" />);

      expect(
        screen.queryByRole('button', { name: 'FACE_PROFILE.REMOVE_FACE_DATA' })
      ).not.toBeInTheDocument();
    });
  });
});
