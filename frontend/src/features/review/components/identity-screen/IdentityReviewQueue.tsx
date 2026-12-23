/**
 * IdentityReviewQueue — the identity reviews, one row each, beside the open review.
 *
 * Every row is its own review: the kind of question, its sides (a person by name, a voice
 * cluster as "Speaker N", a face cluster as "Face N"), its score, how long it has waited
 * and who holds it. Tabs pick whose reviews (mine, unassigned, every open one, done) with
 * their counts; one filter picks a family or a single kind; search matches the titles,
 * which carry the sides' names. All of these apply on the server, a page at a time, and
 * the next page loads as the list scrolls.
 *
 * "By person" files the loaded reviews under the people they name, busiest first, with
 * the reviews about nobody named last. A review about two people shows under both; its
 * second row is marked, and J / K visit it once.
 */

import { useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { AudioLines, ChevronDown, ChevronRight, Scale, ScanFace, Search, Type } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { usePermission } from '@/authorization';
import { useAuthUser } from '@/features/auth';
import { useEntity } from '@/features/entities/api';
import { useI18n } from '@/i18n';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import {
  Badge,
  Button,
  Input,
  Segment,
  SegmentedGroup,
  Select,
  SelectItem,
  Skeleton,
  Surface,
  Switch,
} from '@/shared/components/ui/primitives';
import { getInitials } from '@/shared/utils';
import type { IdentityQueueCounts } from '../../api';
import type {
  IdentityProposalGroup,
  IdentityProposalKind,
  IdentityProposalSubject,
  Review,
} from '../../types/review';
import { isTerminalStatus } from '../../utils/decision-logic';
import { clusterNumber, proposalKindLabelKey, proposalPayload } from '../../utils/identity-logic';
import {
  IDENTITY_QUEUE_TABS,
  PROPOSAL_GROUPS,
  UNNAMED_GROUP,
  ageLabel,
  countTotal,
  isRetry,
  kindsInGroup,
  proposalGroupLabelKey,
  proposalGroupOf,
  rowSides,
  sideKey,
  type IdentityQueueTab,
  type PersonGroup,
} from '../../utils/identity-screen';

const ALL = '__all';
const GROUP_PREFIX = 'group:';
const KIND_PREFIX = 'kind:';

const GROUP_ICONS: Record<IdentityProposalGroup, LucideIcon> = {
  voice: AudioLines,
  face: ScanFace,
  name: Type,
  evidence: Scale,
};

type FilterOption = { id: string; label: string; nested: boolean };

/** One side's short name. */
function SideName({ subject }: { subject: IdentityProposalSubject }) {
  const { t } = useI18n('review');
  // A face proposal's person sides carry only the id (the registry writes no name), so
  // the row reads the person's current name, for a reviewer who may read entities.
  const { can } = usePermission();
  const needsRead = Boolean(subject.entityId) && !subject.name && can('read', 'Entity');
  const { data } = useEntity(needsRead ? subject.entityId : null);
  if (subject.clusterId) {
    const number = clusterNumber(subject.clusterId);
    const key = subject.clusterId.startsWith('fc_')
      ? 'IDENTITY_QUEUE.FACE_CLUSTER_LABEL'
      : 'IDENTITY_QUEUE.VOICE_CLUSTER_LABEL';
    return <>{number ? t(key, { number }) : subject.clusterId}</>;
  }
  return <>{subject.name || data?.name || subject.entityId || subject.role}</>;
}

function SideList({
  subjects,
  separator,
}: {
  subjects: readonly IdentityProposalSubject[];
  separator: string;
}) {
  return (
    <>
      {subjects.map((subject, index) => (
        <span key={sideKey(subject, index)}>
          {index > 0 ? separator : null}
          <SideName subject={subject} />
        </span>
      ))}
    </>
  );
}

/** The sides as the flat list shows them: "A ↔ B · context person", or "A / B / C". */
function RowSidesText({ subjects }: { subjects: readonly IdentityProposalSubject[] }) {
  const sides = rowSides(subjects);
  return (
    <>
      <SideList subjects={sides.main} separator={sides.joiner === 'pair' ? ' ↔ ' : ' / '} />
      {sides.extra.length > 0 ? (
        <>
          {' · '}
          <SideList subjects={sides.extra} separator=" · " />
        </>
      ) : null}
    </>
  );
}

function FamilyIcon({ kind }: { kind: IdentityProposalKind }) {
  const Icon = GROUP_ICONS[proposalGroupOf(kind)];
  return (
    <span
      aria-hidden="true"
      className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-[var(--surface-border)] bg-[var(--surface-bg)] text-text-secondary"
    >
      <Icon size={14} />
    </span>
  );
}

function Assignee({ userId }: { userId: string }) {
  const { t } = useI18n('review');
  const authUser = useAuthUser();
  const { resolveUser } = useUserLabels();
  // The chip shows the holder's own initials; the label says "You" for the reader. Drawing
  // initials from the word "You" read as "YO" beside every review the reader held.
  const name = resolveUser(userId);
  const label = t('IDENTITY_SCREEN.ASSIGNED_TO', {
    name: userId === authUser?.id ? t('IDENTITY_SCREEN.YOU') : name,
  });
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className="inline-flex h-4 w-4 items-center justify-center rounded-full border border-[var(--surface-border)] bg-[var(--surface-bg)] text-[8px] font-semibold text-text"
    >
      {getInitials(name, '')}
    </span>
  );
}

