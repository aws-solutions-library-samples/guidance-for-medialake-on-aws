/**
 * EntitiesTab + LinkEntityDialog — Component Tests.
 *
 * Grouped rows with degraded fallback, Open › navigation, appearances
 * cross-link, empty state with primary Link action, contract-constrained
 * picker (asset-source types only) + link flow.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

const navigateMock = vi.fn();
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigateMock,
}));

const entitiesMock = vi.fn();
const linkMutate = vi.fn();
const searchMock = vi.fn<
  (type: string | null, q: string) => { data: unknown[]; isLoading: boolean }
>(() => ({ data: [], isLoading: false }));
vi.mock('../../../../api/entities', () => ({
  useAssetEntities: (assetId: string) => entitiesMock(assetId),
  useLinkEntity: () => ({ mutate: linkMutate, isPending: false }),
  useConstrainedEntitySearch: (type: string | null, q: string) => searchMock(type, q),
}));

const relationshipTypesMock = vi.fn(() => ({ data: [] as unknown[] }));
// `useAssetPeople` is mocked here because EntitiesTab now composes AssetPeopleSection —
// the people rollup is a different read from the entity relations this file is about, and
// left unmocked it throws inside the child and fails every case above it.
const assetPeopleMock = vi.fn(() => ({ data: [] as unknown[], isLoading: false, isError: false }));
vi.mock('@/features/entities', () => ({
  useRelationshipTypes: () => relationshipTypesMock(),
  useAssetPeople: () => assetPeopleMock(),
}));

import { EntitiesTab } from '../EntitiesTab';

const groups = [
  {
    relationshipType: 'aboutTopic',
    count: 2,
    links: [
      {
        relationshipId: 'rel-1',
        entityId: 'ent-topic',
        entityType: 'topic',
        name: 'Coastal tourism',
        relationshipType: 'aboutTopic',
        attributes: { relevance: 0.87 },
      },
      {
        relationshipId: 'rel-2',
        entityId: 'ent-gone',
        entityType: null,
        name: null, // deleted target — degraded summary
        relationshipType: 'aboutTopic',
        attributes: {},
      },
    ],
  },
];

/**
 * `contains-interview` edges, deliberately NOT in programme order, and covering
 * both time shapes the graph emits (timecode string, plain seconds) plus an edge
 * with no time at all.
 *
 * `endTime` follows the same two shapes and is deliberately absent from int-2: a
 * caption placed from a lower third is an instant, so the panel has to render a
 * start-only row as well as a window.
 */
const interviewGroups = [
  {
    relationshipType: 'contains-interview',
    count: 4,
    links: [
      {
        relationshipId: 'int-3',
        entityId: 'ent-i3',
        entityType: 'interview',
        name: 'China competition',
        relationshipType: 'contains-interview',
        attributes: { startTime: 1802, endTime: 2140 }, // plain seconds
      },
      {
        relationshipId: 'int-1',
        entityId: 'ent-i1',
        entityType: 'interview',
        name: 'Starbucks earnings preview',
        relationshipType: 'contains-interview',
        attributes: { startTime: '00:01:12.500', endTime: '00:06:19.892' },
      },
      {
        relationshipId: 'int-4',
        entityId: 'ent-i4',
        entityType: 'interview',
        name: 'Untimed segment',
        relationshipType: 'contains-interview',
        attributes: {},
      },
      {
        relationshipId: 'int-2',
        entityId: 'ent-i2',
        entityType: 'interview',
        name: 'North America demand',
        relationshipType: 'contains-interview',
        attributes: { startTime: 334.182 },
      },
    ],
  },
];

afterEach(() => {
  cleanup();
  entitiesMock.mockReset();
  linkMutate.mockReset();
  navigateMock.mockReset();
  searchMock.mockClear();
  relationshipTypesMock.mockReturnValue({ data: [] });
});

