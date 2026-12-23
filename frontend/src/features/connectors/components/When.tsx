/**
 * A time on a connector page: how long ago it was, with the exact time in the browser's
 * format as the tooltip, or as visible text when `absolute` is set.
 */
import { formatRelativeTime } from '@/features/asset-detail/utils/metadata-formatters';

export function When({
  iso,
  empty,
  absolute = false,
}: {
  iso: string | null;
  empty: string;
  /** Also print the exact time after the relative one. */
  absolute?: boolean;
}) {
  const ms = iso ? Date.parse(iso) : NaN;
  if (Number.isNaN(ms)) return <span className="text-text-secondary">{empty}</span>;
  const exact = new Date(ms).toLocaleString();
  return (
    <span title={exact}>
      {formatRelativeTime(ms)}
      {absolute && <span className="ml-1 text-xs text-text-secondary">({exact})</span>}
    </span>
  );
}
