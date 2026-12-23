/**
 * Library's frame: four navigation items, the page, and the assistant panel and the Bin beside
 * it. The top bar's centre slot holds a search field and the assistant and Bin buttons.
 *
 * No other navigation: a Viewer who holds only Library has nowhere else to go.
 */
import { useState, type FormEvent, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { Archive, MessageSquare, Search as SearchIcon } from 'lucide-react';
import { AssetBinAgentTools, AssetBinPanel, ChatPanel } from '@medialake/spaces-sdk/agents';
import { TopBarSlot, useSpace, useSpaceT } from '@medialake/spaces-sdk/shell';
import { Button } from '@medialake/spaces-sdk/ui';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';
import { Link, useNavigate } from '@/shared/components/navigation/spaceLinks';
import { useChatActions } from '@/features/chat';
import { useAssetBinActions, useAssetBinCount } from '@/features/asset-bin';

const ITEMS = [
  { to: '/search', head: 'search', label: 'NAV.SEARCH' },
  { to: '/assets', head: 'assets', label: 'NAV.ASSETS' },
  { to: '/collections', head: 'collections', label: 'NAV.COLLECTIONS' },
  { to: '/metadata/entities', head: 'entities', label: 'NAV.ENTITIES' },
] as const;

function SearchField() {
  const t = useSpaceT();
  const navigate = useNavigate();
  const [text, setText] = useState('');
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const q = text.trim();
    if (q) void navigate({ to: '/search', search: { q } as never });
  };
  return (
    <form role="search" onSubmit={submit} className="flex items-center gap-1">
      <SearchIcon className="h-4 w-4 text-[var(--color-text-secondary)]" aria-hidden />
      <input
        type="search"
        value={text}
        onChange={(e) => setText(e.target.value)}
        aria-label={t('TOP.SEARCH_LABEL')}
        placeholder={t('TOP.SEARCH_PLACEHOLDER')}
        className="h-8 w-64 rounded-md border border-[var(--surface-border)] bg-transparent px-2 text-sm text-[var(--color-text)]"
      />
    </form>
  );
}

function TopControls() {
  const t = useSpaceT();
  const { toggleChat } = useChatActions();
  const { toggleBin } = useAssetBinActions();
  const count = useAssetBinCount();
  return (
    <TopBarSlot>
      <SearchField />
      <Button variant="ghost" size="sm" onPress={toggleChat} aria-label={t('TOP.ASSISTANT')}>
        <MessageSquare className="h-4 w-4" aria-hidden />
      </Button>
      <Button variant="ghost" size="sm" onPress={toggleBin} aria-label={t('TOP.BIN')}>
        <Archive className="h-4 w-4" aria-hidden />
        {count > 0 && <span className="ml-1 text-xs">{count}</span>}
      </Button>
    </TopBarSlot>
  );
}

export function LibraryLayout({ children }: { children: ReactNode }) {
  const t = useSpaceT();
  const { subpath } = useSpace();
  const head = subpath.split('/')[0]?.toLowerCase() || 'search';
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <TopControls />
      <nav
        aria-label={t('NAV.LABEL')}
        className="flex shrink-0 gap-1 border-b border-[var(--surface-border)] px-4 py-2"
      >
        {ITEMS.map((item) => (
          <Link
            key={item.head}
            to={item.to}
            aria-current={head === item.head ? 'page' : undefined}
            className={clsx(
              'rounded-md px-3 py-1.5 text-sm',
              head === item.head
                ? 'bg-[var(--surface-bg)] font-semibold text-[var(--color-text)]'
                : 'text-[var(--color-text-secondary)] hover:text-[var(--color-text)]'
            )}
          >
            {t(item.label)}
          </Link>
        ))}
      </nav>
      <div className="relative flex min-h-0 flex-1 flex-col overflow-y-auto">{children}</div>
      <FeatureErrorBoundary feature="ChatPanel">
        <ChatPanel />
      </FeatureErrorBoundary>
      <AssetBinPanel />
      {/* The assistant's Bin tools (add assets, run a pipeline on them), as in Console. */}
      <AssetBinAgentTools />
    </div>
  );
}
