/**
 * IdentityQueuePage — the person identity queue.
 *
 * One queue for every identity question the entities domain raises: voice proposals (the
 * open `same_voice` and `merge_refused` backlog included), name variants, and later face
 * and evidence conflicts. Lists `reviews?type=identity` filtered by status and kind on the
 * server, a page at a time. Items are assigned to the tenant's identity review team when
 * one is set; otherwise only review administrators can decide them, which the page says.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Select, SelectItem, Skeleton } from '@/shared/components/ui/primitives';
import { useIdentityProposals } from '../api';
import { IdentityProposalCard } from '../components/identity/IdentityProposalCard';
import type { IdentityProposalKind, Review, ReviewStatus } from '../types/review';
import { PROPOSAL_KINDS, proposalKindLabelKey } from '../utils/identity-logic';

const ALL = '__all';

type Option = { id: string; label: string };

const STATUSES: ReviewStatus[] = ['pending', 'in_progress', 'approved', 'rejected', 'cancelled'];

export function IdentityQueuePage() {
  const { t } = useI18n('review');
  const [status, setStatus] = useState<ReviewStatus | null>('pending');
  const [kind, setKind] = useState<IdentityProposalKind | null>(null);
  const query = useIdentityProposals({ status, proposalKind: kind });
  const items: Review[] = query.data?.pages.flatMap((page) => page.data.items) ?? [];

  const kindOptions: Option[] = [
    { id: ALL, label: t('FILTERS.ALL') },
    ...PROPOSAL_KINDS.map((k) => ({ id: k, label: t(proposalKindLabelKey(k)) })),
  ];
  const statusOptions: Option[] = [
    { id: ALL, label: t('FILTERS.ALL') },
    ...STATUSES.map((s) => ({ id: s, label: t(`STATUS.${s.toUpperCase()}`) })),
  ];

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-4 p-6">
      <header className="space-y-1">
        <h1 className="text-3xl font-bold text-text">{t('IDENTITY_QUEUE.TITLE')}</h1>
        <p className="text-sm text-text-secondary">{t('IDENTITY_QUEUE.SUBTITLE')}</p>
      </header>

      <div className="flex flex-wrap items-end gap-3">
        <div className="w-[240px]">
          <Select<Option>
            label={t('IDENTITY_QUEUE.FILTER_KIND')}
            items={kindOptions}
            selectedKey={kind ?? ALL}
            onSelectionChange={(key) =>
              setKind(key === ALL ? null : (String(key) as IdentityProposalKind))
            }
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        </div>
        <div className="w-[200px]">
          <Select<Option>
            label={t('IDENTITY_QUEUE.FILTER_STATUS')}
            items={statusOptions}
            selectedKey={status ?? ALL}
            onSelectionChange={(key) =>
              setStatus(key === ALL ? null : (String(key) as ReviewStatus))
            }
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        </div>
      </div>

      {query.isLoading ? (
        <div className="space-y-3">
          <Skeleton className="h-28 w-full" />
          <Skeleton className="h-28 w-full" />
        </div>
      ) : query.isError ? (
        <p className="text-sm text-text-secondary">{t('PAGE.LOAD_FAILED')}</p>
      ) : items.length === 0 ? (
        <p className="text-sm text-text-secondary">{t('IDENTITY_QUEUE.EMPTY')}</p>
      ) : (
        <ul className="space-y-3">
          {items.map((review) => (
            <li key={review.reviewId}>
              <IdentityProposalCard review={review} />
            </li>
          ))}
        </ul>
      )}

      {query.hasNextPage ? (
        <div>
          <Button
            variant="outline"
            onPress={() => void query.fetchNextPage()}
            isDisabled={query.isFetchingNextPage}
          >
            {t('PAGE.LOAD_MORE')}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