interface QueueRowProps {
  review: Review;
  active: boolean;
  onSelect: (reviewId: string) => void;
  /** In a person's group: the person this row is filed under, left out of "with …". */
  groupKey?: string;
  /** A second appearance of a review: the person it is filed under first. */
  alsoUnder?: IdentityProposalSubject | null;
  locale: string;
  /** The time the ages are counted to: read once when the queue mounts, not per render. */
  now: number;
}

function QueueRow({ review, active, onSelect, groupKey, alsoUnder, locale, now }: QueueRowProps) {
  const { t } = useI18n('review');
  const payload = proposalPayload(review);
  if (!payload) return null;
  const terminal = isTerminalStatus(review.status);
  const inPersonGroup = groupKey !== undefined && groupKey !== UNNAMED_GROUP;
  const others = inPersonGroup
    ? payload.subjects.filter((subject) => subject.entityId !== groupKey)
    : [];
  const age = ageLabel(review.createdAt, now, locale);
  return (
    <li>
      <Button
        variant="ghost"
        size="md"
        onPress={() => onSelect(review.reviewId)}
        aria-current={active ? 'true' : undefined}
        className={clsx(
          'h-auto w-full items-start gap-2 rounded-lg px-2 py-2 text-left',
          active &&
            'bg-[var(--color-primary)]/10 ring-1 ring-[var(--color-primary)] hover:bg-[var(--color-primary)]/15',
          alsoUnder && 'opacity-60'
        )}
      >
        <FamilyIcon kind={payload.proposalKind} />
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-1.5">
            <span
              className={clsx(
                'min-w-0 truncate text-sm font-medium',
                active ? 'text-[var(--color-primary)]' : 'text-text'
              )}
            >
              {t(proposalKindLabelKey(payload.proposalKind))}
            </span>
            {terminal ? (
              <Badge>{t(`STATUS.${review.status.toUpperCase()}`)}</Badge>
            ) : isRetry(payload) ? (
              <Badge variant="warning">{t('IDENTITY_SCREEN.RETRY')}</Badge>
            ) : null}
          </span>
          <span className="block truncate text-xs text-text-secondary">
            {alsoUnder ? (
              <>
                {t('IDENTITY_SCREEN.ALSO_UNDER')} <SideName subject={alsoUnder} />
              </>
            ) : inPersonGroup ? (
              <>
                {t('IDENTITY_SCREEN.WITH')} <SideList subjects={others} separator=", " />
              </>
            ) : (
              <RowSidesText subjects={payload.subjects} />
            )}
          </span>
        </span>
        <span className="shrink-0 text-right text-[11px] tabular-nums leading-5 text-text-secondary">
          <span className="block">{payload.score != null ? payload.score.toFixed(1) : '—'}</span>
          <span className="flex items-center justify-end gap-1">
            {age}
            {review.assignees[0] ? <Assignee userId={review.assignees[0]} /> : null}
          </span>
        </span>
      </Button>
    </li>
  );
}

