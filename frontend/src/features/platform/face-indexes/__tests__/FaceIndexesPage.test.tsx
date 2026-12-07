/**
 * FaceIndexesPage — the claims this screen must not make falsely, and the two
 * guards that exist to slow a biometric erasure down (tenant-face-indexes Req 7).
 *
 * - enrollment off: no CREATE affordance and a notice, but the list still renders and
 *   erase is still reachable — that is when an operator most needs it;
 * - slug validation happens inline and the SUBMIT stays disabled until the slug is
 *   usable, not reserved and not already taken;
 * - erasure requires the slug retyped exactly plus an acknowledgement, and shows the
 *   counts that go with the index.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { FaceIndex, FaceIndexList } from '../types';
import { sanitizeIndexSlug } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));
vi.mock('@/utils/logger');

let mockCanManage = true;
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: React.ReactNode }) =>
    mockCanManage ? <>{children}</> : null,
  usePermission: () => ({ can: () => mockCanManage }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: React.ReactNode }) => <a href="/platform/tenants">{children}</a>,
}));

vi.mock('@/features/tenants/api/tenantHooks', () => ({
  useTenant: () => ({ data: { tenantId: 't-1', name: 'Example News' } }),
}));

vi.mock('@/features/entities/api', () => ({
  useEntityTypes: () => ({
    data: [
      { id: 'person', displayName: 'Person' },
      { id: 'character', displayName: 'Character' },
      { id: 'presenter', displayName: 'Presenter' },
    ],
    isLoading: false,
  }),
}));

const mockUseFaceIndexes = vi.fn();
const mockCreate = vi.fn();
const mockUpdate = vi.fn();
const mockRequestErasure = vi.fn();
const mockUseErasure = vi.fn();
const mockRetryErasure = vi.fn();
vi.mock('../api', () => ({
  useFaceIndexes: (...a: unknown[]) => mockUseFaceIndexes(...a),
  useCreateFaceIndex: () => ({ mutate: mockCreate, isPending: false }),
  useUpdateFaceIndex: () => ({ mutate: mockUpdate, isPending: false }),
  useRequestFaceIndexErasure: () => ({ mutate: mockRequestErasure, isPending: false }),
  useFaceIndexErasure: (...a: unknown[]) => mockUseErasure(...a),
  faceIndexKeys: { all: ['platform', 'face-indexes'] },
}));

import { EraseFaceIndexDialog } from '../components/EraseFaceIndexDialog';
import { FaceIndexesPage } from '../components/FaceIndexesPage';

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

function index(overrides: Partial<FaceIndex> = {}): FaceIndex {
  return {
    collectionId: 'ex2-dev-t-t-1-default',
    indexSlug: 'default',
    displayName: 'Default',
    isDefault: true,
    searchable: true,
    associatedEntityTypes: [],
    status: 'active',
    faceModelVersion: '7.0',
    faceCount: 412,
    identityCount: 90,
    identityCountCapped: false,
    createdAt: '2026-01-01T00:00:00Z',
    createdBy: { type: 'service', id: 'entities-seed' },
    ...overrides,
  };
}

const CAST = index({
  collectionId: 'ex2-dev-t-t-1-cast',
  indexSlug: 'cast',
  displayName: 'Cast',
  isDefault: false,
  associatedEntityTypes: ['character'],
  faceCount: 37,
  identityCount: 12,
  createdBy: { type: 'user', id: 'user-1' },
});

function list(overrides: Partial<FaceIndexList> = {}): FaceIndexList {
  return {
    tenantId: 't-1',
    items: [index(), CAST],
    enrollmentEnabled: true,
    maxCustomIndexes: 10,
    customIndexCount: 1,
    ...overrides,
  };
}

function loaded(data: FaceIndexList) {
  mockUseFaceIndexes.mockReturnValue({ data, isLoading: false, error: null });
}

beforeEach(() => {
  vi.clearAllMocks();
  mockCanManage = true;
  loaded(list());
  mockUseErasure.mockReturnValue({
    data: undefined,
    isError: false,
    isFetching: false,
    refetch: mockRetryErasure,
  });
});

describe('FaceIndexesPage — list', () => {
  it('lists every index, marks the default, and shows the custom-index capacity', () => {
    render(<FaceIndexesPage tenantId="t-1" />, { wrapper: wrapper() });
    expect(screen.getByText('Default')).toBeInTheDocument();
    expect(screen.getByText('Cast')).toBeInTheDocument();
    expect(screen.getByText('FACE_INDEXES.DEFAULT')).toBeInTheDocument();
    expect(screen.getByText('FACE_INDEXES.CAPACITY:{"count":1,"max":10}')).toBeInTheDocument();
    expect(mockUseFaceIndexes).toHaveBeenCalledWith('t-1');
  });

  it('shows the associated entity type by its display name, not its id', () => {
    render(<FaceIndexesPage tenantId="t-1" />, { wrapper: wrapper() });
    expect(screen.getByText('Character')).toBeInTheDocument();
  });

  it('disables CREATE at the cap and says so', () => {
    loaded(list({ customIndexCount: 10, maxCustomIndexes: 10 }));
    render(<FaceIndexesPage tenantId="t-1" />, { wrapper: wrapper() });
    expect(screen.getByTestId('face-index-create-btn')).toBeDisabled();
    expect(screen.getByText(/FACE_INDEXES.AT_CAP/)).toBeInTheDocument();
  });

  it('hides CREATE from a reader who cannot manage', () => {
    mockCanManage = false;
    render(<FaceIndexesPage tenantId="t-1" />, { wrapper: wrapper() });
    expect(screen.queryByTestId('face-index-create-btn')).not.toBeInTheDocument();
    expect(screen.getByText('Cast')).toBeInTheDocument();
  });
});

describe('FaceIndexesPage — enrollment off (Req 7.2)', () => {
  beforeEach(() => loaded(list({ enrollmentEnabled: false })));

  it('removes CREATE and shows the notice, but still lists the indexes', () => {
    render(<FaceIndexesPage tenantId="t-1" />, { wrapper: wrapper() });
    expect(screen.queryByTestId('face-index-create-btn')).not.toBeInTheDocument();
    expect(screen.getByTestId('face-index-enrollment-off')).toBeInTheDocument();
    expect(screen.getByText('Cast')).toBeInTheDocument();
  });

  it('keeps erase reachable — that is exactly when an operator needs it', async () => {
    const user = userEvent.setup();
    render(<FaceIndexesPage tenantId="t-1" />, { wrapper: wrapper() });
    await openRowMenu(user, 'Cast');
    expect(await screen.findByRole('menuitem', { name: 'FACE_INDEXES.ERASE' })).toBeInTheDocument();
  });
});

describe('CreateFaceIndexDialog — slug validation (Req 7.3)', () => {
  async function openCreate() {
    const user = userEvent.setup();
    render(<FaceIndexesPage tenantId="t-1" />, { wrapper: wrapper() });
    await user.click(screen.getByTestId('face-index-create-btn'));
    const dialog = await screen.findByRole('dialog');
    return { user, dialog };
  }

  it('starts disabled and stays disabled while the slug is reserved', async () => {
    const { user, dialog } = await openCreate();
    const submit = within(dialog).getByTestId('face-index-create-submit');
    expect(submit).toBeDisabled();

    await user.type(within(dialog).getByLabelText('FACE_INDEXES.FORM.SLUG'), 'Default');
    await user.type(within(dialog).getByLabelText('FACE_INDEXES.FORM.DISPLAY_NAME'), 'X');
    expect(within(dialog).getByRole('alert')).toHaveTextContent('FACE_INDEXES.FORM.SLUG_RESERVED');
    expect(submit).toBeDisabled();
  });

  it('refuses a slug the tenant already has', async () => {
    const { user, dialog } = await openCreate();
    await user.type(within(dialog).getByLabelText('FACE_INDEXES.FORM.SLUG'), 'cast');
    expect(within(dialog).getByRole('alert')).toHaveTextContent('FACE_INDEXES.FORM.SLUG_TAKEN');
  });

  it('shows the sanitized slug and submits THAT, never the raw text', async () => {
    const { user, dialog } = await openCreate();
    await user.type(within(dialog).getByLabelText('FACE_INDEXES.FORM.SLUG'), ' Crew Members! ');
    await user.type(within(dialog).getByLabelText('FACE_INDEXES.FORM.DISPLAY_NAME'), 'Crew');
    expect(
      within(dialog).getByText('FACE_INDEXES.FORM.SLUG_WILL_BE:{"slug":"crewmembers"}')
    ).toBeInTheDocument();

    await user.click(within(dialog).getByTestId('face-index-create-submit'));
    expect(mockCreate).toHaveBeenCalledTimes(1);
    expect(mockCreate.mock.calls[0][0]).toEqual({
      indexSlug: 'crewmembers',
      displayName: 'Crew',
      associatedEntityTypes: [],
      searchable: true,
    });
  });

  it('never offers a kind-bearing type (person) for routing', async () => {
    const { dialog } = await openCreate();
    expect(within(dialog).getByText('Character')).toBeInTheDocument();
    expect(within(dialog).getByText('Presenter')).toBeInTheDocument();
    expect(within(dialog).queryByText('Person')).not.toBeInTheDocument();
  });

  it('says where a type is routed today so a move is deliberate', async () => {
    const { dialog } = await openCreate();
    expect(
      within(dialog).getByText('FACE_INDEXES.FORM.ROUTED_TO:{"name":"Cast"}')
    ).toBeInTheDocument();
  });
});

describe('EraseFaceIndexDialog — confirmation (Req 7.5)', () => {
  async function openErase() {
    const user = userEvent.setup();
    render(<FaceIndexesPage tenantId="t-1" />, { wrapper: wrapper() });
    await openRowMenu(user, 'Cast');
    await user.click(await screen.findByRole('menuitem', { name: 'FACE_INDEXES.ERASE' }));
    const dialog = await screen.findByRole('dialog');
    return { user, dialog };
  }

  it('shows the identity and face counts that go with the index', async () => {
    const { dialog } = await openErase();
    expect(
      within(dialog).getByText('FACE_INDEXES.ERASE_WARNING:{"identities":12,"faces":37}')
    ).toBeInTheDocument();
  });

  it('stays disabled until the slug is retyped exactly AND acknowledged', async () => {
    const { user, dialog } = await openErase();
    const confirm = within(dialog).getByTestId('face-index-erase-confirm');
    expect(confirm).toBeDisabled();

    await user.type(within(dialog).getByRole('textbox'), 'cast');
    expect(confirm).toBeDisabled();

    await user.click(within(dialog).getByRole('checkbox'));
    expect(confirm).toBeEnabled();

    await user.click(confirm);
    expect(mockRequestErasure).toHaveBeenCalledTimes(1);
    expect(mockRequestErasure.mock.calls[0][0]).toEqual({ indexSlug: 'cast' });
  });

  it('a near-miss slug does not enable the button', async () => {
    const { user, dialog } = await openErase();
    await user.type(within(dialog).getByRole('textbox'), 'Cast');
    await user.click(within(dialog).getByRole('checkbox'));
    expect(within(dialog).getByTestId('face-index-erase-confirm')).toBeDisabled();
  });

  it('never offers erase on the default index', async () => {
    const user = userEvent.setup();
    render(<FaceIndexesPage tenantId="t-1" />, { wrapper: wrapper() });
    await openRowMenu(user, 'Default');
    expect(
      await screen.findByRole('menuitem', { name: 'common:ACTIONS.EDIT' })
    ).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'FACE_INDEXES.ERASE' })).not.toBeInTheDocument();
  });
  it('prefers terminal erasure data over a refetch error and offers no retry', () => {
    mockUseErasure.mockReturnValue({
      data: {
        erasureJobId: 'erase-1',
        collectionId: CAST.collectionId,
        status: 'failed',
        stepCounts: {},
        startedAt: '2026-01-01T00:00:00Z',
        updatedAt: '2026-01-01T00:01:00Z',
        completedAt: '',
      },
      isError: false,
      isRefetchError: true,
      isFetching: false,
      refetch: mockRetryErasure,
    });
    render(
      <EraseFaceIndexDialog
        tenantId="t-1"
        index={{ ...CAST, status: 'erasing' }}
        onClose={vi.fn()}
      />,
      { wrapper: wrapper() }
    );

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('FACE_INDEXES.ERASURE.TERMINAL_STATUS');
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(within(alert).queryByRole('button')).not.toBeInTheDocument();
    expect(mockRetryErasure).not.toHaveBeenCalled();
  });

  it.each([undefined, 'unexpected'])(
    'treats a missing or unknown erasure status as recoverable: %s',
    async (status) => {
      const user = userEvent.setup();
      mockUseErasure.mockReturnValue({
        data: { status, stepCounts: {} },
        isError: false,
        isRefetchError: false,
        isFetching: false,
        refetch: mockRetryErasure,
      });
      render(
        <EraseFaceIndexDialog
          tenantId="t-1"
          index={{ ...CAST, status: 'erasing' }}
          onClose={vi.fn()}
        />,
        { wrapper: wrapper() }
      );

      const alert = screen.getByRole('alert');
      expect(alert).toHaveTextContent('FACE_INDEXES.ERASURE.STATUS_UNAVAILABLE');
      expect(screen.queryByRole('status')).not.toBeInTheDocument();
      await user.click(within(alert).getByRole('button', { name: 'common:ACTIONS.RETRY' }));
      expect(mockRetryErasure).toHaveBeenCalledOnce();
    }
  );

  it('shows an accessible polling error with an explicit retry after a refetch fails', async () => {
    const user = userEvent.setup();
    mockUseErasure.mockReturnValue({
      data: { status: 'running', stepCounts: {} },
      isError: false,
      isRefetchError: true,
      isFetching: false,
      refetch: mockRetryErasure,
    });
    render(
      <EraseFaceIndexDialog
        tenantId="t-1"
        index={{ ...CAST, status: 'erasing' }}
        onClose={vi.fn()}
      />,
      { wrapper: wrapper() }
    );

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('FACE_INDEXES.ERASURE.STATUS_UNAVAILABLE');
    await user.click(within(alert).getByRole('button', { name: 'common:ACTIONS.RETRY' }));
    expect(mockRetryErasure).toHaveBeenCalledOnce();
  });
});

describe('sanitizeIndexSlug mirrors the backend', () => {
  it.each([
    ['Cast', 'cast'],
    ['  crew members  ', 'crewmembers'],
    ['--news.desk--', 'news.desk'],
    ['UPPER_case-1.2', 'upper_case-1.2'],
    ['!!!', ''],
    ['a'.repeat(40), 'a'.repeat(32)],
  ])('%j → %j', (raw, expected) => {
    expect(sanitizeIndexSlug(raw)).toBe(expected);
  });
});

/** Open the row-actions menu on the grid row whose name cell reads `name`. */
async function openRowMenu(user: ReturnType<typeof userEvent.setup>, name: string) {
  const row = screen.getByText(name).closest('tr');
  if (!row) throw new Error(`no grid row for ${name}`);
  const trigger = within(row).getByRole('button');
  await user.click(trigger);
}
