/**
 * LegacyEntityDetail — behaviour-preservation pins for the extraction move.
 *
 * The extraction out of `routes/_layout/metadata/entities.$entityId.tsx` was a
 * MOVE, not a refactor: same hooks in the same order, same early returns, same
 * JSX, same i18n keys. The only intentional change is that `entityId` arrives as
 * a prop so the renderer can mount this screen as the Generic Fallback View.
 *
 * These tests assert the regions and labels the route used to render, so a later
 * "tidy-up" that quietly drops one shows up here.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseEntity = vi.fn();
const mockUseAsset = vi.fn();
const mockUseEntityRelationships = vi.fn();
const mockUseRelationshipTypes = vi.fn();
const mockCan = vi.fn();

vi.mock('../../api', () => ({
  useEntity: (id: string | null | undefined) => mockUseEntity(id),
  useDeleteEntity: () => ({ mutate: vi.fn(), isPending: false }),
  useEntityRelationships: (id: string) => mockUseEntityRelationships(id),
  useDeleteRelationship: () => ({ mutate: vi.fn(), isPending: false }),
  useSetPrimaryAsset: () => ({ mutate: vi.fn(), isPending: false }),
  useRelationshipTypes: () => mockUseRelationshipTypes(),
  // The identity surfaces this screen also renders (AppearancesSection /
  // FaceProfileSection). Stubbed as "no data, not loading" so they render their own
  // empty state and this file keeps testing the REGIONS rather than face analysis —
  // each has its own test. A deployment without face analysis sees exactly this.
  useEntityRollups: () => ({ data: undefined, isLoading: false, isError: false }),
  useEntityFaces: () => ({ data: undefined, isLoading: false, isError: false }),
  useEntityEvidence: () => ({ data: undefined, isLoading: false, isError: false }),
  // VoiceSection: no tenant voiceprint setting read, so the section renders nothing.
  useVoiceprintSettings: () => ({ data: undefined, isLoading: false, isError: false }),
  useRemoveVoiceEvidence: () => ({ mutate: vi.fn(), isPending: false }),
  usePersonVoices: () => ({ data: undefined, isLoading: false, isError: false }),
  useUnbindVoice: () => ({ mutate: vi.fn(), isPending: false }),
  useFaceCollection: () => ({ data: undefined, isLoading: false, isError: false }),
  // FaceProfileSection's sources, recurring faces and "Seen in".
  useFaceAppearances: () => ({ data: undefined, isLoading: false, isError: false }),
  useRemoveFaceEvidence: () => ({ mutate: vi.fn(), isPending: false }),
  useSignedMediaKey: () => ({ data: undefined, isLoading: false, isError: false }),
}));

// The relationship read moved to its own module when it became cursor-complete
// (`useCursorPages` walks every page), so it is mocked here alongside `../../api`.
// `mockUseEntityRelationships` still feeds it, keeping every fixture below intact.
vi.mock('../../api/relationshipPages', () => ({
  useAllEntityRelationships: (id: string) => {
    const { data = [], isLoading = false } = mockUseEntityRelationships(id) ?? {};
    return {
      rows: data,
      isLoading,
      isFetchingNextPage: false,
      isError: false,
      hasMore: false,
      truncated: false,
      pageCount: 1,
      refetch: vi.fn(),
    };
  },
  useEntityNameMap: () => ({ names: new Map(), isLoading: false, truncated: false }),
}));

vi.mock('@/features/asset-detail/api/queries', () => ({
  useAsset: (id: string) => mockUseAsset(id),
}));

vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: mockCan }),
  useEntityFacePermissions: () => ({ canRead: true }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => (
    <a href={to}>{children}</a>
  ),
  useNavigate: () => vi.fn(),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  // Forwards the test id: the Provenance & activity control is found by it, here and
  // by `restorePanelFocus` in the app.
  Button: ({
    children,
    onPress,
    'data-testid': testId,
  }: {
    children: React.ReactNode;
    onPress?: () => void;
    'data-testid'?: string;
  }) => (
    <button onClick={onPress} data-testid={testId}>
      {children}
    </button>
  ),
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock('@/shared/components/feedback', () => ({
  confirm: vi.fn().mockResolvedValue(false),
}));

vi.mock('../useTrashedToast', () => ({ useTrashedToast: () => vi.fn() }));
vi.mock('../EntityMetadataSection', () => ({
  EntityMetadataSection: ({ entityId }: { entityId: string }) => (
    <div data-testid="metadata-section">{entityId}</div>
  ),
}));

vi.mock('../CreateEntityDialog', () => ({
  CreateEntityDialog: () => <div data-testid="edit-dialog" />,
}));

vi.mock('../LinkRelationshipDialog', () => ({
  LinkRelationshipDialog: () => <div data-testid="link-dialog" />,
}));

/*
  The graph panel is stubbed like the other sibling sections, and for the same reason:
  this file asserts which REGIONS the page renders, and the panel has its own test file
  for what it does. It became load-bearing here when the panel started rendering shown
  rather than collapsed — its depth control reaches for `SegmentedGroup`, which this
  file's wholesale `primitives` mock does not carry.
*/
vi.mock('../EntityGraphPanel', () => ({
  EntityGraphPanel: ({ entityId }: { entityId: string }) => (
    <div data-testid="entity-graph-panel">{entityId}</div>
  ),
}));

