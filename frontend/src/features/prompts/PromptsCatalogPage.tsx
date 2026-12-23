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
import type { CreatePromptInput, Prompt, PromptFilters, PromptSort, PromptType } from './types';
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
  const [archived, setArchived] = useState<'active' | 'archived'>('active');
  const [owner, setOwner] = useState<'anyone' | 'me'>('anyone');
  const [sort, setSort] = useState<PromptSort>('updatedAt');
  const [promptType, setPromptType] = useState<PromptType | typeof ANY>(ANY);
  const [worksWith, setWorksWith] = useState('');
  // Debounce the search box into the query filter. Delay comes from deployment
  // config via the shared hook — see `useDebouncedValue`.
  const debouncedQ = useDebouncedValue(search.trim());

  const debouncedWorksWith = useDebouncedValue(worksWith.trim());
  const filters = useMemo<PromptFilters>(
    () => ({
      q: debouncedQ || undefined,
      archived: archived === 'archived' ? true : undefined,
      owner: owner === 'me' ? 'mine' : undefined,
      sort,
      promptType: promptType === ANY ? undefined : promptType,
      worksWith: debouncedWorksWith || undefined,
    }),
    [debouncedQ, archived, owner, sort, promptType, debouncedWorksWith]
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
              <div className="truncate font-medium text-text" title={prompt.name}>
                {prompt.name}
              </div>
              {prompt.description ? (
                <div className="truncate text-xs text-text-secondary" title={prompt.description}>
                  {prompt.description}
                </div>
              ) : null}
            </div>
          );
        },
      },
      {
        id: 'promptType',
        accessorKey: 'promptType',
        header: t('CATALOG.COLUMN_TYPE'),
        cell: ({ row }) => (
          <Chip size="sm" className="bg-status-info-bg text-status-info-text">
            {t(`PROMPT_TYPE.${row.original.promptType.toUpperCase()}`)}
          </Chip>
        ),
      },
      {
        id: 'modalities',
        header: t('CATALOG.COLUMN_MODALITIES'),
        cell: ({ row }) => {
          // Input → produces reads as the flow the prompt participates in.
          const input = row.original.derived?.inputModalities ?? [];
          const produces = row.original.derived?.produces ?? 'text';
          return (
            <div className="flex flex-wrap items-center gap-1">
              {input.map((modality) => (
                <Chip key={`in-${modality}`} size="sm" className="bg-surface text-text-secondary">
                  {t(`VARIABLE_TYPE.${modality.toUpperCase()}`)}
                </Chip>
              ))}
              <span className="text-xs text-text-secondary">{'→'}</span>
              <Chip size="sm" className="bg-primary/15 text-primary">
                {t(`PRODUCES.${produces.toUpperCase()}`)}
              </Chip>
            </div>
          );
        },
      },
      {
        id: 'tags',
        header: t('CATALOG.COLUMN_TAGS'),
        cell: ({ row }) => {
          const tags = row.original.tags ?? [];
          if (tags.length === 0) return <span className="text-xs text-text-secondary">—</span>;
          return (
            <div className="flex flex-wrap gap-1">
              {tags.slice(0, 3).map((tag) => (
                <Chip key={tag} size="sm" className="bg-surface text-text-secondary">
                  {tag}
                </Chip>
              ))}
              {tags.length > 3 ? (
                <span className="text-xs text-text-secondary">{`+${tags.length - 3}`}</span>
              ) : null}
            </div>
          );
        },
      },
      {
        id: 'version',
        header: t('CATALOG.COLUMN_VERSION'),
        cell: ({ row }) => {
          const latest = row.original.latestVersion;
          const labels = Object.keys(row.original.labels ?? {}).filter((l) => l !== 'latest');
          return latest ? (
            <span className="flex flex-wrap items-center gap-1">
              <span className="font-mono text-xs text-text">
                {t('CATALOG.VERSION_SHORT', { version: latest })}
              </span>
              {labels.map((label) => (
                <Chip
                  key={label}
                  size="sm"
                  className="bg-status-success-bg text-status-success-text"
                >
                  {label}
                </Chip>
              ))}
            </span>
          ) : (
            <span className="text-xs text-text-secondary">{t('CATALOG.UNVERSIONED')}</span>
          );
        },
        meta: { align: 'center' },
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
        isHidden: (prompt) => !canDelete || prompt.archived,
      },
      {
        id: 'restore',
        label: t('ACTIONS.RESTORE'),
        icon: <ArchiveRestore size={16} />,
        onAction: (prompt) => handleRestore(prompt),
        isHidden: (prompt) => !canDelete || !prompt.archived,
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

  const archivedOptions: FilterOption[] = [
    { id: 'active', label: t('FILTERS.ARCHIVED_NO') },
    { id: 'archived', label: t('FILTERS.ARCHIVED_YES') },
  ];
  const typeOptions: FilterOption[] = [
    { id: ANY, label: t('FILTERS.TYPE_ANY') },
    { id: 'standard', label: t('PROMPT_TYPE.STANDARD') },
    { id: 'segmentation', label: t('PROMPT_TYPE.SEGMENTATION') },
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
        <div className="w-full min-w-0 flex-1 sm:min-w-[220px]">
          <Input
            placeholder={t('CATALOG.SEARCH_PLACEHOLDER')}
            value={search}
            onChange={setSearch}
            aria-label={t('CATALOG.SEARCH_PLACEHOLDER')}
          />
        </div>
        <Select<FilterOption>
          label={t('FILTERS.TYPE')}
          items={typeOptions}
          selectedKey={promptType}
          onSelectionChange={(key) => setPromptType(key as PromptType | typeof ANY)}
          className="min-w-[150px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <div className="min-w-[180px]">
          <Input
            label={t('FILTERS.WORKS_WITH')}
            placeholder={t('FILTERS.WORKS_WITH_PLACEHOLDER')}
            value={worksWith}
            onChange={setWorksWith}
            size="sm"
          />
        </div>
        <Select<FilterOption>
          label={t('FILTERS.ARCHIVED')}
          items={archivedOptions}
          selectedKey={archived}
          onSelectionChange={(key) => setArchived(key as 'active' | 'archived')}
          className="min-w-[140px]"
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

      {/* A seven-column table cannot compress into a phone; it scrolls sideways at its natural width instead of stacking its text a letter per line. */}
      <div className="overflow-x-auto">
        <div className="min-w-[760px]">
          <DataGrid controller={controller} />
        </div>
      </div>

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
