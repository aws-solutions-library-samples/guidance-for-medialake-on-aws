/**
 * Data Grid — server-mode paging footer (cursor pagination, no total count).
 *
 * Renders one of: a Load-more button, an auto-loading status (when
 * `infiniteScroll` is on), or an inline retry when a subsequent page fails.
 * Returns null in client mode, and null once there is nothing more to fetch.
 *
 * There is deliberately NO end-of-list marker. Reaching the bottom of a list is
 * self-evident — the rows stop — so a permanent "End of list" row spent a line of
 * chrome restating what the scrollbar already says, on every table in the app.
 *
 * With `infiniteScroll` on, scroll position drives paging, so the idle button
 * would be a control the user never needs to press. It is collapsed VISUALLY
 * (`.dg-loadmore-fallback`, which reveals itself on `:focus-within`) rather than
 * removed: auto-loading depends on scrolling, and a keyboard-only user who tabs
 * past the body still needs a way to advance the list. Failures always surface a
 * real, visible retry — auto-retrying a failed page would spin.
 */

import { Button, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useDataGridContext } from '../context';

export function LoadMore<TRow>() {
  const { t } = useI18n(['data-grid', 'common']);
  const { server, rows, infiniteScroll } = useDataGridContext<TRow>();
  if (!server) return null;

  // A subsequent page failed but we already have rows — offer an inline retry.
  if (server.isError && rows.length > 0) {
    return (
      <div className="dg-loadmore" role="alert">
        <span className="text-sm text-text-secondary">{t('STATE.LOAD_ERROR')}</span>
        <Button variant="secondary" size="sm" onPress={() => server.refetch()}>
          {t('common:ACTIONS.RETRY')}
        </Button>
      </div>
    );
  }

  // Nothing more to fetch: render nothing. The end of a list does not need
  // announcing — the rows simply stop.
  if (!server.hasMore) return null;

  // Auto-loading in flight: report progress instead of offering a button.
  if (infiniteScroll && server.isFetchingNextPage) {
    return (
      <div className="dg-loadmore dg-loadmore-status" role="status">
        <Spinner size="sm" />
        {t('common:ACTIONS.LOADING_MORE')}
      </div>
    );
  }

  const loadButton = (
    <Button
      variant="secondary"
      size="sm"
      onPress={() => server.fetchNextPage()}
      isDisabled={server.isFetchingNextPage}
    >
      {server.isFetchingNextPage ? (
        <span className="inline-flex items-center gap-2">
          <Spinner size="sm" />
          {t('common:ACTIONS.LOADING_MORE')}
        </span>
      ) : (
        t('common:ACTIONS.LOAD_MORE')
      )}
    </Button>
  );

  // Auto-loading: collapse the control to nothing, but keep it focusable.
  if (infiniteScroll) {
    return <div className="dg-loadmore dg-loadmore-auto dg-loadmore-fallback">{loadButton}</div>;
  }

  return <div className="dg-loadmore">{loadButton}</div>;
}
