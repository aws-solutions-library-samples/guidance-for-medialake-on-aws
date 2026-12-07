/**
 * TeamsList — teams on the shared data-grid (server mode).
 *
 * Cursor "load more" via `useInfiniteTeams` + `useInfiniteListAdapter`, matching
 * the users and executions lists. Two things this replaces are worth naming:
 *
 * 1. It read `useTeams()`, the factory's SINGLE-page hook, which never sends a
 *    cursor. With the API's 50-item default that showed the first 50 teams and
 *    made every team after them unreachable, with nothing on screen saying so.
 * 2. Loading, error and empty were three early `return`s that replaced the whole
 *    surface — so a filter matching nothing also removed the controls needed to
 *    widen it. They are `stateRenderers` now, rendered inside the grid.
 *
 * Filters are the two the endpoint actually supports (`visibility`,
 * `includeDeleted`). There is deliberately no search box: `GET /teams` has no
 * `q`, and a client-side one over a cursor-paged list would answer "no results"
 * for a team that simply had not loaded.
 *
 * Sorting is absent for the same reason — no column declares `meta.sortField`
 * because the endpoint takes no sort params, so the grid derives every column as
 * unsortable rather than offering a header that reorders only the loaded window.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { z } from 'zod';
import { useQueryClient } from '@tanstack/react-query';
import { AlertCircle, Pencil, Users as TeamsIcon } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Surface, Switch, toast } from '@/shared/components/ui/primitives';
import { FilterBar, FilterField, FilterMultiSelect } from '@/shared/components/filters';
import {
  DataGrid,
  DataGridToolbar,
  EditDialog,
  useDataGrid,
  useInfiniteListAdapter,
  type EditFormConfig,
  type RowAction,
} from '@/shared/components/ui/data-grid';
import { useTeamPermissions } from '@/authorization';
import { patchEntityInLists, restoreLists, snapshotLists } from '@/shared/api';
import { useInfiniteTeams, useUpdateTeam, useTeamPermissionSetCounts, teamKeys } from '../api';
import type { Team, TeamFilters, UpdateTeamInput } from '../types';
import { buildTeamColumns } from './teams-columns';

/**
 * Rows fetched per cursor page. Matches the API's own default and its 1..100 cap
 * (`list_teams.py`), and is larger than one screenful so the virtualizer's
 * prefetch window sits inside a page rather than past its end.
 */
const TEAMS_PAGE_SIZE = 50;

/**
 * Row height at dense density, for the virtualizer's initial estimate.
 *
 * MEASURED in the browser, and this list is genuinely mixed: 45px for a row that
 * shows the Edit kebab (a 32px icon button inside `--dg-pad-y` 0.375rem top and
 * bottom, so a 44px cell) and 36px for one that does not — system teams are
 * read-only, so `isHidden` removes their only row action and `RowActions` renders
 * nothing at all, leaving the 35px status chips as the tallest cell.
 *
 * 45 is the right estimate despite the sample here being mostly 36: the system
 * teams are a fixed handful (the Cognito groups), so any tenant long enough for
 * the estimate to matter is dominated by editable custom teams.
 *
 * Both numbers dropped 8px when `isIconOnly` stopped forcing every icon button to
 * 40px regardless of its `size` prop.
 *
 * Only sizes UNRENDERED rows — the virtualizer measures real ones — so an error
 * shows up as scrollbar drift rather than as a layout bug.
 */
const TEAM_ROW_ESTIMATE = 45;

interface TeamsListProps {
  onSelectTeam: (teamId: string) => void;
  /**
   * Reports how many rows are loaded and whether more remain, so the page
   * heading can show a count without claiming a total: the list is cursor-paged
   * and the API returns no tenant-wide team total.
   */
  onLoadedChange?: (state: { loaded: number; hasMore: boolean }) => void;
}

