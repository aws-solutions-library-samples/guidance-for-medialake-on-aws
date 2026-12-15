/**
 * ModelCatalogList — the synced provider-model catalog on the shared data grid
 * (server mode).
 *
 * Used twice:
 *   - the "Models" tab (global — every model from every provider), and
 *   - `ProviderDetail` (scoped via `providerId` — per-provider model search).
 *
 * Search, the facet filters (provider / status / access / capability / input /
 * output modality), and the inline column sorts are ALL server-side: they serialize
 * into `q`, facet params, and `sort_by`/`sort_order` on
 * `GET /models/provider-models` (or `/providers/{id}/models`), so a sort or a
 * search refetches from the backend rather than reordering the loaded window.
 * Pagination is cursor-based "load more" through the grid's server adapter.
 */

import { useMemo, useState } from 'react';
import type { SortingState } from '@tanstack/react-table';
import { FlaskConical } from 'lucide-react';
import { useI18n } from '@/i18n';
import { TrainsOnInputChip } from './TrainsOnInputChip';
import { HuggingFaceTrustBadge } from './HuggingFaceProviderCard';
import { Badge, Chip, Input, Select, SelectItem, Surface } from '@/shared/components/ui/primitives';
import {
  DataGrid,
  serverSortParams,
  useDataGrid,
  useInfiniteListAdapter,
  type DataGridColumnDef,
  type RowAction,
  type SortableColumnLike,
} from '@/shared/components/ui/data-grid';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { formatDate } from '@/features/asset-detail/utils/metadata-formatters';
import { useProviderModelFacets, useProviderModelsInfinite } from '../api';
import { ModelStatusBadge } from './ModelStatusBadge';
import { TestModelDialog } from './TestModelDialog';
import { catalogDetailParts } from '../utils/catalog';
import { usePermission } from '@/authorization';
import { modelProviderLabel, providerTypeLabel } from '../utils/providerTypeLabel';
import type {
  Capability,
  ModelAccess,
  ModelStatus,
  ProviderModel,
  ProviderModelFilters,
  ProviderModelSortField,
} from '../types';

/** Sentinel for "no filter" — `Select` needs a key, and `''` is not one. */
const ANY = '__any__';

const CAPABILITIES: Capability[] = [
  'chat',
  'embed',
  'image',
  'audio',
  'video',
  'transcribe',
  'vision',
  'segment',
  'upscale',
];
const STATUSES: ModelStatus[] = ['active', 'preview', 'deprecated', 'removed'];
const ACCESSES: ModelAccess[] = ['enabled', 'request_access'];
const INPUT_MODALITIES = ['text', 'image', 'video', 'audio', 'document'];
const OUTPUT_MODALITIES = ['text', 'image', 'video', 'audio', 'embedding'];

/**
 * Translate the grid's sort state into the catalog's sort filters.
 *
 * The column→field mapping lives on each column's `meta.sortField` (which is also
 * what makes the column sortable at all), so there is no separate lookup table to
 * keep in step. `satisfies ProviderModelSortField` on each of those declarations is
 * what makes the `ProviderModelSortField` narrowing here sound.
 */
function sortToParams(
  sorting: SortingState,
  columns: readonly SortableColumnLike[]
): Pick<ProviderModelFilters, 'sortBy' | 'sortOrder'> {
  const sort = serverSortParams<ProviderModelSortField>(sorting, columns);
  if (!sort) return {};
  return { sortBy: sort.field, sortOrder: sort.order };
}

interface FilterOption {
  id: string;
  label: string;
}

interface ModelCatalogListProps {
  /** Scope to one provider (the provider detail screen). Omit for the global Models tab. */
  providerId?: string;
}

