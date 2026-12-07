/**
 * The management list's columns — the mockup's six, in its order.
 *
 * Built as a factory taking `t`, matching `settings/teams/teams-columns.tsx`: the columns
 * are data, so they are memoized by the caller and never rebuilt per render.
 *
 * ## Status and "Consumers see" are two columns and must stay two
 *
 * They disagree for two of the five statuses — an archived view resolves to the platform
 * default, an unpublished draft resolves to the generic fallback — and that
 * disagreement is what "resolution truth" means. A single merged column would hide
 * the one thing an admin cannot get anywhere else.
 */

import { Chip } from '@/shared/components/ui/primitives';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import type { ViewOverviewItem } from '../api/overview';
import {
  consumersSeeLabelKey,
  consumersSeeTone,
  updateAvailabilityShownInList,
  flagIsCounted,
  flagLabelKey,
  flagVariant,
  sourceUpdateAvailabilityChipKey,
  sourceUpdateAvailabilityVariant,
  sourceLabelKey,
  statusLabelKey,
  statusVariant,
  statusVersion,
  wizardChip,
} from '../model/viewsList';

/** The repo's translation callable, narrowed to what these cells use. */
type TFn = (key: string, options?: Record<string, unknown>) => string;

/** The em-dash the mockup uses for every "nothing here" cell. */
const NONE = '—';

/**
 * The View cell: display name over the type id and origin.
 *
 * A type the catalog does not know renders its ID as the name and says so, rather than
 * rendering a blank cell — the row is listed precisely because an admin needs to see it.
 */
function ViewCell({ item, t }: { item: ViewOverviewItem; t: TFn }) {
  return (
    <div className="flex flex-col gap-0.5 min-w-0">
      <span className="font-semibold text-[var(--color-text)] truncate">
        {item.displayName ?? item.entityTypeId}
      </span>
      <span className="text-xs text-[var(--color-text-secondary)] truncate">
        {item.typePresent
          ? item.entityTypeId
          : t('entities:VIEW_BUILDER.LIST.TYPE_MISSING', { id: item.entityTypeId })}
      </span>
    </div>
  );
}

/**
 * The Status cell: the lifecycle chip, plus a secondary draft chip when a draft rides
 * alongside a published view.
 *
 * Two chips rather than one combined label, because they are two lifecycle facts with two
 * different versions and the admin acts on them separately.
 */
function StatusCell({ item, t }: { item: ViewOverviewItem; t: TFn }) {
  const version = statusVersion(item);
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <Chip size="sm" variant={statusVariant(item.status)}>
        {t(`entities:${statusLabelKey(item.status)}`, { version: version ?? '' })}
      </Chip>
      {item.status === 'published' && item.hasDraft ? (
        <Chip size="sm" variant="warning">
          {t('entities:VIEW_BUILDER.LIST.STATUS.DRAFT_IN_PROGRESS', {
            version: item.draftNextVersion ?? '',
          })}
        </Chip>
      ) : null}
    </div>
  );
}

/**
 * The Source cell: how the view came to exist, the template it came from, and its currency.
 *
 * Currency was absent from this column at first because the value was unknowable — no
 * bulk currency read existed, and a column reading "unavailable" on every row is noise. The
 * read exists now, so the chip renders — but {@link updateAvailabilityShownInList} keeps `none` and
 * `unknown` silent for the original reason: a locally authored view has no source to be
 * current with, and a failed read has nothing to say that is not misleading at chip length.
 */
function SourceCell({ item, t }: { item: ViewOverviewItem; t: TFn }) {
  const labelKey = sourceLabelKey(item);
  if (labelKey === null) {
    return <span className="text-[var(--color-text-secondary)]">{NONE}</span>;
  }
  return (
    <div className="flex flex-col gap-0.5 min-w-0 text-xs text-[var(--color-text-secondary)]">
      <span className="truncate">{t(`entities:${labelKey}`)}</span>
      {item.sourceTemplate ? (
        <span className="truncate">
          {item.sourceVersion
            ? t('entities:VIEW_BUILDER.LIST.SOURCE.IMPORTED_AT', {
                template: item.sourceTemplate,
                version: item.sourceVersion,
              })
            : item.sourceTemplate}
        </span>
      ) : null}
      {updateAvailabilityShownInList(item.sourceCurrency) ? (
        <span className="mt-0.5">
          <Chip size="sm" variant={sourceUpdateAvailabilityVariant(item.sourceCurrency)}>
            {t(`entities:${sourceUpdateAvailabilityChipKey(item.sourceCurrency)}`)}
          </Chip>
        </span>
      ) : null}
    </div>
  );
}