export function TeamsList({ onSelectTeam, onLoadedChange }: TeamsListProps) {
  const { t } = useI18n(['settings', 'common']);
  const queryClient = useQueryClient();
  const { canUpdate } = useTeamPermissions();
  // Destructure the STABLE mutateAsync (the mutation object identity churns each
  // render) so editConfig's useMemo doesn't recreate every render.
  const { mutateAsync: updateTeamAsync } = useUpdateTeam();
  const [visibility, setVisibility] = useState<string[]>([]);
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const [editing, setEditing] = useState<Team | null>(null);

  // Both are real server params. `visibility: 'all'` is NOT sent — the route
  // would pass the literal through to the repository and match nothing; absent
  // means unfiltered.
  //
  // Sent only when EXACTLY ONE option is selected. The control offers just public
  // and private, so choosing both means "no restriction" — and sending the first of
  // the two would then hide the other, returning fewer teams than the user asked
  // for while both chips read as active.
  const filters = useMemo<TeamFilters>(
    () => ({
      ...(visibility.length === 1 ? { visibility: visibility[0] as 'public' | 'private' } : {}),
      ...(includeDeleted ? { includeDeleted: true } : {}),
    }),
    [visibility, includeDeleted]
  );

  const query = useInfiniteTeams(filters, { pageSize: TEAMS_PAGE_SIZE });
  const server = useInfiniteListAdapter<Team>(query);

  const loaded = server.rows.length;
  const hasMore = Boolean(query.hasNextPage);
  useEffect(() => {
    onLoadedChange?.({ loaded, hasMore });
  }, [loaded, hasMore, onLoadedChange]);

  // Authoritative permission-set counts (reverse lookup) so the Permission Sets
  // column matches the team-detail panel rather than the stale
  // `assignedPermissionSets` legacy field. Scoped to the rows actually loaded.
  const teamIds = useMemo(() => server.rows.map((team) => team.teamId), [server.rows]);
  const { countByTeamId } = useTeamPermissionSetCounts(teamIds);
  // Folded into the ROW (not a column closure) so react-table re-renders the cell
  // when the count arrives.
  const rows = useMemo(
    () =>
      server.rows.map((team) => {
        const count = countByTeamId.get(team.teamId);
        return count === undefined ? team : { ...team, permissionSetCount: count };
      }),
    [server.rows, countByTeamId]
  );
  // Re-wrap the adapter around the enriched rows, keeping every other server
  // field (paging, error, refetch) intact.
  const enrichedServer = useMemo(() => ({ ...server, rows }), [server, rows]);

  const columns = useMemo(() => buildTeamColumns(t), [t]);

  const visibilityOptions = useMemo(
    () => [
      { value: 'public', label: t('TEAMS.VISIBILITY.PUBLIC') },
      { value: 'private', label: t('TEAMS.VISIBILITY.PRIVATE') },
    ],
    [t]
  );

  const rowActions = useMemo<RowAction<Team>[]>(
    () => [
      {
        id: 'edit',
        label: t('common:ACTIONS.EDIT'),
        icon: <Pencil size={16} />,
        onAction: (team) => setEditing(team),
      },
    ],
    [t]
  );

  const editConfig = useMemo<EditFormConfig<Team>>(
    () => ({
      title: t('TEAMS.EDIT_TITLE'),
      schema: z.object({
        name: z.string().trim().min(1).max(255),
        description: z.string().max(1000),
        department: z.string().max(255),
        visibility: z.enum(['public', 'private']),
      }),
      fields: [
        {
          name: 'name',
          label: t('common:LABELS.NAME'),
          type: 'text',
          placeholder: t('TEAMS.NAME_PLACEHOLDER'),
        },
        {
          name: 'description',
          label: t('common:LABELS.DESCRIPTION'),
          type: 'textarea',
          placeholder: t('TEAMS.DESCRIPTION_PLACEHOLDER'),
        },
        {
          name: 'department',
          label: t('common:LABELS.DEPARTMENT'),
          type: 'text',
          placeholder: t('TEAMS.DEPARTMENT_PLACEHOLDER'),
        },
        {
          name: 'visibility',
          label: t('TEAMS.VISIBILITY_LABEL'),
          type: 'select',
          options: [
            { value: 'public', label: t('TEAMS.VISIBILITY.PUBLIC') },
            { value: 'private', label: t('TEAMS.VISIBILITY.PRIVATE') },
          ],
        },
      ],
      getValues: (team) => ({
        name: team.name,
        description: team.description ?? '',
        department: team.department ?? '',
        visibility: team.visibility,
      }),
      onSubmit: async (values, team) => {
        // Optimism via the SHARED list-cache helpers rather than a hand-rolled
        // patch of one flat key. The old version wrote to `teamKeys.list({})`,
        // which a cursor-paged grid no longer reads — the patch would have
        // silently stopped doing anything. These walk every list query under the
        // prefix and handle the paged, flat and single-page shapes alike.
        const listsKey = teamKeys.lists();
        await queryClient.cancelQueries({ queryKey: listsKey });
        const snapshot = snapshotLists(queryClient, listsKey);
        patchEntityInLists<Team>(
          queryClient,
          listsKey,
          team.teamId,
          values as Partial<Team>,
          'teamId'
        );
        try {
          await updateTeamAsync({ id: team.teamId, data: values as UpdateTeamInput });
          toast.success(t('TEAMS.UPDATE_SUCCESS'));
        } catch (e) {
          restoreLists(queryClient, snapshot); // roll back
          toast.error(t('TEAMS.UPDATE_ERROR'));
          throw e; // keep the dialog open so the user can retry
        }
      },
    }),
    [t, queryClient, updateTeamAsync]
  );

  const features = useMemo(() => ({ columnVisibility: true }), []);

  const stateRenderers = useMemo(
    () => ({
      empty: (
        <div className="py-12 text-center">
          <TeamsIcon className="w-12 h-12 text-[var(--color-text-secondary)] mx-auto mb-3 opacity-50" />
          <p className="text-lg font-medium text-[var(--color-text)]">{t('TEAMS.EMPTY_TITLE')}</p>
          <p className="text-sm text-[var(--color-text-secondary)] mt-1">{t('TEAMS.EMPTY_DESC')}</p>
        </div>
      ),
      error: ({ retry }: { error: unknown; retry?: () => void }) => (
        <div className="flex flex-col items-center justify-center py-12 px-4">
          <div className="w-12 h-12 rounded-full bg-danger/10 flex items-center justify-center mb-3">
            <AlertCircle className="w-6 h-6 text-danger" />
          </div>
          <p className="text-[var(--color-text-secondary)] mb-3">
            {t('common:ERRORS.LOAD_FAILED')}
          </p>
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

  const handleRowClick = useCallback((team: Team) => onSelectTeam(team.teamId), [onSelectTeam]);

  const grid = useDataGrid<Team>({
    gridId: 'settings.teams',
    columns,
    getRowId: (team) => team.teamId,
    server: enrichedServer,
    onRowClick: handleRowClick,
    rowActions: canUpdate ? rowActions : undefined,
    rowActionsVariant: 'menu',
    features,
    stateRenderers,
    persistViewState: true,
    virtualizationThreshold: 0,
    infiniteScroll: true,
    rowEstimate: TEAM_ROW_ESTIMATE,
    'aria-label': t('TEAMS.ARIA_LABEL'),
  });

  return (
    <div className="space-y-4">
      {/* Above the card, on the page background — the card begins at the column
          headers, matching the users grid. */}
      <DataGridToolbar controller={grid}>
        <FilterBar>
          <FilterField label={t('TEAMS.VISIBILITY_LABEL')}>
            <FilterMultiSelect
              presentation="field"
              label={t('TEAMS.VISIBILITY_LABEL')}
              emptyValueLabel={t('TEAMS.FILTERS.ALL_VISIBILITIES')}
              options={visibilityOptions}
              value={visibility}
              onChange={setVisibility}
            />
          </FilterField>
          <FilterField label={t('TEAMS.FILTERS.DELETED_LABEL')}>
            {/* Scope, not a filter: it changes which teams exist for this view.
                It is also what makes the Status column meaningful — without it
                every row is active by definition. */}
            <Switch isSelected={includeDeleted} onChange={setIncludeDeleted}>
              {t('TEAMS.FILTERS.SHOW_DELETED')}
            </Switch>
          </FilterField>
        </FilterBar>
      </DataGridToolbar>

      <Surface variant="card">
        <div style={{ ['--dg-virtual-max-height' as string]: 'min(72vh, 64rem)' }}>
          <DataGrid controller={grid} showToolbar={false} />
        </div>
      </Surface>

      <EditDialog row={editing} config={editConfig} onClose={() => setEditing(null)} />
    </div>
  );
}