import { LegacyEntityDetail } from '../LegacyEntityDetail';

const ENTITY = {
  id: 'ent-1',
  entityTypeId: 'person',
  name: 'Ada Lovelace',
  aliases: ['A. Lovelace'],
  externalIds: { imdb: 'nm0000001' },
  metadata: { nickname: 'Ada' },
  status: 'active' as const,
  confidence: 0.9,
  origin: 'manual' as const,
  assetCount: 4,
  relationshipCount: 2,
  createdAt: '',
  createdBy: '',
  updatedAt: '',
  updatedBy: '',
};

beforeEach(() => {
  vi.clearAllMocks();
  mockCan.mockReturnValue(true);
  mockUseAsset.mockReturnValue({ data: undefined });
  mockUseEntityRelationships.mockReturnValue({ data: [], isLoading: false });
  mockUseRelationshipTypes.mockReturnValue({ data: [] });
});

describe('LegacyEntityDetail', () => {
  it('renders the loading state while the entity read is in flight', () => {
    mockUseEntity.mockReturnValue({ data: undefined, isLoading: true, isError: false });
    render(<LegacyEntityDetail entityId="ent-1" />);
    expect(screen.getByText('LOADING')).toBeInTheDocument();
  });

  it('renders the not-found state on an errored read', () => {
    mockUseEntity.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    render(<LegacyEntityDetail entityId="ent-1" />);
    expect(screen.getByText('DETAIL.NOT_FOUND')).toBeInTheDocument();
    expect(screen.getByText('DETAIL.NOT_FOUND_DESC')).toBeInTheDocument();
    expect(screen.getByText('DETAIL.BACK_TO_ENTITIES')).toBeInTheDocument();
  });

  it('renders every region the route rendered, with the same i18n keys', () => {
    mockUseEntity.mockImplementation((id: string | null) =>
      id === 'ent-1'
        ? { data: ENTITY, isLoading: false, isError: false }
        : { data: undefined, isLoading: false, isError: false }
    );
    render(<LegacyEntityDetail entityId="ent-1" />);

    // Header + breadcrumb. The name appears twice now — the current crumb and the
    // heading — so this asserts the heading specifically rather than uniqueness.
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Ada Lovelace');
    expect(screen.getByRole('navigation', { name: 'DETAIL.BREADCRUMB' })).toBeInTheDocument();
    expect(screen.getByText('TITLE')).toBeInTheDocument();
    // The lone back link was replaced by the trail.
    expect(screen.queryByText('DETAIL.BACK_TO_ENTITIES')).not.toBeInTheDocument();

    // Type and status moved OUT of the field grid into the identity band, so they
    // are values without a `dt` label now. The information is still on the page —
    // that is what this asserts — but `DETAIL.TYPE` / `DETAIL.STATUS` are
    // deliberately no longer rendered as labels.
    // `person` now appears twice as well — the breadcrumb crumb and the identity
    // badge — so assert presence, not uniqueness.
    expect(screen.getAllByText('person').length).toBeGreaterThan(0);
    expect(screen.queryByText('DETAIL.TYPE')).not.toBeInTheDocument();
    expect(screen.queryByText('DETAIL.STATUS')).not.toBeInTheDocument();

    // Says why the layout is generic — the fallback's own explanation.
    expect(screen.getByText('DETAIL.GENERIC.NOTICE')).toBeInTheDocument();

    // The remaining Field cells (origin + confidence conditional, both present here)
    for (const label of [
      'DETAIL.ASSET_COUNT',
      'DETAIL.RELATIONSHIP_COUNT',
      'DETAIL.ORIGIN',
      'DETAIL.CONFIDENCE',
    ]) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }
    expect(screen.getByText('4')).toBeInTheDocument();
    expect(screen.getByText('2')).toBeInTheDocument();

    // Aliases / external ids / loose metadata / namespace metadata / relationships
    expect(screen.getByText('DETAIL.ALSO_KNOWN_AS')).toBeInTheDocument();
    expect(screen.getByText('A. Lovelace')).toBeInTheDocument();
    expect(screen.getByText('DETAIL.EXTERNAL_IDS')).toBeInTheDocument();
    expect(screen.getByText('imdb: nm0000001')).toBeInTheDocument();
    expect(screen.getByText('DETAIL.OTHER_METADATA')).toBeInTheDocument();
    expect(screen.getByText('nickname: Ada')).toBeInTheDocument();
    expect(screen.getByTestId('metadata-section')).toHaveTextContent('ent-1');
    expect(screen.getByText('RELATIONSHIPS.TITLE')).toBeInTheDocument();
    expect(screen.getByText('RELATIONSHIPS.EMPTY')).toBeInTheDocument();

    // The graph sits UNDER the relationships and is part of the page, not a launch
    // target — so its absence is a missing region, which is what this asserts.
    expect(screen.getByTestId('entity-graph-panel')).toHaveTextContent('ent-1');
  });

  it('omits the conditional regions when the entity has no aliases/ids/metadata', () => {
    mockUseEntity.mockReturnValue({
      data: { ...ENTITY, aliases: [], externalIds: {}, metadata: {}, origin: undefined },
      isLoading: false,
      isError: false,
    });
    render(<LegacyEntityDetail entityId="ent-1" />);
    expect(screen.queryByText('DETAIL.ALSO_KNOWN_AS')).not.toBeInTheDocument();
    expect(screen.queryByText('DETAIL.EXTERNAL_IDS')).not.toBeInTheDocument();
    expect(screen.queryByText('DETAIL.OTHER_METADATA')).not.toBeInTheDocument();
    expect(screen.queryByText('DETAIL.ORIGIN')).not.toBeInTheDocument();
  });

  it('shows web sources in their own section, not under Other metadata', () => {
    mockUseEntity.mockReturnValue({
      data: {
        ...ENTITY,
        metadata: {
          nickname: 'Ada',
          webSources: [{ url: 'https://example.com/profile', title: 'Example News profile' }],
          webSearchedAt: '2026-11-15T08:00:00Z',
          webClassification: 'person',
          webConfidence: 0.9,
        },
      },
      isLoading: false,
      isError: false,
    });
    render(<LegacyEntityDetail entityId="ent-1" />);
    const sources = screen.getByTestId('entity-detail-web-sources');
    expect(sources).toHaveTextContent('DETAIL.WEB_SOURCES.TITLE');
    expect(screen.getByRole('link', { name: 'DETAIL.WEB_SOURCES.OPEN' })).toHaveAttribute(
      'href',
      'https://example.com/profile'
    );
    expect(screen.getByText('nickname: Ada')).toBeInTheDocument();
    for (const key of ['webSources', 'webSearchedAt', 'webClassification', 'webConfidence']) {
      expect(screen.queryByText(new RegExp(`^${key}:`))).not.toBeInTheDocument();
    }
  });

  it('hides the edit/delete/link affordances without permission', () => {
    mockCan.mockReturnValue(false);
    mockUseEntity.mockReturnValue({ data: ENTITY, isLoading: false, isError: false });
    render(<LegacyEntityDetail entityId="ent-1" />);
    expect(screen.queryByText('common:ACTIONS.EDIT')).not.toBeInTheDocument();
    expect(screen.queryByText('common:ACTIONS.DELETE')).not.toBeInTheDocument();
    expect(screen.queryByText('RELATIONSHIPS.ADD')).not.toBeInTheDocument();
  });

  /** The prop IS the change: the route no longer owns the id. */
  it('offers Provenance & activity when the route can open it, to a reader with no write grant', async () => {
    mockCan.mockReturnValue(false);
    mockUseEntity.mockReturnValue({ data: ENTITY, isLoading: false, isError: false });
    const onOpenActivity = vi.fn();
    render(<LegacyEntityDetail entityId="ent-1" onOpenActivity={onOpenActivity} />);

    // The id the designed pages use, so closing the panel can hand focus back here.
    const control = screen.getByTestId('header-action-activity');
    expect(control).toHaveTextContent('VIEW_RENDERER.PROVENANCE_AND_ACTIVITY');
    await userEvent.click(control);
    expect(onOpenActivity).toHaveBeenCalledTimes(1);
  });

  it('draws no Provenance & activity control when nothing can open the panel', () => {
    mockUseEntity.mockReturnValue({ data: ENTITY, isLoading: false, isError: false });
    render(<LegacyEntityDetail entityId="ent-1" />);
    expect(screen.queryByTestId('header-action-activity')).not.toBeInTheDocument();
  });

  it('takes the entity id from its prop, not from route params', () => {
    mockUseEntity.mockReturnValue({ data: ENTITY, isLoading: false, isError: false });
    render(<LegacyEntityDetail entityId="ent-other" />);
    expect(mockUseEntity).toHaveBeenCalledWith('ent-other');
    expect(mockUseEntityRelationships).toHaveBeenCalledWith('ent-other');
  });
});
