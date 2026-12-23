/**
 * The identity rail and the identity record's new home.
 *
 * The stored faces, voice, appearances and evidence bindings are persona-identity surfaces
 * that sit outside the component catalog, so a view definition cannot remove them. They used
 * to be pinned on the page (rail column, or after the content when stacked); they are now the
 * Identity tab of the Provenance & activity panel, and the page keeps ONE compact entry row
 * that opens it.
 *
 * ## What is pinned here
 *
 * - the rail draws no panel and issues no identity-panel read, however the entity is typed;
 * - the entry row exists for an identity and for nothing else, and asks the page to open the
 *   panel on the Identity tab;
 * - the panels' body (`IdentityGovernancePanels`) still renders every panel, in order, which
 *   is the regression guard for the defect class this file was written for: a panel mounted
 *   where the reader route does not render it silently loses a tenant's stored faces.
 *
 * `identityTab.test.tsx` pins the tab itself (gate, laziness, remembered tab).
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

// Whether the reader holds `entities.faces:read`. Flipped per test; the ability itself is
// covered in `@/authorization/__tests__/entityFaceSubject.test.tsx`.
const faceGrant = vi.hoisted(() => ({ canRead: true }));
vi.mock('@/authorization/hooks/useEntityFacePermissions', () => ({
  useEntityFacePermissions: () => ({ canRead: faceGrant.canRead }),
}));

const mockGet = vi.fn();

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));

// The media plane's signer. Real in production, stubbed here so the fallback's URL is a
// known value — what is under test is WHICH source the header picks, not how it is signed.
vi.mock('@/features/asset-detail/api/playback', () => ({
  useSignedMediaKey: (key?: string) => ({
    data: key ? `https://media.example/thumb/${key}` : undefined,
  }),
}));

/**
 * Only `Link`, and only because a stored face's row links to its source asset — a real
 * router context is a heavier fixture than the claim needs. The rest of the module is
 * passed through: the rail's identity content reaches for other router exports, and a
 * wholesale replacement would make this file fail for reasons that are not about faces.
 */
vi.mock('@tanstack/react-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@tanstack/react-router')>();
  return {
    ...actual,
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    Link: ({ children, params }: any) => <a href={`/assets/${params?.assetId}`}>{children}</a>,
  };
});

import { IdentityRail } from '../IdentityRail';
import { ViewSurfaceProvider } from '../ViewSurfaceContext';
import { IdentityGovernancePanels } from '../IdentityGovernancePanels';
import type { Entity } from '../../types';

const ENTITY_ID = 'ent-1';

const FACE = {
  faceId: 'face-1',
  sourceAssetId: 'asset-1',
  frameTimeMs: 4000,
  indexedAt: '2026-01-02T03:04:05Z',
  faceModelVersion: '7.0',
  cropKey: 'tenants/default/faces/candidates/face-1.jpg',
  status: 'active',
  authorizedBy: { policyRef: 'faces/unattended-resolve@v1' },
};

/**
 * Two indexes, because the home-index badge is deliberately suppressed in a
 * single-index tenant (Req 7.6) — `indexCount` is what makes naming the index
 * meaningful, so a fixture with one index would hide the very thing this asserts.
 */
function answer(url: string) {
  if (url === `entities/${ENTITY_ID}/faces`) {
    return Promise.resolve({
      data: {
        items: [FACE],
        faceCount: 1,
        homeIndexSlug: 'cast',
        homeIndexDisplayName: 'Cast',
      },
    });
  }
  if (url === 'entities/face-collection') {
    return Promise.resolve({
      data: { enrollmentEnabled: true, indexCount: 2, faceModelVersion: '7.0' },
    });
  }
  if (url === `entities/${ENTITY_ID}/evidence`) {
    return Promise.resolve({ data: { items: [] } });
  }
  if (url === `entities/${ENTITY_ID}/rollups`) {
    return Promise.resolve({
      data: {
        entityId: ENTITY_ID,
        tenant: { totalMs: 9000, appearanceCount: 3 },
        assets: [
          {
            dimensionId: 'asset-1',
            dimensionType: 'asset',
            totalMs: 9000,
            appearanceCount: 3,
          },
        ],
      },
    });
  }
  // Anything else the rail's identity content reads (the type catalog, a signed crop,
  // the source asset) is not what this file is about, and an empty envelope keeps it
  // from throwing.
  return Promise.resolve({ data: {} });
}

function entity(entityTypeId: string, overrides: Partial<Entity> = {}): Entity {
  return {
    id: ENTITY_ID,
    name: 'Example Person',
    entityTypeId,
    status: 'active',
    // The three identity values a pipeline-minted identity actually carries, verified
    // against a live face-pipeline record: an unnamed recurring person, named by a
    // machine, still a draft.
    identityKind: 'unknown_recurring_identity',
    verificationState: 'machine_named',
    lifecycleState: 'draft',
    ...overrides,
  } as Entity;
}

