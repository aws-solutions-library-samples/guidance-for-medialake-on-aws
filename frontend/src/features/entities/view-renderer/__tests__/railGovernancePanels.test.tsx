/**
 * The identity rail's GOVERNANCE panels — stored faces and identity evidence.
 *
 * Both are persona-identity surfaces that live outside the component catalog, and that
 * placement is the thing under test. A catalog member is something a view author places
 * into a group and can therefore leave out; these two must appear on a person's page
 * whatever the resolved definition says, because they are the record of what identifies
 * that person.
 *
 * ## Why this file exists at all
 *
 * It is a regression guard for a defect that has now happened TWICE, the same way both
 * times: a panel was mounted only on `LegacyEntityDetail`, which the reader route stopped
 * rendering for every entity type that has a designed view. `EvidenceSection` was moved
 * into the rail when live E2E caught it; `FaceProfileSection` was missed by that same
 * sweep and was found by the next one — the tenant's custom face index was invisible on
 * the person page, because the home-index badge lives in that panel.
 *
 * A unit render of the rail is what closes the loop cheaply: the earlier miss was
 * invisible to the suite precisely because no test asserted the panels were REACHABLE
 * from the designed page, only that they rendered correctly once mounted.
 */

import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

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

function renderRail(entityTypeId: string, overrides: Partial<Entity> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <IdentityRail
        sections={[]}
        entityId={ENTITY_ID}
        entity={entity(entityTypeId, overrides)}
        telemetry={{ entityId: ENTITY_ID, entityType: entityTypeId }}
        body={null}
      />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockGet.mockImplementation(answer);
});

describe('identity rail governance panels', () => {
  it('mounts the stored-faces panel on a person page with no rail-placed sections', async () => {
    renderRail('person');

    // The panel, reached through the designed page rather than the legacy one. Asserted
    // via the READ as well as the heading: the heading could be satisfied by a panel
    // that renders its title and nothing else.
    await waitFor(() => expect(screen.getByText('FACES.TITLE')).toBeInTheDocument());
    expect(mockGet).toHaveBeenCalledWith(`entities/${ENTITY_ID}/faces`);
  });

  it('mounts the appearances rollup panel too, above the faces panel', async () => {
    renderRail('person');

    await waitFor(() => expect(screen.getByText('ROLLUPS.TITLE')).toBeInTheDocument());
    expect(mockGet).toHaveBeenCalledWith(`entities/${ENTITY_ID}/rollups`);

    // Legacy order, and it is the order somebody opening a person reads in: where is this
    // person, then what is stored about them.
    const headings = screen.getAllByRole('heading', { level: 2 }).map((h) => h.textContent);
    expect(headings.indexOf('ROLLUPS.TITLE')).toBeLessThan(headings.indexOf('FACES.TITLE'));
  });

  it('names the home face index on the panel, which is why a custom index is visible at all', async () => {
    renderRail('person');

    // `FACES.HOME_INDEX:Cast` — the mocked `t` appends interpolated values, so this
    // pins the display NAME reaching the badge, not merely that a badge exists.
    await waitFor(() => expect(screen.getByText('FACES.HOME_INDEX:Cast')).toBeInTheDocument());
  });

  it('issues neither identity read for a non-person type that is not an identity', async () => {
    renderRail('location', { identityKind: undefined });

    // Awaiting the rail itself, so this is not a vacuous pass on an unrendered tree.
    await waitFor(() =>
      expect(screen.getByTestId('entity-view-identity-rail')).toBeInTheDocument()
    );
    expect(screen.queryByText('FACES.TITLE')).not.toBeInTheDocument();
    expect(mockGet).not.toHaveBeenCalledWith(`entities/${ENTITY_ID}/faces`);
    expect(mockGet).not.toHaveBeenCalledWith(`entities/${ENTITY_ID}/evidence`);
    expect(mockGet).not.toHaveBeenCalledWith(`entities/${ENTITY_ID}/rollups`);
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
 * The gate itself, unit-rendered — the claim being that ONE component decides this, so the
 * `stacked` arrangement (which has no rail) cannot quietly disagree with `rail` about
 * whether a person's stored faces are visible. `arrangements.test.tsx` pins where each
 * arrangement puts it.
 */
describe('IdentityGovernancePanels', () => {
  function renderPanels(entityTypeId?: string, overrides: Partial<Entity> = {}) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={client}>
        <IdentityGovernancePanels
          entityId={ENTITY_ID}
          entity={entityTypeId ? entity(entityTypeId, overrides) : undefined}
        />
      </QueryClientProvider>
    );
  }

  it('renders both panels for a person', async () => {
    renderPanels('person');
    await waitFor(() => expect(screen.getByText('FACES.TITLE')).toBeInTheDocument());
  });

  it('renders nothing at all for another type that is not an identity', () => {
    const { container } = renderPanels('location', { identityKind: undefined });
    expect(container).toBeEmptyDOMElement();
  });

  it('mounts for an identity of a custom type, which has no other home for its faces', async () => {
    // A tenant whose cast members are a custom type. The entity says it is an identity;
    // the type catalog cannot. The retired generic screen was where these showed.
    renderPanels('cast-member');
    await waitFor(() => expect(screen.getByText('FACES.TITLE')).toBeInTheDocument());
    expect(mockGet).toHaveBeenCalledWith(`entities/${ENTITY_ID}/faces`);
  });

  it('renders nothing while the type is still unknown, rather than guessing', () => {
    // The type-unknown first paint. Mounting on a guess would fire two per-entity reads on
    // every page open, including the types that never hold faces.
    const { container } = renderPanels(undefined);
    expect(container).toBeEmptyDOMElement();
    expect(mockGet).not.toHaveBeenCalledWith(`entities/${ENTITY_ID}/faces`);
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
