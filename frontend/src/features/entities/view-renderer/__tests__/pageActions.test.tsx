/**
 * What the retired generic screen offered and the shell now does on every entity page:
 * the `⋯` menu's Edit, Add relationship and Design this page; unlinking a relationship
 * row; and the aliases under the title.
 */

import { render, screen, waitFor } from '@testing-library/react';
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
        <UnlinkButton entityId="e1" relationshipId="rel-9" name="Acme" />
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
