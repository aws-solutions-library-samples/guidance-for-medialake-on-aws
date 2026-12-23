/**
 * The results panel's body: the tab strip and the active tab's content. The panel itself (its
 * landmark, size, border and sheet) is `index.tsx`'s.
 *
 * Only the active tab is rendered, so only it loads (R 18). Its body is keyed by the tab id
 * and its request, so a refine (same id, new request) re-runs the request in place. A search
 * tab re-runs the stored `search_assets` call as `POST /search` with the stored arguments; an
 * asset tab reads `GET /assets/{id}`. The search API is unchanged (R 17).
 */
import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { FileVideo, ListChecks, Search, Sparkles } from 'lucide-react';
import { Link } from '@tanstack/react-router';
import { api } from '@/shared/api';
import { Spinner, TabStrip } from '@/shared/components/ui/primitives';
import { ChatAssetCard } from '@/features/chat/runtime/ChatAssetCard';
import { AppScrollProvider } from '@/shared/components/layout/AppScrollContext';
import { useSpaceT } from '@/features/spaces/useSpaceT';
import { canStoreRequest, isUsableRequest, type ResultsTab, type TabRequest } from './tabRules';
import { ActivityList, GeneratedList } from './PanelTabs';
import type { ActivityItem } from './panelRules';
import { ResultCards } from './ResultCards';
import type { ResultHit } from './resultRows';
import type { SessionTabs } from './useSessionTabs';

const PANEL_PREFIX = 'agents-results';

/** The two tabs that are always there, outside the 12-tab list. */
export type FixedTab = 'activity' | 'generated';

export function ResultsArea({
  tabs,
  onSelect,
  fixed = null,
  onFixed = () => undefined,
  activity = [],
  tabOf = () => undefined,
}: {
  tabs: SessionTabs;
  /** Called after a tab is selected from the strip, to bring its message into view. */
  onSelect?: (tab: ResultsTab) => void;
  /** The fixed tab shown, or null when a search or asset tab is. */
  fixed?: FixedTab | null;
  onFixed?: (tab: FixedTab | null) => void;
  activity?: readonly ActivityItem[];
  /** The results tab a tool call made, if it made one. */
  tabOf?: (callId: string) => string | undefined;
}) {
  const t = useSpaceT();
  const { view } = tabs;
  // With no search or asset tab to show, the Activity tab is the one shown.
  const shownFixed: FixedTab | null = fixed ?? (view.active ? null : 'activity');
  const fixedItems = [
    {
      id: 'activity',
      title: t('RESULTS.ACTIVITY'),
      icon: <ListChecks className="h-3.5 w-3.5" />,
      fixed: true,
    },
    {
      id: 'generated',
      title: t('RESULTS.GENERATED'),
      icon: <Sparkles className="h-3.5 w-3.5" />,
      fixed: true,
    },
  ];
  const openTab = (id: string) => {
    onFixed(null);
    tabs.select(id);
    const tab = view.all.find((x) => x.id === id);
    if (tab) onSelect?.(tab);
  };
  // The panel is the one scroller: the card grid measures its rows against it.
  const [scroller, setScroller] = useState<HTMLDivElement | null>(null);
  const titleOf = (tab: ResultsTab) =>
    tab.title || (tab.kind === 'search' ? t('RESULTS.ALL_ASSETS') : t('RESULTS.UNTITLED'));
  const item = (tab: ResultsTab) => ({
    id: tab.id,
    title: titleOf(tab),
    icon:
      tab.kind === 'asset' ? (
        <FileVideo className="h-3.5 w-3.5" />
      ) : (
        <Search className="h-3.5 w-3.5" />
      ),
  });
  const active = view.active;

  // The panel around it (`aside`, or the sheet) is the landmark and has the size and the border.
  if (tabs.loading) {
    return (
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <Loading label={t('RESULTS.LOADING')} />
      </div>
    );
  }

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      {tabs.notSaved && (
        <p
          role="status"
          className="border-b border-[var(--surface-border)] px-3 py-1.5 text-xs text-[var(--color-text-secondary)]"
        >
          {t('RESULTS.NOT_SAVED')}
        </p>
      )}
      <TabStrip
        tabs={[...fixedItems, ...view.visible.map(item)]}
        overflow={view.overflow.map(item)}
        activeId={shownFixed ?? active?.id ?? null}
        onSelect={(id) => {
          if (id === 'activity' || id === 'generated') onFixed(id);
          else openTab(id);
        }}
        onClose={tabs.close}
        aria-label={t('RESULTS.LABEL')}
        closeLabel={(title) => t('RESULTS.CLOSE_TAB', { title })}
        overflowLabel={(count) => t('RESULTS.MORE_TABS', { count })}
        idPrefix={PANEL_PREFIX}
      />
      <div
        ref={setScroller}
        id={`${PANEL_PREFIX}-panel`}
        role="tabpanel"
        aria-labelledby={`${PANEL_PREFIX}-tab-${shownFixed ?? active?.id}`}
        className="min-h-0 flex-1 overflow-y-auto p-3"
      >
        <AppScrollProvider value={scroller}>
          {shownFixed === 'activity' ? (
            <ActivityList items={activity} tabOf={tabOf} onOpenTab={openTab} />
          ) : shownFixed === 'generated' ? (
            <GeneratedList />
          ) : active ? (
            <TabBody
              key={`${active.id}:${JSON.stringify(active.request)}`}
              request={active.request}
              onOpenAsset={(assetId) =>
                tabs.open({ tool: 'get_asset', args: { asset_id: assetId } }, active.id)
              }
            />
          ) : null}
        </AppScrollProvider>
      </div>
    </div>
  );
}