function GroupHeader({
  group,
  expanded,
  onToggle,
}: {
  group: PersonGroup;
  expanded: boolean;
  onToggle: () => void;
}) {
  const { t } = useI18n('review');
  const Chevron = expanded ? ChevronDown : ChevronRight;
  const label = group.subject ? (
    <SideName subject={group.subject} />
  ) : (
    t('IDENTITY_SCREEN.UNNAMED_GROUP')
  );
  return (
    <Button
      variant="ghost"
      size="sm"
      onPress={onToggle}
      aria-expanded={expanded}
      className="h-auto w-full justify-start gap-2 px-1 py-1.5 text-left"
    >
      <Chevron size={14} aria-hidden="true" className="shrink-0 text-text-secondary" />
      <span className="min-w-0 flex-1 truncate text-sm font-semibold text-text">{label}</span>
      <span className="shrink-0 text-xs tabular-nums text-text-secondary">{group.rows.length}</span>
    </Button>
  );
}

export interface IdentityReviewQueueProps {
  items: Review[];
  selectedId: string | null;
  onSelect: (reviewId: string) => void;
  tab: IdentityQueueTab;
  onTabChange: (tab: IdentityQueueTab) => void;
  counts: IdentityQueueCounts;
  group: IdentityProposalGroup | null;
  kind: IdentityProposalKind | null;
  /** A family, or a single kind (with its family), or neither. */
  onFilterChange: (group: IdentityProposalGroup | null, kind: IdentityProposalKind | null) => void;
  search: string;
  onSearchChange: (search: string) => void;
  /** The loaded reviews filed by person, or null for the flat list. */
  groups: PersonGroup[] | null;
  onGroupedChange: (grouped: boolean) => void;
  isLoading: boolean;
  isError: boolean;
  hasNextPage: boolean;
  isFetchingNextPage: boolean;
  onLoadMore: () => void;
}

