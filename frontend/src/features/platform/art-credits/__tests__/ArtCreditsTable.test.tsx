/**
 * ArtCreditsTable — the tenant-wide credits register.
 *
 * The page exists so an attribution obligation has a durable home rather than
 * depending on someone finding a popover. So what is asserted is that it is
 * actually usable as a register: the credit is present, the licence and source are
 * linked, and each row traces back to the thing displaying the image.
 *
 * The register spans TWO domains, read independently, which is where the
 * interesting failure modes live — a partial read must be reported as partial, and
 * never as an empty register, because "no credits" is a compliance claim.
 */

import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const m = vi.hoisted(() => ({
  entityCredits: vi.fn(),
  collectionCredits: vi.fn(),
  entityNames: vi.fn(),
}));

vi.mock('@/features/entities/api', () => ({
  useArtCredits: (options?: { attributedOnly?: boolean }) => m.entityCredits(options),
}));

vi.mock('@/features/entities/api/relationshipPages', () => ({
  useEntityNameMap: (enabled: boolean) => m.entityNames(enabled),
}));

vi.mock('@/features/collections/api', () => ({
  useCollectionArtCredits: (options?: { attributedOnly?: boolean }) => m.collectionCredits(options),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({
    children,
    to,
    params,
  }: {
    children: React.ReactNode;
    to?: string;
    params?: { entityId?: string; collectionId?: string };
  }) => (
    <a
      href={
        params?.entityId
          ? `/metadata/entities/${params.entityId}`
          : `/collections/${params?.collectionId ?? ''}`
      }
      data-to={to}
    >
      {children}
    </a>
  ),
}));

import { ArtCreditsTable } from '../components/ArtCreditsTable';

const ATTRIBUTION = {
  creatorName: 'A. Photographer',
  licenseCode: 'CC-BY-4.0',
  licenseUrl: 'https://creativecommons.org/licenses/by/4.0/',
  sourcePageUrl: 'https://commons.wikimedia.org/wiki/File:X.jpg',
  attributionRequired: true,
  modifications: ['cropped'],
};

function entityCredit(overrides: Record<string, unknown> = {}) {
  return {
    mediaPath: '/media/display/tenant/t1/entity/e-1/poster/abc.webp',
    slot: 'poster',
    aspect: '2:3',
    contentType: 'image/webp',
    width: 1365,
    height: 2048,
    origin: 'human',
    createdAt: '2026-02-01T00:00:00Z',
    entityId: 'e-1',
    attribution: ATTRIBUTION,
    ...overrides,
  };
}

function collectionCredit(overrides: Record<string, unknown> = {}) {
  return {
    mediaPath: '/media/display/tenant/t1/collection/c-1/poster/def.webp',
    slot: 'poster',
    aspect: '2:3',
    collectionId: 'c-1',
    collectionName: 'Campaign',
    origin: 'human',
    attribution: { ...ATTRIBUTION, creatorName: 'B. Photographer' },
    ...overrides,
  };
}

/** Both sources resolved. Pass `{}` for either to leave that one empty. */
function withCredits(
  entities: unknown[],
  collections: unknown[] = [],
  extra: { entity?: Record<string, unknown>; collection?: Record<string, unknown> } = {}
) {
  m.entityCredits.mockReturnValue({
    data: { items: entities, total: entities.length },
    isLoading: false,
    isError: false,
    refetch: vi.fn(),
    ...extra.entity,
  });
  m.collectionCredits.mockReturnValue({
    data: { items: collections, hasMore: false },
    isLoading: false,
    isError: false,
    refetch: vi.fn(),
    ...extra.collection,
  });
  // Entity art rows carry only an id; the register resolves names separately.
  m.entityNames.mockReturnValue({
    names: new Map([['e-1', { name: 'Ada Lovelace', entityTypeId: 'person' }]]),
    isLoading: false,
    truncated: false,
  });
}