function renderRail(
  entityTypeId: string,
  overrides: Partial<Entity> = {},
  openActivity?: (tab?: 'origin' | 'activity' | 'identity') => void
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const rail = (
    <IdentityRail
      sections={[]}
      entityId={ENTITY_ID}
      entity={entity(entityTypeId, overrides)}
      telemetry={{ entityId: ENTITY_ID, entityType: entityTypeId }}
      body={null}
    />
  );
  return render(
    <QueryClientProvider client={client}>
      {openActivity ? (
        <ViewSurfaceProvider
          openVersionHistory={() => {}}
          openAssetPicker={() => {}}
          openLinkRelationship={() => {}}
          launchWorkflow={() => {}}
          openGraph={() => {}}
          graphLaunch={{ launcherSection: false, available: false }}
          openActivity={openActivity}
        >
          {rail}
        </ViewSurfaceProvider>
      ) : (
        rail
      )}
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  faceGrant.canRead = true;
  mockGet.mockImplementation(answer);
});

describe('identity rail', () => {
  const IDENTITY_READS = ['evidence', 'rollups'] as const;

  it('draws no identity panel on a person page, and issues none of their reads', async () => {
    renderRail('person', {}, vi.fn());

    await waitFor(() =>
      expect(screen.getByTestId('entity-view-identity-rail')).toBeInTheDocument()
    );
    await screen.findByTestId('identity-panel-entry');
    expect(screen.queryByText('FACES.TITLE')).not.toBeInTheDocument();
    expect(screen.queryByText('ROLLUPS.TITLE')).not.toBeInTheDocument();
    expect(screen.queryByTestId('identity-biometrics')).not.toBeInTheDocument();
    for (const read of IDENTITY_READS) {
      expect(mockGet).not.toHaveBeenCalledWith(`entities/${ENTITY_ID}/${read}`);
    }
    expect(mockGet).not.toHaveBeenCalledWith('entities/face-collection');
  });

  it('draws one entry row that opens the panel on the Identity tab', async () => {
    const openActivity = vi.fn();
    const user = userEvent.setup();
    renderRail('person', {}, openActivity);

    const entry = await screen.findByTestId('identity-panel-entry');
    expect(screen.getAllByTestId('identity-panel-entry')).toHaveLength(1);
    expect(entry).toHaveTextContent('VIEW_RENDERER.IDENTITY_ENTRY');
    await user.click(entry);
    expect(openActivity).toHaveBeenCalledExactlyOnceWith('identity');
  });

  it('draws the entry for an identity of a custom type, which has no other home for its faces', async () => {
    renderRail('cast-member', {}, vi.fn());
    expect(await screen.findByTestId('identity-panel-entry')).toBeInTheDocument();
  });

  it('draws no entry for a type that is not an identity', async () => {
    renderRail('location', { identityKind: undefined }, vi.fn());

    await waitFor(() =>
      expect(screen.getByTestId('entity-view-identity-rail')).toBeInTheDocument()
    );
    expect(screen.queryByTestId('identity-panel-entry')).not.toBeInTheDocument();
    expect(mockGet).not.toHaveBeenCalledWith(`entities/${ENTITY_ID}/faces`);
  });

  it('draws no entry on a surface with no panel to open (the builder preview)', async () => {
    renderRail('person');

    await waitFor(() =>
      expect(screen.getByTestId('entity-view-identity-rail')).toBeInTheDocument()
    );
    expect(screen.queryByTestId('identity-panel-entry')).not.toBeInTheDocument();
  });

  /**
   * The identity triple is the OTHER half of what the designed page was missing, and it
   * goes in the header row rather than the panels — it answers "what is this thing",
   * and unlike the panels it costs no read.
   */
  it('renders the identity kind, verification and lifecycle badges in the rail header', async () => {
    renderRail('person');

    await waitFor(() => expect(screen.getByTestId('entity-view-rail-badges')).toBeInTheDocument());
    const badges = screen.getByTestId('entity-view-rail-badges');
    // Lifecycle is shown on the detail page even though the list hides it: "draft" on a
    // machine-named identity is a large part of why somebody opened the page.
    expect(badges.textContent).toContain('IDENTITY.KIND.UNKNOWN_RECURRING_IDENTITY');
    expect(badges.textContent).toContain('IDENTITY.VERIFICATION.MACHINE_NAMED');
    expect(badges.textContent).toContain('IDENTITY.LIFECYCLE.DRAFT');
  });

  it('renders no origin chip for an origin this build cannot label', async () => {
    // `system` IS labelled now; the guard is about the next unknown value. An open string
    // from the service must degrade to no chip rather than an empty one.
    renderRail('person', { origin: 'martian' as Entity['origin'] });

    await waitFor(() =>
      expect(screen.getByTestId('entity-view-identity-rail')).toBeInTheDocument()
    );
    expect(screen.queryByTestId('header-badge-origin')).not.toBeInTheDocument();
  });

  it('labels a pipeline-minted identity as system origin', async () => {
    renderRail('person', { origin: 'system' });

    await waitFor(() => expect(screen.getByTestId('header-badge-origin')).toBeInTheDocument());
    expect(screen.getByTestId('header-badge-origin')).toHaveTextContent(
      'VIEW_RENDERER.ORIGIN_SYSTEM'
    );
  });
});