/** The Consumers-see cell: a dot plus the resolution label. */
function ResolutionCell({ item, t }: { item: ViewOverviewItem; t: TFn }) {
  const tone = consumersSeeTone(item.consumersSee);
  const dot =
    tone === 'success'
      ? 'bg-[var(--status-success-text)]'
      : tone === 'primary'
        ? 'bg-[var(--color-primary)]'
        : 'bg-[var(--color-text-secondary)]';
  return (
    <span className="inline-flex items-center gap-2 whitespace-nowrap">
      <span aria-hidden="true" className={`inline-block w-1.5 h-1.5 rounded-full ${dot}`} />
      <span className="text-xs text-[var(--color-text)]">
        {t(`entities:${consumersSeeLabelKey(item.consumersSee)}`)}
      </span>
    </span>
  );
}

/**
 * The Flags cell.
 *
 * A view the drift plane has NEVER checked renders `—`, not "clean": absent conclusions and
 * clean conclusions are different facts (the row shape is built around the
 * distinction), and the side panel is where the difference is spelled out. Rendering an
 * unchecked view as clean here would be the surface's single most misleading cell.
 */
function FlagsCell({ item, t }: { item: ViewOverviewItem; t: TFn }) {
  const wizard = wizardChip(item);
  if (item.flags.length === 0 && wizard === null) {
    return <span className="text-[var(--color-text-secondary)]">{NONE}</span>;
  }
  return (
    <div className="flex flex-wrap gap-1">
      {/* The wizard chip leads: it is the only chip in this cell an author can act on by
          picking work back up, and it is not a drift conclusion — see `wizardChip`. */}
      {wizard ? (
        <Chip size="sm" variant={wizard.variant} title={t(`entities:${wizard.titleKey}`)}>
          {t(`entities:${wizard.labelKey}`)}
        </Chip>
      ) : null}
      {item.flags.map((flag) => (
        <Chip key={flag.kind} size="sm" variant={flagVariant(flag)} title={flag.message}>
          {t(
            `entities:${flagLabelKey(flag.kind)}`,
            flagIsCounted(flag.kind) ? { count: flag.count ?? 0 } : undefined
          )}
        </Chip>
      ))}
    </div>
  );
}

export function buildViewsListColumns(t: TFn): DataGridColumnDef<ViewOverviewItem>[] {
  return [
    {
      id: 'view',
      accessorFn: (item) => item.displayName ?? item.entityTypeId,
      header: t('entities:VIEW_BUILDER.LIST.COLUMN.VIEW'),
      cell: ({ row }) => <ViewCell item={row.original} t={t} />,
      meta: { width: 260 },
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('entities:VIEW_BUILDER.LIST.COLUMN.STATUS'),
      cell: ({ row }) => <StatusCell item={row.original} t={t} />,
    },
    {
      id: 'source',
      accessorKey: 'generationProvenance',
      header: t('entities:VIEW_BUILDER.LIST.COLUMN.SOURCE'),
      cell: ({ row }) => <SourceCell item={row.original} t={t} />,
      meta: { width: 220 },
    },
    {
      id: 'consumersSee',
      accessorKey: 'consumersSee',
      header: t('entities:VIEW_BUILDER.LIST.COLUMN.CONSUMERS_SEE'),
      cell: ({ row }) => <ResolutionCell item={row.original} t={t} />,
    },
    {
      id: 'flags',
      // Sortable by how much the row hurts, which is the one ordering an admin asks for
      // explicitly — the default order stays alphabetical so rows do not move on their own.
      accessorFn: (item) => (item.needsAttention ? 2 : item.flags.length > 0 ? 1 : 0),
      header: t('entities:VIEW_BUILDER.LIST.COLUMN.FLAGS'),
      cell: ({ row }) => <FlagsCell item={row.original} t={t} />,
      meta: { width: 220 },
    },
  ];
}
