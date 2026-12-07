/**
 * Prompts catalog page.
 *
 * Lists prompts in the shared data grid (server/cursor mode) with the v2 facet
 * filters — category, input/output modality, and a single capability facet.
 *
 * The filters are deliberately modality- and capability-shaped rather than
 * provider-shaped: a caller asks "what consumes video?", never "what is
 * a Bedrock prompt?" — the destination belongs to the Models Service, so a prompt
 * row has nothing to say about it.
 */

import { useCallback, useMemo, useState } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { motion } from 'framer-motion';
import { Plus, Copy, Archive, ArchiveRestore } from 'lucide-react';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useI18n } from '@/i18n';
import { Button, Chip, Input, Select, SelectItem, toast } from '@/shared/components/ui/primitives';
import {
  DataGrid,
  useDataGrid,
  useInfiniteListAdapter,
  type DataGridColumnDef,
  type RowAction,
} from '@/shared/components/ui/data-grid';
import {
  useArchivePrompt,
  useCreatePrompt,
  useDuplicatePrompt,
  usePromptsInfinite,
  useRestorePrompt,
} from './api';
import { usePromptPermissions } from './hooks/usePromptPermissions';
import { formatDate } from './utils/format';
import {
  CAPABILITY_FACETS,
  capabilityLabelKey,
  categoryLabelKey,
  INPUT_MODALITIES,
  inputModalityLabelKey,
  OUTPUT_MODALITIES,
  outputModalityLabelKey,
  PROMPT_CATEGORIES,
} from './utils/labels';
import type {
  CapabilityFacet,
  CreatePromptInput,
  InputModality,
  OutputModality,
  Prompt,
  PromptCategory,
  PromptFilters,
  PromptSort,
  PromptStatus,
} from './types';
import { CreatePromptDialog } from './components/CreatePromptDialog';
import { DuplicatePromptDialog } from './components/DuplicatePromptDialog';
import { ArchivePromptDialog } from './components/ArchivePromptDialog';

/**
 * All four v2 lifecycle states.
 *
 * `draft` is the state a prompt sits in before its first publish, and `deprecated`
 * is set by the service when every published version is deprecated — neither existed
 * in v1, and treating them as "active" hid exactly the prompts an author needs to
 * find.
 */
const STATUS_CLASSES: Record<PromptStatus, string> = {
  draft: 'bg-status-info-bg text-status-info-text',
  active: 'bg-status-success-bg text-status-success-text',
  deprecated: 'bg-status-warning-bg text-status-warning-text',
  archived: 'bg-surface text-text-secondary',
};

const STATUS_KEYS: Record<PromptStatus, string> = {
  draft: 'STATUS.DRAFT',
  active: 'STATUS.ACTIVE',
  deprecated: 'STATUS.DEPRECATED',
  archived: 'STATUS.ARCHIVED',
};

interface FilterOption {
  id: string;
  label: string;
}

/** Sentinel for "no facet filter" — `Select` needs a key, and `''` is not one. */
const ANY = '__any__';

