/**
 * UsersList — tenant users on the shared data-grid (server mode).
 *
 * Cursor "load more" via `useUsersInfinite` + `useInfiniteListAdapter`, matching
 * the executions list. Two things this replaces are worth naming, because both
 * were silent:
 *
 * 1. The page fetched `useUsers()` with no page size, so it showed the API's
 *    default 20 and never followed `nextToken` — every user after the twentieth
 *    was unreachable, with nothing on screen saying so.
 * 2. Search and status filtered the loaded array in the browser. That was only
 *    ever correct because the list was capped at one page; over a paged list it
 *    would answer "no results" for a user who simply had not loaded. They are
 *    now server params (`q`, `status`) against the DynamoDB membership index, so
 *    a filter searches every user in the tenant and `hasMore` stays meaningful.
 *
 * Sorting is deliberately absent: the endpoint has no sort params, so no column
 * declares `meta.sortField` and the grid derives them all unsortable rather than
 * offering a header that would reorder only the loaded window.
 */

import { useCallback, useContext, useEffect, useMemo, useState } from 'react';
import {
  Users as UsersIcon,
  Power,
  PowerOff,
  KeyRound,
  MailPlus,
  Trash2,
  AlertCircle,
  UserCog,
} from 'lucide-react';
import { useI18n } from '@/i18n';
import type { BatchResult } from '../types/users.types';
import { batchOutcome } from '../utils/batchOutcome';
import { Button, Input, Surface, toast } from '@/shared/components/ui/primitives';
import { FilterBar, FilterField, FilterMultiSelect } from '@/shared/components/filters';
import {
  DataGrid,
  DataGridToolbar,
  useDataGrid,
  useInfiniteListAdapter,
  type RowAction,
} from '@/shared/components/ui/data-grid';
import { usePermission, UserContext } from '@/authorization';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import {
  useUsersInfinite,
  USERS_PAGE_SIZE,
  useBatchEnableUsers,
  useBatchDisableUsers,
  useBatchDeleteUsers,
} from '../api';
import { buildUserColumns, isFederatedUser, isPendingUser } from './users-columns';
import { BulkDeleteUsersDialog } from './BulkDeleteUsersDialog';
import type { UserSummary } from '../types/users.types';

/**
 * Row height at dense density, for the virtualizer's initial estimate.
 *
 * 45px, MEASURED in the browser (all rows identical). Two cells tie for tallest
 * at 44px: the row-actions cell (a 32px icon button inside `--dg-pad-y` 0.375rem
 * top and bottom) and the name cell (a 32px avatar). Plus the row's 1px
 * `border-top`.
 *
 * Was 53px while `isIconOnly` forced every icon button to 40px regardless of its
 * `size` prop. Shrinking that to 32px at `size="sm"` took 8px off every row here;
 * going lower would need the avatar to shrink too, since it now ties.
 *
 * Only sizes UNRENDERED rows — the virtualizer measures real ones — so an error
 * shows up as scrollbar drift rather than as a layout bug.
 */
const USER_ROW_ESTIMATE = 45;

interface UsersListProps {
  onToggleStatus: (user: UserSummary) => void;
  onResetPassword: (user: UserSummary) => void;
  onDelete: (user: UserSummary) => void;
  onOpenDetails: (user: UserSummary) => void;
  /** The user id whose enable/disable is in flight, if any. */
  togglingUserId: string | null;
  /**
   * Reports how many rows are loaded and whether more remain, so the page
   * heading can show a count without claiming a total nobody knows: the list is
   * cursor-paged and the API returns no tenant-wide total, so "12" while more
   * pages exist would be a guess.
   */
  onLoadedChange?: (state: { loaded: number; hasMore: boolean }) => void;
}