describe('EntitiesTab', () => {
  it('renders an error line on failed reads — never the empty state', () => {
    entitiesMock.mockReturnValue({ groups: [], isLoading: false, isError: true });
    render(<EntitiesTab assetId="ast-1" />);
    expect(screen.getByTestId('entities-error')).toBeInTheDocument();
    expect(screen.queryByTestId('entities-empty')).toBeNull();
  });

  it('renders grouped rows with relevance, degraded id fallback, and Open › nav', async () => {
    entitiesMock.mockReturnValue({ groups: groups, isLoading: false });
    render(<EntitiesTab assetId="ast-1" />);

    expect(screen.getByTestId('entity-group-aboutTopic')).toBeInTheDocument();
    expect(screen.getByText('Coastal tourism')).toBeInTheDocument();
    // The type names the GROUP once; the row keeps only the relevance. It used to be
    // one combined "aboutTopic · 0.87" string repeated on every row.
    expect(screen.getByTestId('entity-group-title-aboutTopic')).toBeInTheDocument();
    expect(screen.getByText('0.87')).toBeInTheDocument();
    expect(screen.queryByText('aboutTopic · 0.87')).toBeNull();
    expect(screen.getByText('ent-gone')).toBeInTheDocument(); // honest fallback

    const openButtons = screen.getAllByRole('button', { name: /ENTITIES.OPEN/ });
    await userEvent.click(openButtons[0]);
    expect(navigateMock).toHaveBeenCalledWith({
      to: '/metadata/entities/$entityId',
      params: { entityId: 'ent-topic' },
    });
  });

  it('cross-links appearances to Segment Metadata', async () => {
    entitiesMock.mockReturnValue({ groups: groups, isLoading: false });
    const onOpenSegmentMetadata = vi.fn();
    render(<EntitiesTab assetId="ast-1" onOpenSegmentMetadata={onOpenSegmentMetadata} />);

    await userEvent.click(screen.getByTestId('appearances-crosslink'));
    expect(onOpenSegmentMetadata).toHaveBeenCalled();
  });

  it('hides the Appearances section entirely when segments do not apply (no callback)', () => {
    entitiesMock.mockReturnValue({ groups: groups, isLoading: false });
    render(<EntitiesTab assetId="ast-1" />);

    // Non-timed assets have no Segment Metadata tab — no cross-link to nowhere.
    expect(screen.queryByTestId('appearances-crosslink')).toBeNull();
    expect(screen.queryByText(/APPEARANCES/)).toBeNull();
    // The relations themselves still render.
    expect(screen.getByTestId('entity-group-aboutTopic')).toBeInTheDocument();
  });

  it('renders the empty state with ＋ Link entity primary', () => {
    entitiesMock.mockReturnValue({ groups: [], isLoading: false });
    render(<EntitiesTab assetId="ast-1" />);

    expect(screen.getByTestId('entities-empty')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /LINK_ENTITY/ })).toBeInTheDocument();
  });

  it('heads each group with the catalog display name, falling back to the id', () => {
    // The label is authored data: a relationship type carries its own displayName, and
    // this panel renders whatever types a tenant imported. Hardcoding "Participants"
    // here would read correctly for news-persona and turn every other tenant's
    // vocabulary into a raw id.
    relationshipTypesMock.mockReturnValue({
      data: [{ id: 'contains-interview', displayName: 'Interviews', sourceTypes: ['asset'] }],
    });
    entitiesMock.mockReturnValue({ groups: interviewGroups, isLoading: false });
    render(<EntitiesTab assetId="ast-1" />);
    expect(screen.getByTestId('entity-group-title-contains-interview')).toHaveTextContent(
      'Interviews'
    );

    cleanup();
    // Unknown to the catalog (unpublished, archived): humanised, never blank.
    relationshipTypesMock.mockReturnValue({ data: [] });
    entitiesMock.mockReturnValue({ groups: interviewGroups, isLoading: false });
    render(<EntitiesTab assetId="ast-1" />);
    expect(screen.getByTestId('entity-group-title-contains-interview')).toHaveTextContent(
      'Contains interview'
    );
  });

  it('gives the name its own line so a headline wraps instead of being cut', () => {
    entitiesMock.mockReturnValue({ groups: interviewGroups, isLoading: false });
    render(<EntitiesTab assetId="ast-1" onSeek={vi.fn()} />);
    // An interview name is a headline; truncating hid the half that tells two apart.
    const name = screen.getByText('Starbucks earnings preview');
    expect(name).toHaveClass('break-words');
    expect(name.className).not.toContain('truncate');
  });

  it('orders timed rows by position and seeks the player to the edge start time', async () => {
    entitiesMock.mockReturnValue({ groups: interviewGroups, isLoading: false });
    const onSeek = vi.fn();
    render(<EntitiesTab assetId="ast-1" onSeek={onSeek} />);

    // Graph order was third → first → second; the panel presents them in
    // programme order, because a list of moments read unordered otherwise.
    const rendered = screen
      .getAllByTestId(/^entity-seek-/)
      .map((el) => el.getAttribute('data-testid'));
    expect(rendered).toEqual(['entity-seek-int-1', 'entity-seek-int-2', 'entity-seek-int-3']);

    // Timecode is both the label and the affordance, and it comes from the
    // shared formatter — 334.182s is 5m34s, truncated not rounded.
    expect(screen.getByTestId('entity-seek-int-2')).toHaveTextContent('05:34');

    await userEvent.click(screen.getByTestId('entity-seek-int-2'));
    expect(onSeek).toHaveBeenCalledOnce();
    expect(onSeek).toHaveBeenCalledWith(334.182);

    onSeek.mockClear();
    await userEvent.click(screen.getByTestId('entity-row-ent-i2'));
    expect(onSeek).toHaveBeenCalledOnce();
    expect(onSeek).toHaveBeenCalledWith(334.182);
  });

  it('shows the out-point beside the start for a windowed edge, and only the start for an instant', () => {
    entitiesMock.mockReturnValue({ groups: interviewGroups, isLoading: false });
    render(<EntitiesTab assetId="ast-1" onSeek={vi.fn()} />);

    // Both time shapes carry an end: int-1 as a timecode string, int-3 as seconds.
    expect(screen.getByTestId('entity-end-int-1')).toHaveTextContent('– 06:19');
    expect(screen.getByTestId('entity-end-int-3')).toHaveTextContent('– 35:40');

    // The end is static text, not a second control — a window's only useful
    // destination is where it starts.
    expect(screen.getByTestId('entity-end-int-1').tagName).toBe('SPAN');

    // int-2's edge carries a startTime alone (a lower-third caption is an instant),
    // so it keeps its single timecode rather than gaining an invented end.
    expect(screen.getByTestId('entity-seek-int-2')).toHaveTextContent('05:34');
    expect(screen.queryByTestId('entity-end-int-2')).toBeNull();
  });

  it('suppresses an out-point that is not strictly after the start, or that reads the same', () => {
    entitiesMock.mockReturnValue({
      groups: [
        {
          relationshipType: 'contains-interview',
          count: 3,
          links: [
            {
              relationshipId: 'sub-second',
              entityId: 'ent-a',
              name: 'Sub-second window',
              relationshipType: 'contains-interview',
              // Truncated to the second both sides read "05:34"; "05:34 – 05:34" is noise.
              attributes: { startTime: 334.182, endTime: 334.9 },
            },
            {
              relationshipId: 'backwards',
              entityId: 'ent-b',
              name: 'Ends before it starts',
              relationshipType: 'contains-interview',
              // Bad data. A backwards range would dress it up as a fact.
              attributes: { startTime: 600, endTime: 120 },
            },
            {
              relationshipId: 'unreadable',
              entityId: 'ent-c',
              name: 'Malformed end',
              relationshipType: 'contains-interview',
              attributes: { startTime: 60, endTime: 'not-a-time' },
            },
          ],
        },
      ],
      isLoading: false,
    });
    render(<EntitiesTab assetId="ast-1" onSeek={vi.fn()} />);

    // All three keep their seek control; none gains an end.
    expect(screen.getAllByTestId(/^entity-seek-/)).toHaveLength(3);
    expect(screen.queryByTestId(/^entity-end-/)).toBeNull();
  });

  it('renders no seek control without an onSeek, nor for an edge carrying no time', () => {
    entitiesMock.mockReturnValue({ groups: interviewGroups, isLoading: false });
    const { unmount } = render(<EntitiesTab assetId="ast-1" />);
    // A non-timed asset has no player to move — a dead control is worse than none.
    expect(screen.queryByTestId(/^entity-seek-/)).toBeNull();
    // Without a player the timecodes remain useful context, rendered as static
    // text rather than dead seek controls.
    expect(screen.getAllByTestId(/^entity-end-/)).toHaveLength(2);
    expect(screen.getByTestId('entity-end-int-1')).toHaveTextContent('– 06:19');
    unmount();

    render(<EntitiesTab assetId="ast-1" onSeek={vi.fn()} />);
    // int-4 has no startTime on its edge; the other three do.
    expect(screen.getAllByTestId(/^entity-seek-/)).toHaveLength(3);
    expect(screen.queryByTestId('entity-seek-int-4')).toBeNull();
    // …and it is still listed, after the timed rows rather than dropped.
    expect(screen.getByText('Untimed segment')).toBeInTheDocument();
  });

  it('leaves a group with no positions in its original order', () => {
    entitiesMock.mockReturnValue({ groups: groups, isLoading: false });
    render(<EntitiesTab assetId="ast-1" onSeek={vi.fn()} />);

    // Topics have no position in the programme. Sorting must not reshuffle
    // relationship types it does not understand.
    const group = screen.getByTestId('entity-group-aboutTopic');
    const names = Array.from(group.querySelectorAll('span[title]')).map((el) => el.textContent);
    expect(names).toEqual(['Coastal tourism', 'ent-gone']);
    expect(screen.queryByTestId(/^entity-seek-/)).toBeNull();
  });

  it('deduplicates repeated entity identities while preserving every appearance anchor', async () => {
    entitiesMock.mockReturnValue({
      groups: [
        {
          relationshipType: 'has-participant',
          count: 2,
          links: [
            {
              relationshipId: 'p-1',
              entityId: 'person-1',
              entityType: 'person',
              name: 'Alice Example',
              relationshipType: 'has-participant',
              attributes: { startTime: 20, endTime: 30 },
            },
            {
              relationshipId: 'p-2',
              entityId: 'person-1',
              entityType: 'person',
              name: 'Alice Example',
              relationshipType: 'has-participant',
              attributes: { startTime: 5, endTime: 10 },
            },
          ],
        },
      ],
      isLoading: false,
    });
    render(<EntitiesTab assetId="ast-1" onSeek={vi.fn()} />);

    expect(screen.getAllByTestId('entity-row-person-1')).toHaveLength(1);
    expect(screen.getByTestId('entity-seek-p-2')).toHaveTextContent('00:05');
    await userEvent.click(screen.getByText(/APPEARANCE_DETAILS 2/));
    expect(screen.getByTestId('entity-appearance-p-1')).toBeInTheDocument();
    expect(screen.getByTestId('entity-seek-p-2')).toBeInTheDocument();
    expect(screen.getByText('Person')).toBeInTheDocument();
  });

  it('constrains the picker to asset-source relationship types and links', async () => {
    entitiesMock.mockReturnValue({ groups: [], isLoading: false });
    relationshipTypesMock.mockReturnValue({
      data: [
        { id: 'aboutTopic', displayName: 'About topic', sourceTypes: ['asset', 'episode'] },
        { id: 'memberOf', displayName: 'Member of', sourceTypes: ['person'] }, // filtered
      ],
    });
    searchMock.mockReturnValue({
      data: [{ entityId: 'ent-topic', name: 'Coastal tourism', entityType: 'topic' }],
      isLoading: false,
    });

    render(<EntitiesTab assetId="ast-1" />);
    await userEvent.click(screen.getByRole('button', { name: /LINK_ENTITY/ }));

    const select = screen.getByRole('combobox');
    const options = Array.from(select.querySelectorAll('option')).map((o) => o.value);
    expect(options).toContain('aboutTopic');
    expect(options).not.toContain('memberOf'); // strict asset-source opt-in

    await userEvent.selectOptions(select, 'aboutTopic');
    await userEvent.click(screen.getByText('Coastal tourism'));
    expect(linkMutate).toHaveBeenCalledWith(
      { relationshipType: 'aboutTopic', targetEntityId: 'ent-topic' },
      expect.anything()
    );
  });
});

