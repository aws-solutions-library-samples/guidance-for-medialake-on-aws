/**
 * A trailing "02:42–05:51" link on an interview counterpart's row: opens the programme
 * hour at the interview's start with its range marked, beside the row's own link (which
 * opens the interview's entity page). A sibling of that link, never inside it.
 */

import { Link } from '@/shared/components/navigation/spaceLinks';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { formatTimecode } from '@/shared/utils/format';
import type { RelationshipSectionRow } from '../../api';
import { counterpartInterviewLink } from './relationshipSectionModel';

export function InterviewRangeLink({
  row,
  className,
}: {
  row: RelationshipSectionRow;
  className?: string;
}) {
  const { t } = useI18n('entities');
  const link = counterpartInterviewLink(row);
  if (!link) return null;
  const start = formatTimecode(link.startSeconds * 1000);
  const label =
    link.endSeconds === null
      ? start
      : t('INTERVIEW_TIMING.RANGE', { start, end: formatTimecode(link.endSeconds * 1000) });
  return (
    <Link
      to="/assets/$assetId"
      params={{ assetId: link.assetId }}
      search={link.search}
      aria-label={t('INTERVIEW_TIMING.OPEN_AT', { time: start })}
      data-testid={`relationship-interview-range-${row.relationshipId}`}
      className={clsx(
        'shrink-0 rounded px-1 font-mono text-micro-1 text-text-secondary',
        'hover:text-text hover:underline',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
        className
      )}
    >
      {label}
    </Link>
  );
}