export function PromptsCatalogPage() {
  const { t } = useI18n(['prompts', 'common']);
  const navigate = useNavigate();
  const { canCreate, canDelete } = usePromptPermissions();

  const [search, setSearch] = useState('');
  // Default to "any" (backend excludes archived unless asked): a just-created
  // prompt is status `draft`, and a default of 'active' made it vanish from the
  // catalog the moment the author navigated back.
  const [status, setStatus] = useState<PromptStatus | typeof ANY>(ANY);
  const [owner, setOwner] = useState<'anyone' | 'me'>('anyone');
  const [sort, setSort] = useState<PromptSort>('updatedAt');
  const [category, setCategory] = useState<PromptCategory | typeof ANY>(ANY);
  const [inputModality, setInputModality] = useState<InputModality | typeof ANY>(ANY);
  const [outputModality, setOutputModality] = useState<OutputModality | typeof ANY>(ANY);
  const [capability, setCapability] = useState<CapabilityFacet | typeof ANY>(ANY);

  // Debounce the search box into the query filter. Delay comes from deployment
  // config via the shared hook — see `useDebouncedValue`.
  const debouncedQ = useDebouncedValue(search.trim());

  const filters = useMemo<PromptFilters>(
    () => ({
      q: debouncedQ || undefined,
      status: status === ANY ? undefined : status,
      owner: owner === 'me' ? 'me' : undefined,
      sort,
      category: category === ANY ? undefined : category,
      inputModality: inputModality === ANY ? undefined : inputModality,
      outputModality: outputModality === ANY ? undefined : outputModality,
      capability: capability === ANY ? undefined : capability,
    }),
    [debouncedQ, status, owner, sort, category, inputModality, outputModality, capability]
  );

  const [showCreate, setShowCreate] = useState(false);
  const [duplicateTarget, setDuplicateTarget] = useState<Prompt | null>(null);
  const [archiveTarget, setArchiveTarget] = useState<Prompt | null>(null);

  const createMutation = useCreatePrompt();
  const duplicateMutation = useDuplicatePrompt();
  const archiveMutation = useArchivePrompt();
  const restoreMutation = useRestorePrompt();

  const goToDetail = useCallback(
    (promptId: string) => {
      navigate({
        to: '/workflows/prompts/$promptId' as string,
        params: { promptId } as Record<string, string>,
      });
    },
    [navigate]
  );

  const handleCreate = useCallback(
    (input: CreatePromptInput) => {
      createMutation.mutate(input, {
        onSuccess: (prompt) => {
          setShowCreate(false);
          toast.success(t('TOAST.CREATE_SUCCESS'));
          goToDetail(prompt.promptId);
        },
        onError: () => toast.error(t('TOAST.CREATE_FAILED')),
      });
    },
    [createMutation, goToDetail, t]
  );

  const handleDuplicate = useCallback(
    (name: string) => {
      if (!duplicateTarget) return;
      duplicateMutation.mutate(
        { promptId: duplicateTarget.promptId, name },
        {
          onSuccess: () => {
            setDuplicateTarget(null);
            toast.success(t('TOAST.DUPLICATE_SUCCESS'));
          },
          onError: () => toast.error(t('TOAST.DUPLICATE_FAILED')),
        }
      );
    },
    [duplicateTarget, duplicateMutation, t]
  );

  const handleArchive = useCallback(() => {
    if (!archiveTarget) return;
    archiveMutation.mutate(archiveTarget.promptId, {
      onSuccess: () => {
        setArchiveTarget(null);
        toast.success(t('TOAST.ARCHIVE_SUCCESS'));
      },
      onError: () => toast.error(t('TOAST.ARCHIVE_FAILED')),
    });
  }, [archiveTarget, archiveMutation, t]);

  const handleRestore = useCallback(
    (prompt: Prompt) => {
      restoreMutation.mutate(prompt.promptId, {
        onSuccess: () => toast.success(t('TOAST.RESTORE_SUCCESS')),
        onError: () => toast.error(t('TOAST.RESTORE_FAILED')),
      });
    },
    [restoreMutation, t]
  );

  const columns = useMemo<DataGridColumnDef<Prompt>[]>(
    () => [
      {
        id: 'name',
        accessorKey: 'name',
        header: t('CATALOG.COLUMN_NAME'),
        cell: ({ row }) => {
          const prompt = row.original;
          return (
            <div className="min-w-0">
              <div className="truncate font-medium text-text">{prompt.name}</div>
              {prompt.description ? (
                <div className="truncate text-xs text-text-secondary">{prompt.description}</div>
              ) : null}
            </div>
          );
        },
      },
      {
        id: 'category',
        accessorFn: (row) => row.category ?? '',
        header: t('CATALOG.COLUMN_CATEGORY'),
        cell: ({ row }) => (
          <span className="text-sm text-text-secondary">
            {row.original.category ? t(categoryLabelKey(row.original.category)) : '—'}
          </span>
        ),
      },
      {
        id: 'modalities',
        header: t('CATALOG.COLUMN_MODALITIES'),
        cell: ({ row }) => {
          // Input → output reads as the flow the prompt participates in, which is
          // what the facet filters above are actually selecting on.
          const io = row.original.modalityIo;
          const input = io?.input ?? [];
          const output = io?.output ?? [];
          if (input.length === 0 && output.length === 0) {
            return <span className="text-text-secondary">{'—'}</span>;
          }
          return (
            <div className="flex flex-wrap items-center gap-1">
              {input.map((modality) => (
                <Chip key={`in-${modality}`} size="sm" className="bg-surface text-text-secondary">
                  {t(inputModalityLabelKey(modality))}
                </Chip>
              ))}
              <span className="text-xs text-text-secondary">{'→'}</span>
              {output.map((modality) => (
                <Chip key={`out-${modality}`} size="sm" className="bg-primary/15 text-primary">
                  {t(outputModalityLabelKey(modality))}
                </Chip>
              ))}
            </div>
          );
        },
      },
      {
        id: 'capabilities',
        header: t('CATALOG.COLUMN_CAPABILITIES'),
        cell: ({ row }) => {
          const required = CAPABILITY_FACETS.filter(
            (facet) => row.original.capabilityRequirements?.[facet]
          );
          if (required.length === 0) {
            return (
              <span className="text-xs text-text-secondary">{t('CATALOG.NO_CAPABILITIES')}</span>
            );
          }
          return (
            <div className="flex flex-wrap gap-1">
              {required.slice(0, 3).map((facet) => (
                <Chip key={facet} size="sm" className="bg-status-info-bg text-status-info-text">
                  {t(capabilityLabelKey(facet))}
                </Chip>
              ))}
              {required.length > 3 ? (
                <span className="text-xs text-text-secondary">{`+${required.length - 3}`}</span>
              ) : null}
            </div>
          );
        },
      },
      {
        id: 'version',
        header: t('CATALOG.COLUMN_VERSION'),
        cell: ({ row }) => {
          const latest = row.original.latestPublishedVersion;
          return latest ? (
            <span className="font-mono text-xs text-text">
              {t('CATALOG.VERSION_SHORT', { version: latest })}
            </span>
          ) : (
            <span className="text-xs text-text-secondary">{t('CATALOG.UNVERSIONED')}</span>
          );
        },
        meta: { align: 'center' },
      },
      {
        id: 'status',
        accessorKey: 'status',
        header: t('CATALOG.COLUMN_STATUS'),
        cell: ({ row }) => {
          const value = row.original.status;
          return (
            <Chip size="sm" className={STATUS_CLASSES[value] ?? ''}>
              {t(STATUS_KEYS[value] ?? 'STATUS.ACTIVE')}
            </Chip>
          );
        },
      },
      {
        id: 'updatedAt',
        accessorKey: 'updatedAt',
        header: t('CATALOG.COLUMN_UPDATED'),
        cell: ({ row }) => (
          <span className="text-xs text-text-secondary">{formatDate(row.original.updatedAt)}</span>
        ),
      },
      {
        id: '__actions',
        header: '',
        cell: () => null,
        meta: { align: 'right', ariaLabel: t('CATALOG.COLUMN_ACTIONS') },
      },
    ],
    [t]
  );

  const rowActions = useMemo<RowAction<Prompt>[]>(
    () => [
      {
        id: 'duplicate',
        label: t('ACTIONS.DUPLICATE'),
        icon: <Copy size={16} />,
        onAction: (prompt) => setDuplicateTarget(prompt),
        isHidden: () => !canCreate,
      },
      {
        id: 'archive',
        label: t('ACTIONS.ARCHIVE'),
        icon: <Archive size={16} />,
        variant: 'danger',
        onAction: (prompt) => setArchiveTarget(prompt),
        isHidden: (prompt) => !canDelete || prompt.status === 'archived',
      },
      {
        id: 'restore',
        label: t('ACTIONS.RESTORE'),
        icon: <ArchiveRestore size={16} />,
        onAction: (prompt) => handleRestore(prompt),
        isHidden: (prompt) => !canDelete || prompt.status !== 'archived',
      },
    ],
    [t, canCreate, canDelete, handleRestore]
  );

  const listQuery = usePromptsInfinite(filters, { pageSize: 25 });
  const server = useInfiniteListAdapter(listQuery);
  const controller = useDataGrid<Prompt>({
    gridId: 'prompts-catalog',
    columns,
    getRowId: (prompt) => prompt.promptId,
    server,
    features: { sorting: false },
    rowActions,
    rowActionsVariant: 'menu',
    onRowClick: (prompt) => goToDetail(prompt.promptId),
    'aria-label': t('CATALOG.ARIA_LABEL'),
  });

  const statusOptions: FilterOption[] = [
    { id: ANY, label: t('FILTERS.STATUS_ANY') },
    { id: 'draft', label: t('FILTERS.STATUS_DRAFT') },
    { id: 'active', label: t('FILTERS.STATUS_ACTIVE') },
    { id: 'deprecated', label: t('FILTERS.STATUS_DEPRECATED') },
    { id: 'archived', label: t('FILTERS.STATUS_ARCHIVED') },
  ];
  const ownerOptions: FilterOption[] = [
    { id: 'anyone', label: t('FILTERS.OWNER_ANYONE') },
    { id: 'me', label: t('FILTERS.OWNER_ME') },
  ];
  const sortOptions: FilterOption[] = [
    { id: 'updatedAt', label: t('FILTERS.SORT_UPDATED') },
    { id: 'createdAt', label: t('FILTERS.SORT_CREATED') },
    { id: 'name', label: t('FILTERS.SORT_NAME') },
  ];
  const categoryOptions: FilterOption[] = [
    { id: ANY, label: t('FILTERS.CATEGORY_ANY') },
    ...PROMPT_CATEGORIES.map((value) => ({ id: value, label: t(categoryLabelKey(value)) })),
  ];
  const inputModalityOptions: FilterOption[] = [
    { id: ANY, label: t('FILTERS.MODALITY_ANY') },
    ...INPUT_MODALITIES.map((value) => ({ id: value, label: t(inputModalityLabelKey(value)) })),
  ];
  const outputModalityOptions: FilterOption[] = [
    { id: ANY, label: t('FILTERS.MODALITY_ANY') },
    ...OUTPUT_MODALITIES.map((value) => ({ id: value, label: t(outputModalityLabelKey(value)) })),
  ];
  const capabilityOptions: FilterOption[] = [
    { id: ANY, label: t('FILTERS.CAPABILITY_ANY') },
    ...CAPABILITY_FACETS.map((value) => ({ id: value, label: t(capabilityLabelKey(value)) })),
  ];

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="space-y-6 p-6"
    >
      <div
        className="flex flex-wrap items-start justify-between gap-4"
        data-onboarding="prompts-header"
      >
        <div>
          <h1 className="text-2xl font-bold text-text">{t('TITLE')}</h1>
          <p className="mt-1 text-text-secondary">{t('DESC')}</p>
        </div>
        {canCreate ? (
          <Button
            variant="primary"
            size="sm"
            onPress={() => setShowCreate(true)}
            aria-label={t('CATALOG.CREATE')}
          >
            <Plus className="mr-1 h-4 w-4" />
            {t('CATALOG.CREATE')}
          </Button>
        ) : null}
      </div>

      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-[220px] flex-1">
          <Input
            placeholder={t('CATALOG.SEARCH_PLACEHOLDER')}
            value={search}
            onChange={setSearch}
            aria-label={t('CATALOG.SEARCH_PLACEHOLDER')}
          />
        </div>
        <Select<FilterOption>
          label={t('FILTERS.STATUS')}
          items={statusOptions}
          selectedKey={status}
          onSelectionChange={(key) => setStatus(key as PromptStatus | typeof ANY)}
          className="min-w-[140px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select<FilterOption>
          label={t('FILTERS.CATEGORY')}
          items={categoryOptions}
          selectedKey={category}
          onSelectionChange={(key) => setCategory(key as PromptCategory | typeof ANY)}
          className="min-w-[150px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select<FilterOption>
          label={t('FILTERS.INPUT_MODALITY')}
          items={inputModalityOptions}
          selectedKey={inputModality}
          onSelectionChange={(key) => setInputModality(key as InputModality | typeof ANY)}
          className="min-w-[140px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select<FilterOption>
          label={t('FILTERS.OUTPUT_MODALITY')}
          items={outputModalityOptions}
          selectedKey={outputModality}
          onSelectionChange={(key) => setOutputModality(key as OutputModality | typeof ANY)}
          className="min-w-[140px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select<FilterOption>
          label={t('FILTERS.CAPABILITY')}
          items={capabilityOptions}
          selectedKey={capability}
          onSelectionChange={(key) => setCapability(key as CapabilityFacet | typeof ANY)}
          className="min-w-[170px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select<FilterOption>
          label={t('FILTERS.OWNER')}
          items={ownerOptions}
          selectedKey={owner}
          onSelectionChange={(key) => setOwner(key as 'anyone' | 'me')}
          className="min-w-[140px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Select<FilterOption>
          label={t('FILTERS.SORT')}
          items={sortOptions}
          selectedKey={sort}
          onSelectionChange={(key) => setSort(key as PromptSort)}
          className="min-w-[160px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
      </div>

      <DataGrid controller={controller} />

      <CreatePromptDialog
        isOpen={showCreate}
        isPending={createMutation.isPending}
        onClose={() => setShowCreate(false)}
        onSubmit={handleCreate}
      />
      {duplicateTarget ? (
        <DuplicatePromptDialog
          isPending={duplicateMutation.isPending}
          sourceName={duplicateTarget.name}
          onClose={() => setDuplicateTarget(null)}
          onSubmit={handleDuplicate}
        />
      ) : null}
      <ArchivePromptDialog
        isOpen={archiveTarget !== null}
        isPending={archiveMutation.isPending}
        promptName={archiveTarget?.name ?? ''}
        onClose={() => setArchiveTarget(null)}
        onConfirm={handleArchive}
      />
    </motion.div>
  );
}