/**
 * The read is paginated and the server slices the links BEFORE grouping them by type,
 * so a type that sorts early and has many rows pushes every other type off page one.
 * Measured on a real episode: 76 extracted scenes and 12 recognised actors, and page
 * one was 50 `contains-scene` rows and nothing else — the cast was on page two with no
 * control to ask for it, because this hook requested one page and dropped `pagination`.
 */
describe('EntitiesTab — exhaustive loading', () => {
  it('shows passive progress instead of a pagination button while pages remain', () => {
    entitiesMock.mockReturnValue({
      groups,
      isLoading: false,
      isError: false,
      hasNextPage: true,
      isFetchingNextPage: true,
    });
    render(<EntitiesTab assetId="a1" />);
    expect(screen.getByRole('status')).toHaveTextContent('DETAIL.SHELL.ENTITIES.LOADING_ALL');
    expect(screen.queryByTestId('entities-load-more')).toBeNull();
  });

  it('offers a retry instead of permanent loading after a page fails', async () => {
    const fetchNextPage = vi.fn();
    entitiesMock.mockReturnValue({
      groups,
      isLoading: false,
      isError: true,
      hasNextPage: true,
      isFetchingNextPage: false,
      isFetchNextPageError: true,
      fetchNextPage,
    });
    render(<EntitiesTab assetId="a1" />);

    expect(screen.getByRole('alert')).toHaveTextContent('DETAIL.SHELL.ENTITIES.LOAD_FAILED');
    await userEvent.click(screen.getByRole('button', { name: 'DETAIL.SHELL.ENTITIES.RETRY' }));
    expect(fetchNextPage).toHaveBeenCalledOnce();
    expect(screen.queryByText('DETAIL.SHELL.ENTITIES.LOADING_ALL')).toBeNull();
  });

  describe('linked entity status', () => {
    const linkWith = (id: string, entityStatus?: string | null) => ({
      relationshipId: `rel-${id}`,
      entityId: id,
      entityType: 'person',
      name: `Name ${id}`,
      relationshipType: 'appearsIn',
      ...(entityStatus === undefined ? {} : { entityStatus }),
      attributes: {},
    });
    const withLinks = (...links: ReturnType<typeof linkWith>[]) =>
      entitiesMock.mockReturnValue({
        groups: [{ relationshipType: 'appearsIn', count: links.length, links }],
        isLoading: false,
      });

    it('marks a trashed entity "In trash" and keeps it openable', () => {
      withLinks(linkWith('t', 'trashed'));
      render(<EntitiesTab assetId="ast-1" />);
      expect(screen.getByTestId('entity-status-t')).toHaveTextContent(
        'DETAIL.SHELL.ENTITIES.IN_TRASH'
      );
      expect(screen.getByRole('button', { name: /OPEN_ENTITY_LABEL/ })).toBeInTheDocument();
    });

    it('marks a purged entity as gone and offers nothing to open', () => {
      withLinks(linkWith('g', 'gone'));
      render(<EntitiesTab assetId="ast-1" />);
      expect(screen.getByTestId('entity-status-g')).toHaveTextContent('DETAIL.SHELL.ENTITIES.GONE');
      expect(screen.queryByRole('button', { name: /OPEN_ENTITY_LABEL/ })).toBeNull();
    });

    it('shows no marker for active, absent, null or unrecognised status', () => {
      withLinks(
        linkWith('a', 'active'),
        linkWith('b'),
        linkWith('c', null),
        linkWith('d', 'something-new')
      );
      render(<EntitiesTab assetId="ast-1" />);
      expect(screen.queryByTestId(/^entity-status-/)).toBeNull();
      expect(screen.getAllByRole('button', { name: /OPEN_ENTITY_LABEL/ })).toHaveLength(4);
    });

    it('takes the most severe status when one entity has several links', () => {
      entitiesMock.mockReturnValue({
        groups: [
          {
            relationshipType: 'appearsIn',
            count: 2,
            links: [
              linkWith('m', 'active'),
              { ...linkWith('m', 'trashed'), relationshipId: 'rel-m2' },
            ],
          },
        ],
        isLoading: false,
      });
      render(<EntitiesTab assetId="ast-1" />);
      expect(screen.getByTestId('entity-status-m')).toHaveAttribute('data-status', 'trashed');
    });
  });
});