function TabBody({
  request,
  onOpenAsset,
}: {
  request: TabRequest;
  onOpenAsset: (assetId: string) => void;
}) {
  const t = useSpaceT();
  // The render sink checks the id itself: nothing reaches the asset read or the link unchecked.
  if (!isUsableRequest(request)) return <Notice text={t('RESULTS.FAILED')} />;
  if (request.tool === 'get_asset') return <AssetTabBody assetId={String(request.args.asset_id)} />;
  return <SearchTabBody args={request.args} onOpenAsset={onOpenAsset} />;
}

/** A result row opens an asset tab only for an id that passes the checks of a stored tab. */
const canOpen = (assetId: string): boolean =>
  canStoreRequest({ tool: 'get_asset', args: { asset_id: assetId } });

function SearchTabBody({
  args,
  onOpenAsset,
}: {
  args: Record<string, unknown>;
  onOpenAsset: (assetId: string) => void;
}) {
  const t = useSpaceT();
  const query = useQuery({
    queryKey: ['agents-space', 'tab-search', args],
    queryFn: async ({ signal }) => {
      const response = await api.post<{ data: { items?: ResultHit[] } }>('search', args, {
        signal,
      });
      return response.data.items ?? [];
    },
    staleTime: 30 * 1000,
    retry: false,
  });

  if (query.isLoading) return <Loading label={t('RESULTS.LOADING')} />;
  if (query.isError) return <Notice text={t('RESULTS.FAILED')} />;
  const hits = query.data ?? [];
  if (hits.length === 0) return <Notice text={t('RESULTS.NONE')} />;
  return <ResultCards hits={hits} canOpen={canOpen} onOpenAsset={onOpenAsset} />;
}

function AssetTabBody({ assetId }: { assetId: string }) {
  const t = useSpaceT();
  return (
    <div className="flex flex-col items-start gap-2">
      <ChatAssetCard assetId={assetId} />
      {/* The root asset link: the resource resolver (ticket 10) opens it in Library. */}
      <Link
        to={`/assets/${encodeURIComponent(assetId)}` as never}
        className="text-sm text-[var(--color-primary)] hover:underline"
      >
        {t('RESULTS.OPEN_IN_LIBRARY')}
      </Link>
    </div>
  );
}

function Loading({ label }: { label: string }) {
  return (
    <div className="flex items-center justify-center p-6" aria-busy="true" aria-label={label}>
      <Spinner size="md" />
    </div>
  );
}

function Notice({ text }: { text: string }) {
  return <p className="text-sm text-[var(--color-text-secondary)]">{text}</p>;
}
