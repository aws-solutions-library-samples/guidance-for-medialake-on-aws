/**
 * What the retired generic screen offered and the shell now does on every entity page:
 * the `⋯` menu's Edit, Add relationship and Design this page; unlinking a relationship
 * row; and the aliases under the title.
 */

import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockDelete = vi.fn();
const mockConfirm = vi.fn();

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${JSON.stringify(vars)}` : key,
  }),
}));
vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, delete: (url: string) => mockDelete(url) } };
});
vi.mock('@/shared/components/feedback', () => ({
  confirm: (options: unknown) => mockConfirm(options),
}));
vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ id: 'u-me' }) }));

import { EntityAliases } from '../EntityAliases';
import { HeaderActions } from '../HeaderActions';
import { ViewSurfaceProvider, type ViewSurface } from '../ViewSurfaceContext';
import { UnlinkButton } from '../relationships/UnlinkRelationship';
import {
  MAX_REMEMBERED,
  SETTLE_REFETCH_MS,
  markRelationshipRemoved,
  resetRemovedRelationships,
  useRemovedRelationshipIds,
  withoutRemoved,
} from '../relationships/removedRelationships';
import { canUnlinkRows } from '../relationships/relationshipSectionModel';
import { body } from './viewFixtures';

beforeEach(() => {
  vi.clearAllMocks();
});

function mountMenu(surface: Partial<ViewSurface>) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <ViewSurfaceProvider
        openVersionHistory={() => {}}
        openAssetPicker={() => {}}
        openLinkRelationship={() => {}}
        launchWorkflow={() => {}}
        openGraph={() => {}}
        graphLaunch={{ launcherSection: false, available: false }}
        {...surface}
      >
        <HeaderActions entityId="e1" body={body({ sections: [] })} summary={undefined} />
      </ViewSurfaceProvider>
    </QueryClientProvider>
  );
}

describe('the ⋯ menu: edit, link, design', () => {
  it.each([
    ['EDIT', 'editEntity'],
    ['LINK', 'linkRelationship'],
    ['DESIGN', 'designPage'],
  ] as const)('runs %s when the page offers it', async (id, key) => {
    const action = vi.fn();
    mountMenu({ [key]: action });
    await userEvent.click(screen.getByTestId('header-action-overflow'));
    await userEvent.click(await screen.findByTestId(`header-utility-${id}`));
    expect(action).toHaveBeenCalledTimes(1);
  });

  it('draws none of the three when the page offers none: no claimed permission', async () => {
    mountMenu({});
    await userEvent.click(screen.getByTestId('header-action-overflow'));
    await screen.findByTestId('header-utility-COPY_LINK');
    for (const id of ['EDIT', 'LINK', 'DESIGN']) {
      expect(screen.queryByTestId(`header-utility-${id}`)).not.toBeInTheDocument();
    }
  });
});

describe('canUnlinkRows', () => {
  const allowed = { actions: { link: true } };

  it('allows an outgoing, one-hop section when the server grants link', () => {
    expect(canUnlinkRows(allowed, 'outgoing', false)).toBe(true);
  });

  it('refuses without the server capability, fail-closed', () => {
    expect(canUnlinkRows({ actions: { link: false } }, 'outgoing', false)).toBe(false);
    expect(canUnlinkRows({ actions: {} }, 'outgoing', false)).toBe(false);
    expect(canUnlinkRows(undefined, 'outgoing', false)).toBe(false);
  });

  it('refuses an incoming section: the link belongs to the other entity', () => {
    expect(canUnlinkRows(allowed, 'incoming', false)).toBe(false);
    expect(canUnlinkRows(allowed, undefined, false)).toBe(false);
  });

  it('refuses a two-hop section, whose rows are another entity’s links', () => {
    expect(canUnlinkRows(allowed, 'outgoing', true)).toBe(false);
  });
});

describe('UnlinkButton', () => {
  function mount() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    render(
      <QueryClientProvider client={client}>
        <UnlinkButton
          entityId="e1"
          relationshipId="rel-9"
          relationshipType="employs"
          direction="outgoing"
          name="Acme"
        />
      </QueryClientProvider>
    );
    return { invalidate };
  }

  it('names the row it removes, for a screen reader', () => {
    mount();
    expect(screen.getByTestId('relationship-unlink-rel-9')).toHaveAccessibleName(
      'VIEW_RENDERER.RELATIONSHIP_UNLINK:{"name":"Acme"}'
    );
  });

  it('asks first, and deletes nothing when the answer is no', async () => {
    mockConfirm.mockResolvedValue(false);
    mount();
    await userEvent.click(screen.getByTestId('relationship-unlink-rel-9'));
    await waitFor(() => expect(mockConfirm).toHaveBeenCalledTimes(1));
    expect(mockConfirm.mock.calls[0][0]).toMatchObject({ tone: 'danger' });
    expect(mockDelete).not.toHaveBeenCalled();
  });

  it('deletes through the page entity and refreshes what the page reads about it', async () => {
    mockConfirm.mockResolvedValue(true);
    mockDelete.mockResolvedValue(undefined);
    const { invalidate } = mount();
    await userEvent.click(screen.getByTestId('relationship-unlink-rel-9'));
    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith('entities/e1/relationships/rel-9'));
    // The section's rows and the summary's counts are keyed under the entity id; a
    // predicate invalidation is what reaches them.
    await waitFor(() =>
      expect(
        invalidate.mock.calls.some(([filters]) => typeof filters?.predicate === 'function')
      ).toBe(true)
    );
    const predicate = invalidate.mock.calls
      .map(([filters]) => filters?.predicate)
      .find((candidate) => typeof candidate === 'function')!;
    const query = (queryKey: unknown[]) => ({ queryKey }) as never;
    expect(predicate(query(['entities', 'e1', 'sections', 'relationships', {}]))).toBe(true);
    expect(predicate(query(['entities', 'other', 'sections', 'relationships', {}]))).toBe(false);
  });

  it('takes the row off the page at once, and asks the read plane again once it has caught up', async () => {
    resetRemovedRelationships();
    function Removed() {
      return <output data-testid="removed">{[...useRemovedRelationshipIds()].join(',')}</output>;
    }
    render(<Removed />);
    mockConfirm.mockResolvedValue(true);
    mockDelete.mockResolvedValue(undefined);
    const timers = vi.spyOn(window, 'setTimeout');
    const { invalidate } = mount();
    await userEvent.click(screen.getByTestId('relationship-unlink-rel-9'));
    await waitFor(() => expect(screen.getByTestId('removed')).toHaveTextContent('rel-9'));

    const settle = timers.mock.calls.find(([, delay]) => delay === SETTLE_REFETCH_MS);
    expect(settle).toBeDefined();
    const before = invalidate.mock.calls.length;
    act(() => (settle![0] as () => void)());
    expect(invalidate.mock.calls.length).toBe(before + 1);
    timers.mockRestore();
    resetRemovedRelationships();
  });

  it('remembers nothing when the removal fails', async () => {
    resetRemovedRelationships();
    function Removed() {
      return <output data-testid="removed">{[...useRemovedRelationshipIds()].join(',')}</output>;
    }
    render(<Removed />);
    mockConfirm.mockResolvedValue(true);
    mockDelete.mockRejectedValue(new Error('nope'));
    mount();
    await userEvent.click(screen.getByTestId('relationship-unlink-rel-9'));
    await waitFor(() => expect(mockDelete).toHaveBeenCalled());
    expect(screen.getByTestId('removed')).toBeEmptyDOMElement();
  });
});

describe('withoutRemoved', () => {
  const rows = [{ relationshipId: 'a' }, { relationshipId: 'b' }, { relationshipId: 'c' }];

  it('returns the same rows and total when nothing was removed', () => {
    const result = withoutRemoved(rows, 12, new Set());
    expect(result.rows).toBe(rows);
    expect(result.total).toBe(12);
  });

  it('leaves a removed row out and takes it off the count', () => {
    const result = withoutRemoved(rows, 12, new Set(['b']));
    expect(result.rows.map((row) => row.relationshipId)).toEqual(['a', 'c']);
    expect(result.total).toBe(11);
  });

  it('does not take a row off twice once the read plane has caught up', () => {
    // The server no longer lists `b`, so its count is already right.
    const caughtUp = [{ relationshipId: 'a' }, { relationshipId: 'c' }];
    expect(withoutRemoved(caughtUp, 11, new Set(['b'])).total).toBe(11);
    expect(withoutRemoved([{ relationshipId: 'b' }], 0, new Set(['b'])).total).toBe(0);
  });

  it('forgets the oldest ids past its bound', () => {
    resetRemovedRelationships();
    function Count() {
      const ids = useRemovedRelationshipIds();
      return <output data-testid="count">{`${ids.size}:${ids.has('rel-0')}`}</output>;
    }
    render(<Count />);
    act(() => {
      for (let index = 0; index <= MAX_REMEMBERED; index += 1)
        markRelationshipRemoved(`rel-${index}`);
    });
    expect(screen.getByTestId('count')).toHaveTextContent(`${MAX_REMEMBERED}:false`);
    resetRemovedRelationships();
  });
});

describe('EntityAliases', () => {
  it('lists the other names under the title', () => {
    render(<EntityAliases aliases={['Bob Smith', ' R. Smith ']} />);
    const line = screen.getByTestId('entity-aliases');
    expect(line).toHaveTextContent('DETAIL.ALSO_KNOWN_AS');
    expect(line).toHaveTextContent('Bob Smith, R. Smith');
  });

  it('renders nothing for an entity with no aliases', () => {
    const { container, rerender } = render(<EntityAliases aliases={[]} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<EntityAliases aliases={undefined} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<EntityAliases aliases={['  ', '']} />);
    expect(container).toBeEmptyDOMElement();
  });
});
