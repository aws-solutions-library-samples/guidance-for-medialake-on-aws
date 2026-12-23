import { useState, type ComponentProps } from 'react';
import { useAssetBrowse } from '@medialake/spaces-sdk/data';
import {
  AssetCard,
  CardConfigProvider,
  CardGridSkeleton,
  VirtualCardGrid,
} from '@medialake/spaces-sdk/media';
import { useSpaceT } from '@medialake/spaces-sdk/shell';
import { Spinner } from '@medialake/spaces-sdk/ui';
import { PlayerDialog, type PlayableFile } from './PlayerDialog';

type CardData = ComponentProps<typeof AssetCard>['data'];

/** The newest files as cards; pressing one plays it. Read-only: this Space never writes. */
export function AssetShelf({ compact }: { compact: boolean }) {
  const t = useSpaceT();
  const [playing, setPlaying] = useState<PlayableFile | null>(null);
  const [cannotPlay, setCannotPlay] = useState(false);
  const browse = useAssetBrowse({
    sort: 'createdAt',
    order: 'desc',
    fields: [],
    pageSize: 24,
  });

  const files = (browse.data?.pages ?? [])
    .flatMap((page) => page.items)
    .flatMap((item) => (item.documentKind === 'asset' ? [item] : []));

  const cards: CardData[] = files.map((file) => ({
    id: file.assetId,
    filename: file.title ?? t('SHELF.UNNAMED'),
    fileType: file.format ?? file.assetType ?? '',
    dateCreated: file.createdAt ?? '',
    dateModified: file.updatedAt ?? '',
    type: (file.assetType ?? 'document') as CardData['type'],
    thumbnail: file.thumbnailPath,
    tags: file.tags,
  }));

  return (
    <section aria-label={t('SHELF.TITLE')} className="flex min-h-0 flex-1 flex-col gap-2">
      <h2 className="text-sm font-semibold text-[var(--color-text)]">{t('SHELF.TITLE')}</h2>
      <CardConfigProvider
        screenContext="assets"
        sizeMode="fixed"
        fixedConfig={{ size: compact ? 'small' : 'medium' }}
      >
        {browse.isLoading ? (
          <div aria-busy="true" aria-label={t('SHELF.LOADING')}>
            <CardGridSkeleton count={6} />
          </div>
        ) : browse.isError ? (
          <p role="alert" className="text-sm text-status-error-text">
            {t('SHELF.ERROR')}
          </p>
        ) : cards.length === 0 ? (
          <p className="text-sm text-[var(--color-text-secondary)]">{t('SHELF.EMPTY')}</p>
        ) : (
          <VirtualCardGrid
            items={cards}
            aria-label={t('SHELF.TITLE')}
            hasNextPage={browse.hasNextPage}
            isFetchingNextPage={browse.isFetchingNextPage}
            onLoadMore={() => void browse.fetchNextPage()}
            onOpen={(card) => {
              const file = files.find((f) => f.assetId === card.id);
              setCannotPlay(!file?.proxyPath);
              if (file?.proxyPath)
                setPlaying({
                  id: card.id,
                  name: card.filename,
                  url: file.proxyPath,
                  kind: card.type,
                });
            }}
            renderCard={(card, onPress) => <AssetCard data={card} onPress={onPress} />}
          />
        )}
        {browse.isFetchingNextPage && <Spinner size="sm" label={t('SHELF.LOADING')} />}
      </CardConfigProvider>
      {cannotPlay && (
        <p role="status" className="text-sm text-[var(--color-text-secondary)]">
          {t('SHELF.CANNOT_PLAY')}
        </p>
      )}
      <PlayerDialog file={playing} onClose={() => setPlaying(null)} />
    </section>
  );
}