/**
 * The panels' body, unit-rendered: every panel the Identity tab holds, in the order a reader
 * opening a person asks for them. The gate is `isIdentityEntity`, pinned in `identityTab.test`.
 */
describe('IdentityGovernancePanels', () => {
  function renderPanels() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <IdentityGovernancePanels entityId={ENTITY_ID} />
      </QueryClientProvider>
    );
  }

  it('renders appearances above faces, in one column', async () => {
    renderPanels();

    await waitFor(() => expect(screen.getByText('FACES.TITLE')).toBeInTheDocument());
    await waitFor(() => expect(screen.getByText('ROLLUPS.TITLE')).toBeInTheDocument());
    expect(mockGet).toHaveBeenCalledWith(`entities/${ENTITY_ID}/faces`);
    expect(mockGet).toHaveBeenCalledWith(`entities/${ENTITY_ID}/rollups`);
    expect(mockGet).toHaveBeenCalledWith(`entities/${ENTITY_ID}/evidence`);

    // Where is this person, then what is stored about them.
    const headings = screen.getAllByRole('heading', { level: 2 }).map((h) => h.textContent);
    expect(headings.indexOf('ROLLUPS.TITLE')).toBeLessThan(headings.indexOf('FACES.TITLE'));

    // One column: the panel is as narrow as 360px, so faces and voice no longer pair up.
    const body = screen.getByTestId('identity-biometrics');
    expect(body.className).not.toContain('grid-cols-2');
    expect(body.querySelector('.\\@container')).toBeNull();
  });

  it('makes no faces request and draws no faces panel without entities.faces:read', async () => {
    // The built-in Viewer: it reads the entity but not its stored face templates, and the
    // route would answer 403 (a console error on every person page).
    faceGrant.canRead = false;
    renderPanels();

    await waitFor(() => expect(screen.getByText('ROLLUPS.TITLE')).toBeInTheDocument());
    expect(screen.queryByText('FACES.TITLE')).not.toBeInTheDocument();
    expect(mockGet).not.toHaveBeenCalledWith(`entities/${ENTITY_ID}/faces`);
    expect(mockGet).not.toHaveBeenCalledWith(expect.stringContaining(`${ENTITY_ID}/faces/`));
    expect(mockGet).not.toHaveBeenCalledWith('entities/face-collection');
  });

  it('names the home face index, which is why a custom index is visible at all', async () => {
    renderPanels();

    // `FACES.HOME_INDEX:Cast` — the mocked `t` appends interpolated values, so this pins the
    // display NAME reaching the badge, not merely that a badge exists.
    await waitFor(() => expect(screen.getByText('FACES.HOME_INDEX:Cast')).toBeInTheDocument());
  });
});

/**
 * The stored-face fallback for the header's key art.
 *
 * An identity with a face crop on file rendered its MONOGRAM, because the art chain
 * (`header.thumbnailBinding` → `presentation.thumbnailField` → the entity's own `thumbnail`
 * → monogram) has no knowledge of faces. The system held a photograph of the person and
 * showed two initials instead.
 *
 * `data-key-art-state` on the `KeyArt` root is the assertion target because it names the
 * state the component resolved to, which is exactly the claim — not merely that some
 * `<img>` exists somewhere on the page.
 */
describe('key art falls back to a stored face', () => {
  const RAIL_ART = 'entity-view-rail-key-art';

  it('renders the face crop when the entity has no authored art', async () => {
    renderRail('person');

    await waitFor(() =>
      expect(screen.getByTestId(RAIL_ART)).toHaveAttribute('data-key-art-state', 'image')
    );
    const img = screen.getByTestId(RAIL_ART).querySelector('img');
    expect(img?.getAttribute('src')).toContain(FACE.cropKey);
  });

  it('keeps the monogram for a person with no stored face', async () => {
    mockGet.mockImplementation((url: string) =>
      url === `entities/${ENTITY_ID}/faces`
        ? Promise.resolve({ data: { items: [], faceCount: 0 } })
        : answer(url)
    );
    renderRail('person');

    await waitFor(() => expect(screen.getByTestId(RAIL_ART)).toBeInTheDocument());
    expect(screen.getByTestId(RAIL_ART)).toHaveAttribute('data-key-art-state', 'monogram');
  });

  it('never overrides art the view or the curator already resolved', async () => {
    // A fallback, not a source. `thumbnail` is left untouched by the face lookup precisely
    // so anything a human chose still wins here.
    renderRail('person', { thumbnail: 'https://media.example/authored.jpg' } as never);

    await waitFor(() =>
      expect(screen.getByTestId(RAIL_ART)).toHaveAttribute('data-key-art-state', 'image')
    );
    const img = screen.getByTestId(RAIL_ART).querySelector('img');
    expect(img?.getAttribute('src')).toBe('https://media.example/authored.jpg');
  });

  it('issues no face read for a non-person, so other types pay nothing', async () => {
    renderRail('location', { identityKind: undefined });

    await waitFor(() =>
      expect(screen.getByTestId('entity-view-identity-rail')).toBeInTheDocument()
    );
    expect(mockGet).not.toHaveBeenCalledWith(`entities/${ENTITY_ID}/faces`);
  });
});