export function UsersList({
  onToggleStatus,
  onResetPassword,
  onDelete,
  onOpenDetails,
  togglingUserId,
  onLoadedChange,
}: UsersListProps) {
  const { t } = useI18n(['settings', 'common']);
  const { can } = usePermission();
  const currentUserId = useContext(UserContext)?.userId ?? '';
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState<string[]>([]);
  const [bulkDeleteIds, setBulkDeleteIds] = useState<string[] | null>(null);

  // The same capabilities the API checks: enable, disable and reset need
  // users:update, delete needs users:delete. These previously asked for
  // users:activate / users:suspend, which no route checks, so a role granted
  // exactly what the API needs saw no buttons.
  const canUpdate = can('update', 'User');
  const canDelete = can('delete', 'User');
  // The API refuses to delete or disable your own account (409 SELF_TARGET).
  const isSelf = useCallback((user: UserSummary) => user.userId === currentUserId, [currentUserId]);

  // Debounced so typing doesn't fire a request per keystroke; the delay is
  // deployment config, not a constant here. Status is a discrete selection, so it
  // applies immediately.
  const debouncedSearch = useDebouncedValue(search);

  // Single-select semantics on the wire (the API takes one status), but rendered
  // with the shared multi-select control for consistency with the other filter
  // bars — so only the first selection is sent.
  const status = statusFilter[0];

  const query = useUsersInfinite({
    pageSize: USERS_PAGE_SIZE,
    q: debouncedSearch,
    status,
  });
  const server = useInfiniteListAdapter<UserSummary>(query);

  const loaded = server.rows.length;
  const hasMore = Boolean(query.hasNextPage);
  useEffect(() => {
    onLoadedChange?.({ loaded, hasMore });
  }, [loaded, hasMore, onLoadedChange]);

  const columns = useMemo(() => buildUserColumns(t), [t]);

  const statusOptions = useMemo(
    () => [
      { value: 'enabled', label: t('USERS.STATUS_ENABLED') },
      { value: 'disabled', label: t('USERS.STATUS_DISABLED') },
      { value: 'pending', label: t('USERS.STATUS_PENDING') },
    ],
    [t]
  );

  const rowActions = useMemo<RowAction<UserSummary>[]>(
    () => [
      {
        id: 'details',
        label: t('USERS.DETAILS.OPEN'),
        icon: <UserCog size={16} />,
        onAction: onOpenDetails,
      },
      {
        id: 'enable',
        label: t('USERS.ENABLE_USER'),
        icon: <Power size={16} />,
        onAction: onToggleStatus,
        isHidden: (user) => user.enabled || !canUpdate,
        isDisabled: (user) => togglingUserId === user.userId,
      },
      {
        id: 'disable',
        label: t('USERS.DISABLE_USER'),
        icon: <PowerOff size={16} />,
        onAction: onToggleStatus,
        isHidden: (user) => !user.enabled || !canUpdate || isSelf(user),
        isDisabled: (user) => togglingUserId === user.userId,
      },
      {
        id: 'resendInvite',
        label: t('USERS.RESEND_INVITE'),
        icon: <MailPlus size={16} />,
        // Only for accounts that were provisioned but never signed in. The
        // endpoint behind this is the same `reset-password` call as below —
        // Cognito cannot reset a password that was never set, so the service
        // re-issues the invitation instead.
        isHidden: (user) => !canUpdate || !user.enabled || !isPendingUser(user),
        onAction: (user) => onResetPassword(user),
      },
      {
        id: 'resetPassword',
        label: t('USERS.RESET_PASSWORD'),
        icon: <KeyRound size={16} />,
        // Not for disabled accounts (the API refuses) or SSO accounts, whose
        // password lives with the identity provider.
        isHidden: (user) =>
          !canUpdate || !user.enabled || isPendingUser(user) || isFederatedUser(user),
        onAction: (user) => onResetPassword(user),
      },
      {
        id: 'delete',
        label: t('USERS.DELETE_USER'),
        icon: <Trash2 size={16} />,
        variant: 'danger',
        onAction: onDelete,
        isHidden: (user) => !canDelete || isSelf(user),
      },
    ],
    [
      t,
      onOpenDetails,
      onToggleStatus,
      onResetPassword,
      onDelete,
      togglingUserId,
      canUpdate,
      canDelete,
      isSelf,
    ]
  );

  // Bulk enable/disable/delete. These mutations already existed and were exported
  // but wired to nothing — there was no selection UI to drive them.
  const batchEnable = useBatchEnableUsers();
  const batchDisable = useBatchDisableUsers();
  const batchDelete = useBatchDeleteUsers();

  const runBulk = useCallback(
    async (
      ids: Array<string | number>,
      mutate: (userIds: string[]) => Promise<BatchResult>,
      successKey: string
    ) => {
      const userIds = ids.map(String);
      if (userIds.length === 0) return;
      let result: BatchResult;
      try {
        result = await mutate(userIds);
      } catch {
        toast.error(t('USERS.BULK.ERROR'));
        return;
      }
      // A 200 can still carry per-user failures; report what actually happened.
      const outcome = batchOutcome(result, successKey);
      const values = { ...outcome.values };
      if (typeof values.reason === 'string') values.reason = t(values.reason);
      toast[outcome.level](t(outcome.key, values));
    },
    [t]
  );

  const bulkActions = useMemo(() => {
    const actions = [];
    if (canUpdate) {
      actions.push({
        id: 'bulk-enable',
        label: t('USERS.BULK.ENABLE'),
        icon: <Power size={15} aria-hidden="true" />,
        onAction: (ids: Array<string | number>) =>
          runBulk(ids, (userIds) => batchEnable.mutateAsync(userIds), 'USERS.BULK.ENABLED'),
      });
    }
    if (canUpdate) {
      actions.push({
        id: 'bulk-disable',
        label: t('USERS.BULK.DISABLE'),
        icon: <PowerOff size={15} aria-hidden="true" />,
        onAction: (ids: Array<string | number>) =>
          runBulk(ids, (userIds) => batchDisable.mutateAsync(userIds), 'USERS.BULK.DISABLED'),
      });
    }
    if (canDelete) {
      actions.push({
        id: 'bulk-delete',
        label: t('USERS.BULK.DELETE'),
        icon: <Trash2 size={15} aria-hidden="true" />,
        variant: 'danger' as const,
        // Confirms first. Deleting accounts is irreversible and cascades, so it
        // is the one bulk action that does not fire straight off the toolbar.
        onAction: (ids: Array<string | number>) => setBulkDeleteIds(ids.map(String)),
      });
    }
    return actions;
  }, [t, canUpdate, canDelete, runBulk, batchEnable, batchDisable]);

  const features = useMemo(() => ({ selection: 'multiple' as const, columnVisibility: true }), []);

  const stateRenderers = useMemo(
    () => ({
      empty: (
        <div className="py-12 text-center">
          <UsersIcon className="w-12 h-12 text-[var(--color-text-secondary)] mx-auto mb-3 opacity-50" />
          <p className="text-[var(--color-text-secondary)]">{t('USERS.NO_USERS')}</p>
        </div>
      ),
      // Replaces the early `return` this component used to do on failure, which
      // took the toolbar and filters off screen with it — so a failed fetch left
      // no way to change the query that failed.
      error: ({ retry }: { error: unknown; retry?: () => void }) => (
        <div className="flex flex-col items-center justify-center py-12 px-4">
          <div className="w-12 h-12 rounded-full bg-danger/10 flex items-center justify-center mb-3">
            <AlertCircle className="w-6 h-6 text-danger" />
          </div>
          <p className="text-[var(--color-text-secondary)] mb-3">{t('USERS.LOAD_ERROR')}</p>
          {retry && (
            <Button variant="secondary" size="sm" onPress={() => retry()}>
              {t('common:ACTIONS.RETRY')}
            </Button>
          )}
        </div>
      ),
    }),
    [t]
  );

  const grid = useDataGrid<UserSummary>({
    gridId: 'settings.users',
    columns,
    getRowId: (user) => user.userId,
    server,
    rowActions,
    rowActionsVariant: 'menu',
    bulkActions,
    features,
    stateRenderers,
    persistViewState: true,
    // Virtualized from the first row rather than after a threshold: switching
    // scroll containers mid-session moves the list under the reader. `infiniteScroll`
    // then pages off the rendered range, so nobody has to find a "Load more" button.
    virtualizationThreshold: 0,
    infiniteScroll: true,
    rowEstimate: USER_ROW_ESTIMATE,
    'aria-label': t('USERS.ARIA_LABEL'),
  });

  // Drop the selection when the filters change. These filters are consumer-owned
  // and bypass the grid's own clear-on-filter path, so without this a selection
  // could outlive the rows it referenced and a bulk action would act on ids that
  // are no longer on screen.
  useEffect(() => {
    if (grid.selection.count > 0) {
      toast.info(t('USERS.BULK.SELECTION_CLEARED'));
    }
    grid.selection.clear();
    // `grid.selection.clear` is stable; the filter values are the signal.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debouncedSearch, status]);

  const handleBulkDeleteConfirm = useCallback(async () => {
    const ids = bulkDeleteIds ?? [];
    setBulkDeleteIds(null);
    await runBulk(ids, (userIds) => batchDelete.mutateAsync(userIds), 'USERS.BULK.DELETED');
    grid.selection.clear();
  }, [bulkDeleteIds, runBulk, batchDelete, grid.selection]);

  return (
    <div className="space-y-4">
      {/* Above the card, not inside it: the header is page chrome, so it stays on
          the page background and the card begins at the column headers. */}
      <DataGridToolbar controller={grid}>
        <FilterBar>
          <FilterField label={t('USERS.FILTERS.SEARCH_LABEL')} width="grow">
            <Input
              aria-label={t('USERS.FILTERS.SEARCH_LABEL')}
              placeholder={t('USERS.FILTERS.SEARCH_PLACEHOLDER')}
              value={search}
              onChange={(v) => setSearch(v)}
            />
          </FilterField>
          <FilterField label={t('USERS.FILTERS.STATUS_LABEL')}>
            <FilterMultiSelect
              presentation="field"
              label={t('USERS.FILTERS.STATUS_LABEL')}
              emptyValueLabel={t('USERS.FILTERS.ALL_STATUSES')}
              options={statusOptions}
              value={statusFilter}
              onChange={setStatusFilter}
            />
          </FilterField>
        </FilterBar>
      </DataGridToolbar>

      <Surface variant="card">
        <div style={{ ['--dg-virtual-max-height' as string]: 'min(72vh, 64rem)' }}>
          <DataGrid controller={grid} showToolbar={false} />
        </div>
      </Surface>

      <BulkDeleteUsersDialog
        isOpen={bulkDeleteIds !== null}
        count={bulkDeleteIds?.length ?? 0}
        isPending={batchDelete.isPending}
        onClose={() => setBulkDeleteIds(null)}
        onConfirm={handleBulkDeleteConfirm}
      />
    </div>
  );
}