export function ModelCatalogList({ providerId }: ModelCatalogListProps) {
  const { t } = useI18n(['workflows', 'common']);

  const [search, setSearch] = useState('');
  const [provider, setProvider] = useState<string>(ANY);
  const [modelProvider, setModelProvider] = useState<string>(ANY);
  const [status, setStatus] = useState<ModelStatus | typeof ANY>(ANY);
  const [access, setAccess] = useState<ModelAccess | typeof ANY>(ANY);
  const [capability, setCapability] = useState<Capability | typeof ANY>(ANY);
  const [inputModality, setInputModality] = useState<string>(ANY);
  const [outputModality, setOutputModality] = useState<string>(ANY);
  const [sorting, setSorting] = useState<SortingState>([]);
  const [testTarget, setTestTarget] = useState<ProviderModel | null>(null);

  const debouncedSearch = useDebouncedValue(search);

  // Filter options come from the catalog itself, scoped to this provider when
  // the grid is embedded in the provider screen.
  const { data: facets } = useProviderModelFacets(providerId);

  // Declared before `filters`: the sort->params translation reads `meta.sortField`
  // off these columns, so the column set is an input to the query key.
  const columns = useMemo<DataGridColumnDef<ProviderModel>[]>(
    () => [
      {
        id: 'model',
        accessorKey: 'modelName',
        header: t('AI_MODELS.MODELS.COLUMN_MODEL'),
        cell: ({ row }) => {
          const details = catalogDetailParts(row.original, t).join(' · ');
          return (
            <div className="min-w-0">
              {/*
                `title` on BOTH lines, not just the id.
                Only the id line carried one, so a truncated display name was
                unrecoverable. That matters most where two models differ only by a
                suffix: Meta ships `muse-spark-1.3` and `muse-spark-1.3-contributor`,
                which are priced 12.5x apart on input tokens and whose contributor tier
                grants the provider permission to train on prompts and completions. At
                1280-1440px both rendered as `muse-spark-1...`, so the tier — a cost AND
                data-governance choice — was invisible at the point of selection.
              */}
              <div
                className="truncate font-medium text-text"
                title={row.original.modelName || row.original.providerModelId}
              >
                {row.original.modelName || row.original.providerModelId}
              </div>
              <div
                className="truncate font-mono text-xs text-text-secondary"
                title={row.original.providerModelId}
              >
                {row.original.providerModelId}
              </div>
              {/*
                Provider details (category · credits/min · max duration) get their
                own truncating row with a `title`, for the same reasons as the two
                lines above: inline beside the name they would squeeze it, and a
                truncated rate with no tooltip is a price nobody can read.
              */}
              {details && (
                <div className="truncate text-xs text-text-secondary" title={details}>
                  {details}
                </div>
              )}
              {/*
                Its own row, NOT inline beside the name.
                Inline, the chip was `shrink-0` next to a name whose `truncate` sets
                `overflow:hidden` — which drops that item's automatic flex minimum to
                zero. The name absorbed the entire width deficit and collapsed to
                nothing, so a contributor row rendered as the chip alone with no model
                name at all: worse than the truncation this set out to fix, and only
                visible by looking at a screenshot rather than at the DOM, where both
                nodes were present and the chip reported itself visible.
              */}
              <div className="mt-1 flex flex-wrap gap-1">
                <TrainsOnInputChip trainsOnInput={row.original.trainsOnInput} />
                <HuggingFaceTrustBadge trust={row.original.huggingface?.trust} />
              </div>
            </div>
          );
        },
        meta: { sortField: 'name' satisfies ProviderModelSortField },
      },
      {
        id: 'provider',
        accessorKey: 'providerId',
        header: t('AI_MODELS.FIELDS.INFERENCE_PROVIDER'),
        cell: ({ row }) => (
          <span className="text-sm text-text">{providerTypeLabel(t, row.original.providerId)}</span>
        ),
        meta: { sortField: 'provider_id' satisfies ProviderModelSortField },
      },
      {
        id: 'modelProvider',
        accessorKey: 'providerName',
        header: t('AI_MODELS.FIELDS.MODEL_PROVIDER'),
        cell: ({ row }) => (
          <span className="text-sm text-text-secondary">
            {modelProviderLabel(t, row.original.providerName) || '—'}
          </span>
        ),
        meta: { sortField: 'provider_name' satisfies ProviderModelSortField },
      },
      {
        id: 'modalities',
        header: t('AI_MODELS.MODELS.COLUMN_MODALITIES'),
        cell: ({ row }) => {
          const input = row.original.inputModalities ?? [];
          const output = row.original.outputModalities ?? [];
          if (input.length === 0 && output.length === 0) {
            return <span className="text-text-secondary">{'—'}</span>;
          }
          return (
            <div className="flex flex-wrap items-center gap-1">
              {input.map((m) => (
                <Chip key={`in-${m}`} size="sm" className="bg-surface text-text-secondary">
                  {m}
                </Chip>
              ))}
              <span className="text-xs text-text-secondary">{'→'}</span>
              {output.map((m) => (
                <Chip key={`out-${m}`} size="sm" className="bg-primary/15 text-primary">
                  {m}
                </Chip>
              ))}
            </div>
          );
        },
      },
      {
        id: 'capabilities',
        header: t('AI_MODELS.FIELDS.CAPABILITIES'),
        cell: ({ row }) => {
          const caps = row.original.capabilities ?? [];
          if (caps.length === 0) return <span className="text-text-secondary">{'—'}</span>;
          return (
            <div className="flex flex-wrap gap-1">
              {caps.map((cap) => (
                <Chip key={cap} size="sm" className="bg-status-info-bg text-status-info-text">
                  {t(`AI_MODELS.CAPABILITIES.${cap.toUpperCase()}`)}
                </Chip>
              ))}
            </div>
          );
        },
      },
      {
        id: 'streaming',
        accessorFn: (r) => r.responseStreamingSupported,
        header: t('AI_MODELS.PROVIDERS.STREAMING'),
        cell: ({ row }) =>
          row.original.responseStreamingSupported ? (
            <Badge variant="default">{t('AI_MODELS.PROVIDERS.STREAMING')}</Badge>
          ) : (
            <span className="text-text-secondary">{'—'}</span>
          ),
        meta: { align: 'center' },
      },
      {
        id: 'status',
        accessorKey: 'status',
        header: t('AI_MODELS.FIELDS.STATUS'),
        cell: ({ row }) => (
          <ModelStatusBadge
            status={row.original.status}
            unsupportedReason={row.original.unsupportedReason}
            access={row.original.access}
          />
        ),
        meta: { sortField: 'status' satisfies ProviderModelSortField },
      },
      {
        id: 'lastSyncedAt',
        accessorKey: 'lastSyncedAt',
        header: t('AI_MODELS.MODELS.COLUMN_LAST_SYNCED'),
        cell: ({ row }) => (
          <span className="text-xs text-text-secondary">
            {row.original.lastSyncedAt ? formatDate(row.original.lastSyncedAt) : '—'}
          </span>
        ),
        meta: { sortField: 'last_synced_at' satisfies ProviderModelSortField },
      },
    ],
    [t]
  );

  const filters = useMemo<ProviderModelFilters>(
    () => ({
      q: debouncedSearch.trim() || undefined,
      providerId: !providerId && provider !== ANY ? provider : undefined,
      modelProvider: modelProvider === ANY ? undefined : modelProvider,
      status: status === ANY ? undefined : status,
      access: access === ANY ? undefined : access,
      capability: capability === ANY ? undefined : capability,
      inputModality: inputModality === ANY ? undefined : inputModality,
      outputModality: outputModality === ANY ? undefined : outputModality,
      ...sortToParams(sorting, columns),
    }),
    [
      debouncedSearch,
      providerId,
      provider,
      modelProvider,
      status,
      access,
      capability,
      inputModality,
      outputModality,
      sorting,
      columns,
    ]
  );

  const query = useProviderModelsInfinite(filters, { providerId, pageSize: 25 });
  const server = useInfiniteListAdapter<ProviderModel>(query);

  // Testing invokes the model (`models:invoke`); a reader without it sees no Test action.
  const { can } = usePermission();
  const mayInvoke = can('invoke', 'Model');
  const rowActions = useMemo<RowAction<ProviderModel>[]>(
    () => [
      {
        id: 'test',
        label: t('AI_MODELS.TEST.ACTION'),
        icon: <FlaskConical size={15} aria-hidden="true" />,
        onAction: (model) => setTestTarget(model),
        isHidden: (model) => model.status === 'removed' || !mayInvoke,
      },
    ],
    [t, mayInvoke]
  );

  const grid = useDataGrid<ProviderModel>({
    gridId: providerId ? `models-catalog.${providerId}` : 'models-catalog',
    columns,
    getRowId: (m) => `${m.providerId}/${m.providerModelId}`,
    server,
    onSortingChange: setSorting,
    rowActions,
    rowActionsVariant: 'menu',
    features: { sorting: true },
    onRowClick: (model) => {
      // A removed model 410s on test — the row action is hidden for it too.
      if (model.status !== 'removed' && mayInvoke) setTestTarget(model);
    },
    stateRenderers: {
      empty: (
        <div className="flex flex-col items-center justify-center px-4 py-12">
          <p className="max-w-md text-center text-sm text-text-secondary">
            {t('AI_MODELS.MODELS.EMPTY')}
          </p>
        </div>
      ),
    },
    // The catalog is long (hundreds of models per provider) and pages are
    // cursor-fetched, so the grid is virtualized from the first row and pulls
    // the next page as the user scrolls — one continuous scroller with no
    // "Load more" press, and no body swap partway down the list.
    virtualizationThreshold: 0,
    infiniteScroll: true,
    'aria-label': t('AI_MODELS.MODELS.ARIA_LABEL'),
  });

  const statusOptions: FilterOption[] = [
    { id: ANY, label: t('AI_MODELS.MODELS.FILTER_ANY_STATUS') },
    ...STATUSES.map((s) => ({ id: s, label: t(`AI_MODELS.STATUS.${s.toUpperCase()}`) })),
  ];
  const accessOptions: FilterOption[] = [
    { id: ANY, label: t('AI_MODELS.MODELS.FILTER_ANY_ACCESS') },
    ...ACCESSES.map((a) => ({ id: a, label: t(`AI_MODELS.ACCESS.${a.toUpperCase()}`) })),
  ];
  const capabilityOptions: FilterOption[] = [
    { id: ANY, label: t('AI_MODELS.MODELS.FILTER_ANY_CAPABILITY') },
    ...CAPABILITIES.map((c) => ({ id: c, label: t(`AI_MODELS.CAPABILITIES.${c.toUpperCase()}`) })),
  ];
  const inputModalityOptions: FilterOption[] = [
    { id: ANY, label: t('AI_MODELS.MODELS.FILTER_ANY_MODALITY') },
    ...INPUT_MODALITIES.map((m) => ({ id: m, label: m })),
  ];
  const outputModalityOptions: FilterOption[] = [
    { id: ANY, label: t('AI_MODELS.MODELS.FILTER_ANY_MODALITY') },
    ...OUTPUT_MODALITIES.map((m) => ({ id: m, label: m })),
  ];
  const providerOptions: FilterOption[] = [
    { id: ANY, label: t('AI_MODELS.MODELS.FILTER_ANY_PROVIDER') },
    ...(facets?.inferenceProviders ?? []).map((f) => ({
      id: f.value,
      label: `${providerTypeLabel(t, f.value)} (${f.count})`,
    })),
  ];
  const modelProviderOptions: FilterOption[] = [
    { id: ANY, label: t('AI_MODELS.MODELS.FILTER_ANY_MODEL_PROVIDER') },
    ...(facets?.modelProviders ?? []).map((f) => ({
      id: f.value,
      label: `${modelProviderLabel(t, f.value)} (${f.count})`,
    })),
  ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-[220px] flex-1">
          <Input
            label={t('AI_MODELS.MODELS.SEARCH_LABEL')}
            placeholder={t('AI_MODELS.MODELS.SEARCH_PLACEHOLDER')}
            value={search}
            onChange={setSearch}
            aria-label={t('AI_MODELS.MODELS.SEARCH_PLACEHOLDER')}
          />
        </div>
        {!providerId && (
          <Select<FilterOption>
            label={t('AI_MODELS.FIELDS.INFERENCE_PROVIDER')}
            items={providerOptions}
            selectedKey={provider}
            onSelectionChange={(key) => setProvider(String(key))}
            className="min-w-[170px]"
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        )}
        <Select<FilterOption>
          label={t('AI_MODELS.FIELDS.MODEL_PROVIDER')}
          items={modelProviderOptions}
          selectedKey={modelProvider}
          onSelectionChange={(key) => setModelProvider(String(key))}
          className="min-w-[170px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select<FilterOption>
          label={t('AI_MODELS.FIELDS.STATUS')}
          items={statusOptions}
          selectedKey={status}
          onSelectionChange={(key) => setStatus(key as ModelStatus | typeof ANY)}
          className="min-w-[140px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select<FilterOption>
          label={t('AI_MODELS.FIELDS.ACCESS')}
          items={accessOptions}
          selectedKey={access}
          onSelectionChange={(key) => setAccess(key as ModelAccess | typeof ANY)}
          className="min-w-[150px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select<FilterOption>
          label={t('AI_MODELS.FIELDS.CAPABILITY')}
          items={capabilityOptions}
          selectedKey={capability}
          onSelectionChange={(key) => setCapability(key as Capability | typeof ANY)}
          className="min-w-[150px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select<FilterOption>
          label={t('AI_MODELS.MODELS.FILTER_INPUT_MODALITY')}
          items={inputModalityOptions}
          selectedKey={inputModality}
          onSelectionChange={(key) => setInputModality(String(key))}
          className="min-w-[140px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select<FilterOption>
          label={t('AI_MODELS.MODELS.FILTER_OUTPUT_MODALITY')}
          items={outputModalityOptions}
          selectedKey={outputModality}
          onSelectionChange={(key) => setOutputModality(String(key))}
          className="min-w-[140px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
      </div>

      <Surface variant="card">
        {/* Give the virtualized scroller most of the viewport rather than the
            32rem default — this is the primary content of the tab. */}
        <div style={{ ['--dg-virtual-max-height' as string]: 'min(68vh, 60rem)' }}>
          <DataGrid controller={grid} />
        </div>
      </Surface>

      <TestModelDialog model={testTarget} onClose={() => setTestTarget(null)} />
    </div>
  );
}