describe('ArtCreditsTable', () => {
  it('lists each credit with its licence and source linked', () => {
    withCredits([entityCredit()]);
    render(<ArtCreditsTable />);

    const row = screen.getByTestId('art-credits-row');
    expect(row).toHaveTextContent('A. Photographer');
    expect(screen.getByRole('link', { name: 'CC-BY-4.0' })).toHaveAttribute(
      'href',
      'https://creativecommons.org/licenses/by/4.0/'
    );
    // Traceable back to what displays it — a credit you cannot locate is not much
    // of a register. Labelled by NAME, not by the opaque entity id.
    expect(screen.getByRole('link', { name: 'Ada Lovelace' })).toHaveAttribute(
      'href',
      '/metadata/entities/e-1'
    );
  });

  it('registers collection covers alongside entity art', () => {
    withCredits([entityCredit()], [collectionCredit()]);
    render(<ArtCreditsTable />);

    expect(screen.getAllByTestId('art-credits-row')).toHaveLength(2);
    // Named, not an opaque id: this register is read by a person deciding whether
    // a credit is being honoured.
    expect(screen.getByRole('link', { name: 'Campaign' })).toHaveAttribute(
      'href',
      '/collections/c-1'
    );
  });

  it('separates the owner name from its kind in the ACCESSIBLE text', () => {
    // Regression: the kind was only spaced with `ml-2`, which contributes nothing
    // to the accessible name — a screen reader read "Campaigncollection". Found in
    // browser validation against the deployed UI, not by any unit test.
    withCredits([], [collectionCredit()]);
    render(<ArtCreditsTable />);

    const row = screen.getByTestId('art-credits-row');
    expect(row.textContent).not.toContain('CampaignART_CREDITS.OWNER_COLLECTION');
    expect(row.textContent).toContain('Campaign(ART_CREDITS.OWNER_COLLECTION)');
  });

  it('defaults to only the art that requires a credit, on both sources', () => {
    withCredits([entityCredit()], [collectionCredit()]);
    render(<ArtCreditsTable />);

    expect(m.entityCredits).toHaveBeenCalledWith({ attributedOnly: true });
    expect(m.collectionCredits).toHaveBeenCalledWith({ attributedOnly: true });
  });

  it('can widen to every stored image, which is the provenance audit', async () => {
    const user = userEvent.setup();
    withCredits([entityCredit()], [collectionCredit()]);
    render(<ArtCreditsTable />);

    await user.click(screen.getByTestId('art-credits-attributed-only'));

    expect(m.entityCredits).toHaveBeenLastCalledWith({ attributedOnly: false });
    expect(m.collectionCredits).toHaveBeenLastCalledWith({ attributedOnly: false });
  });

  it('says so when a row has no recorded credit', () => {
    withCredits([entityCredit({ attribution: undefined })]);
    render(<ArtCreditsTable />);

    // Reachable with the filter off. A blank cell would read as a rendering bug.
    expect(screen.getByTestId('art-credits-row')).toHaveTextContent('ART_CREDITS.NO_CREDIT');
  });

  it('reports an empty register rather than an empty table', () => {
    withCredits([], []);
    render(<ArtCreditsTable />);

    expect(screen.getByTestId('art-credits-empty')).toBeInTheDocument();
    expect(screen.queryByTestId('art-credits-table')).not.toBeInTheDocument();
  });

  it('reports a half-readable register as PARTIAL, not as complete', () => {
    // The compliance-critical case: collections 403s or errors, entities is fine.
    // Rendering only the entity rows with no warning would silently understate
    // what we are displaying.
    withCredits([entityCredit()], [], { collection: { isError: true, data: undefined } });
    render(<ArtCreditsTable />);

    expect(screen.getByTestId('art-credits-partial')).toBeInTheDocument();
    expect(screen.getByTestId('art-credits-table')).toBeInTheDocument();
    expect(screen.getAllByTestId('art-credits-row')).toHaveLength(1);
  });

  it('does not claim an empty register when a source failed and the other is empty', () => {
    withCredits([], [], { collection: { isError: true, data: undefined } });
    render(<ArtCreditsTable />);

    // "No credits" would be a compliance claim; the warning is what keeps it from
    // being read as one.
    expect(screen.getByTestId('art-credits-partial')).toBeInTheDocument();
  });

  it('offers a retry when the register cannot be read at all', async () => {
    const entityRefetch = vi.fn();
    const collectionRefetch = vi.fn();
    m.entityCredits.mockReturnValue({
      data: undefined,
      isLoading: false,
      isError: true,
      refetch: entityRefetch,
    });
    m.collectionCredits.mockReturnValue({
      data: undefined,
      isLoading: false,
      isError: true,
      refetch: collectionRefetch,
    });
    render(<ArtCreditsTable />);

    // A failed read is not an empty register — saying "no credits" here would
    // assert compliance we have not verified.
    expect(screen.getByTestId('art-credits-error')).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: /RETRY/i }));
    expect(entityRefetch).toHaveBeenCalled();
    expect(collectionRefetch).toHaveBeenCalled();
  });

  it('shows a loading state rather than an empty register while reading', () => {
    m.entityCredits.mockReturnValue({ data: undefined, isLoading: true, isError: false });
    m.collectionCredits.mockReturnValue({ data: undefined, isLoading: false, isError: false });
    render(<ArtCreditsTable />);
    expect(screen.getByTestId('art-credits-loading')).toBeInTheDocument();
  });

  it('keeps the dense table in its own horizontal scroller', () => {
    // Regression: at 390px the five columns overflowed and the ONLY way to reach
    // Credit / Licence / Source — the columns the licence obligation lives in — was
    // to drag the whole `main` region sideways, with no scrollbar and no affordance.
    // Found in post-deploy validation on a mobile viewport.
    withCredits([entityCredit()], [collectionCredit()]);
    render(<ArtCreditsTable />);

    const table = screen.getByTestId('art-credits-table');
    const scroller = table.parentElement;
    expect(scroller?.className).toContain('overflow-x-auto');
    // A min-width is what makes the scroller actually scroll rather than letting the
    // columns crush into unreadable slivers.
    expect(table.className).toMatch(/min-w-/);
  });

  describe('friendly owner names', () => {
    // Regression: the "Used on" column printed a raw
    // `entity-154c450b-2cd7-4120-af17-e65962eb2d53` next to a collection shown by
    // NAME, in the same table. Found in post-deploy validation by reading the
    // rendered page, not by any assertion.
    it('shows the entity NAME, not its id', () => {
      withCredits([entityCredit()]);
      render(<ArtCreditsTable />);

      expect(screen.getByRole('link', { name: 'Ada Lovelace' })).toHaveAttribute(
        'href',
        '/metadata/entities/e-1'
      );
      expect(screen.getByTestId('art-credits-row').textContent).not.toContain('entity-');
    });

    it('falls back to the id when a name cannot be resolved', () => {
      // A blank cell would be worse: "no owner" and "name did not resolve" are
      // different facts, and the second must still be traceable.
      withCredits([entityCredit()]);
      m.entityNames.mockReturnValue({ names: new Map(), isLoading: false, truncated: false });
      render(<ArtCreditsTable />);

      expect(screen.getByRole('link', { name: 'e-1' })).toBeInTheDocument();
    });

    it('does not request the name list when there is no entity art', () => {
      withCredits([], [collectionCredit()]);
      render(<ArtCreditsTable />);

      expect(m.entityNames).toHaveBeenCalledWith(false);
    });
  });

  describe('truncation', () => {
    // Both reads are bounded server-side. Showing a capped page as the whole set
    // understates what the tenant displays, which is the one claim this surface
    // exists to make correctly — so it must be announced, not inferred.
    it('announces a register truncated by the entity read', () => {
      withCredits([entityCredit()], [], {
        entity: { data: { items: [entityCredit()], total: 1, hasMore: true } },
      });
      render(<ArtCreditsTable />);

      expect(screen.getByTestId('art-credits-truncated')).toBeInTheDocument();
    });

    it('announces a register truncated by the collection read', () => {
      withCredits([], [collectionCredit()], {
        collection: { data: { items: [collectionCredit()], hasMore: true } },
      });
      render(<ArtCreditsTable />);

      expect(screen.getByTestId('art-credits-truncated')).toBeInTheDocument();
    });

    it('stays silent when both reads are complete', () => {
      withCredits([entityCredit()], [collectionCredit()]);
      render(<ArtCreditsTable />);

      expect(screen.queryByTestId('art-credits-truncated')).not.toBeInTheDocument();
    });

    it('is distinct from a partial read', () => {
      // A failed source and a truncated one are different problems with different
      // remedies (retry vs narrow the filter), so they must not collapse into one
      // message.
      withCredits([entityCredit()], [], { collection: { isError: true, data: undefined } });
      render(<ArtCreditsTable />);

      expect(screen.getByTestId('art-credits-partial')).toBeInTheDocument();
      expect(screen.queryByTestId('art-credits-truncated')).not.toBeInTheDocument();
    });
  });
});