export function IdentityReviewQueue({
  items,
  selectedId,
  onSelect,
  tab,
  onTabChange,
  counts,
  group,
  kind,
  onFilterChange,
  search,
  onSearchChange,
  groups,
  onGroupedChange,
  isLoading,
  isError,
  hasNextPage,
  isFetchingNextPage,
  onLoadMore,
}: IdentityReviewQueueProps) {
  const { t, i18n } = useI18n('review');
  const locale = i18n?.language ?? 'en';
  const [searchOpen, setSearchOpen] = useState(search !== '');
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(new Set());
  const [now] = useState(() => Date.now());

  const tabCounts = counts[tab];
  const openTotal = countTotal(counts.open);
  const filterValue = kind ? `${KIND_PREFIX}${kind}` : group ? `${GROUP_PREFIX}${group}` : ALL;
  const familyCount = (g: IdentityProposalGroup) => (tabCounts ? ` (${tabCounts[g] ?? 0})` : '');
  const filterOptions: FilterOption[] = [
    {
      id: ALL,
      label: `${t('IDENTITY_SCREEN.FILTER_ALL')}${tabCounts ? ` (${countTotal(tabCounts)})` : ''}`,
      nested: false,
    },
    ...PROPOSAL_GROUPS.flatMap((g) => [
      {
        id: `${GROUP_PREFIX}${g}`,
        label: `${t(proposalGroupLabelKey(g))}${familyCount(g)}`,
        nested: false,
      },
      ...kindsInGroup(g).map((k) => ({
        id: `${KIND_PREFIX}${k}`,
        label: t(proposalKindLabelKey(k)),
        nested: true,
      })),
    ]),
  ];
  const pickFilter = (key: string | number | null) => {
    const value = String(key ?? ALL);
    if (value.startsWith(KIND_PREFIX)) {
      const picked = value.slice(KIND_PREFIX.length) as IdentityProposalKind;
      onFilterChange(proposalGroupOf(picked), picked);
    } else if (value.startsWith(GROUP_PREFIX)) {
      onFilterChange(value.slice(GROUP_PREFIX.length) as IdentityProposalGroup, null);
    } else {
      onFilterChange(null, null);
    }
  };

  // "5 of 7": the tab's total for the picked family, when the server counted it. A kind
  // or a search narrows below what the counts know, so they show no total.
  const known =
    tabCounts && !kind && !search
      ? group
        ? (tabCounts[group] ?? 0)
        : countTotal(tabCounts)
      : null;

  // The next page loads when the end of the list scrolls into view.
  const scrollRef = useRef<HTMLDivElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const canObserve = typeof IntersectionObserver !== 'undefined';
  useEffect(() => {
    if (!canObserve || !hasNextPage || isFetchingNextPage || !endRef.current) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) onLoadMore();
      },
      { root: scrollRef.current, rootMargin: '120px' }
    );
    observer.observe(endRef.current);
    return () => observer.disconnect();
  }, [canObserve, hasNextPage, isFetchingNextPage, onLoadMore, items.length]);

  // Moving to a review (J / K, a link) opens its group, so the pick is never hidden.
  const selectedGroup = groups?.find((g) =>
    g.rows.some((row) => row.alsoUnder === null && row.review.reviewId === selectedId)
  )?.key;
  // Adjusted while rendering, when the pick moves, rather than in an effect afterwards.
  const [openedFor, setOpenedFor] = useState(selectedGroup);
  if (selectedGroup !== openedFor) {
    setOpenedFor(selectedGroup);
    if (selectedGroup && collapsed.has(selectedGroup)) {
      const next = new Set(collapsed);
      next.delete(selectedGroup);
      setCollapsed(next);
    }
  }
  const isExpanded = (key: string) => !collapsed.has(key);
  const toggle = (key: string) =>
    setCollapsed((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  return (
    <Surface variant="panel" className="flex min-h-0 flex-col gap-2 p-3">
      <div className="flex items-center gap-2 px-1">
        <h2 className="min-w-0 flex-1 truncate text-sm font-semibold text-text">
          {t('IDENTITY_SCREEN.QUEUE_TITLE')}
          {openTotal !== null ? (
            <span className="font-normal text-text-secondary">
              {' · '}
              {t('IDENTITY_SCREEN.QUEUE_OPEN', { count: openTotal })}
            </span>
          ) : null}
        </h2>
        <Switch
          isSelected={groups !== null}
          onChange={onGroupedChange}
          className="shrink-0 text-xs"
        >
          {t('IDENTITY_SCREEN.GROUP_BY_PERSON')}
        </Switch>
      </div>

      <SegmentedGroup
        aria-label={t('IDENTITY_SCREEN.TABS_LABEL')}
        value={tab}
        onChange={(value) => onTabChange(value as IdentityQueueTab)}
        className="w-full"
      >
        {IDENTITY_QUEUE_TABS.map((id) => {
          const total = id === 'done' ? null : countTotal(counts[id]);
          return (
            <Segment key={id} value={id} className="flex-1 gap-1 px-1 py-1 text-xs">
              {t(`IDENTITY_SCREEN.TAB.${id.toUpperCase()}`)}
              {total !== null ? <span className="tabular-nums opacity-70">{total}</span> : null}
            </Segment>
          );
        })}
      </SegmentedGroup>

      <div className="flex items-end gap-1">
        <div className="min-w-0 flex-1">
          <Select<FilterOption>
            aria-label={t('IDENTITY_SCREEN.FILTER_LABEL')}
            size="sm"
            items={filterOptions}
            selectedKey={filterValue}
            onSelectionChange={pickFilter}
          >
            {(item) => (
              <SelectItem id={item.id} textValue={item.label}>
                <span className={item.nested ? 'pl-4' : 'font-medium'}>{item.label}</span>
              </SelectItem>
            )}
          </Select>
        </div>
        <Button
          size="sm"
          variant={searchOpen ? 'secondary' : 'ghost'}
          isIconOnly
          aria-label={t('IDENTITY_SCREEN.SEARCH')}
          aria-pressed={searchOpen}
          onPress={() => {
            if (searchOpen) onSearchChange('');
            setSearchOpen(!searchOpen);
          }}
        >
          <Search size={16} aria-hidden="true" />
        </Button>
      </div>
      {searchOpen ? (
        <Input
          aria-label={t('IDENTITY_SCREEN.SEARCH')}
          placeholder={t('IDENTITY_SCREEN.SEARCH_PLACEHOLDER')}
          size="sm"
          value={search}
          onChange={onSearchChange}
          autoFocus
        />
      ) : null}

      <div ref={scrollRef} className="-mx-1 min-h-0 flex-1 overflow-y-auto px-1 pt-0.5">
        {isLoading ? (
          <div className="space-y-2" aria-hidden="true">
            <Skeleton className="h-14 w-full rounded-lg" />
            <Skeleton className="h-14 w-full rounded-lg" />
            <Skeleton className="h-14 w-full rounded-lg" />
          </div>
        ) : isError && items.length === 0 ? (
          // A failed read must not look like an empty queue.
          <p className="px-1 text-sm text-text-secondary" role="alert">
            {t('PAGE.LOAD_FAILED')}
          </p>
        ) : items.length === 0 ? (
          <p className="px-1 text-sm text-text-secondary" role="status">
            {t('IDENTITY_QUEUE.EMPTY')}
          </p>
        ) : groups ? (
          <div className="flex flex-col gap-1">
            {groups.map((g) => (
              <section key={g.key}>
                <GroupHeader
                  group={g}
                  expanded={isExpanded(g.key)}
                  onToggle={() => toggle(g.key)}
                />
                {isExpanded(g.key) ? (
                  <ul
                    className="ml-2 flex flex-col gap-0.5 border-l border-[var(--surface-border)] pl-1"
                    role="list"
                  >
                    {g.rows.map((row) => (
                      <QueueRow
                        key={`${g.key}-${row.review.reviewId}`}
                        review={row.review}
                        active={row.alsoUnder === null && row.review.reviewId === selectedId}
                        onSelect={onSelect}
                        groupKey={g.key}
                        alsoUnder={row.alsoUnder}
                        locale={locale}
                        now={now}
                      />
                    ))}
                  </ul>
                ) : null}
              </section>
            ))}
          </div>
        ) : (
          <ul className="flex flex-col gap-0.5" role="list">
            {items.map((review) => (
              <QueueRow
                key={review.reviewId}
                review={review}
                active={review.reviewId === selectedId}
                onSelect={onSelect}
                locale={locale}
                now={now}
              />
            ))}
          </ul>
        )}

        {items.length > 0 ? (
          <div ref={endRef} className="mt-2 flex flex-col items-center gap-1 pb-1">
            {known !== null ? (
              <span className="text-[11px] tabular-nums text-text-secondary">
                {t('IDENTITY_SCREEN.SHOWN', { shown: items.length, total: known })}
              </span>
            ) : null}
            {hasNextPage && !canObserve ? (
              // No observer to watch the end of the list: a button loads the next page.
              <Button
                variant="outline"
                size="sm"
                onPress={onLoadMore}
                isDisabled={isFetchingNextPage}
              >
                {t('PAGE.LOAD_MORE')}
              </Button>
            ) : null}
            {isFetchingNextPage ? <Skeleton className="h-10 w-full rounded-lg" /> : null}
          </div>
        ) : null}
      </div>
    </Surface>
  );
}
