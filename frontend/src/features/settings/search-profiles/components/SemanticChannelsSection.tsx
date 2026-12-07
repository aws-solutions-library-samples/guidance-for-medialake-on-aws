/**
 * Semantic channels — which vector indexes (and therefore which embedding spaces)
 * a search profile retrieves from.
 *
 * An author picks an INDEX, never a model. The index declares the model its vectors
 * came from, and the query must be embedded with exactly that model, so the channel
 * takes its `modelId`, `modelProviderId` and `dimensions` from the index. Letting an
 * author choose the model separately is how a Marengo 3.5 query ends up ranked
 * against a Marengo 3.0 corpus: both are 512-d, the k-NN query is well-formed, and the
 * neighbours are plausible and wrong.
 *
 * Mixing embedding spaces in one profile is allowed — each lane is embedded with its
 * own model — but warned about, because the lanes' scores are not comparable.
 */

import { AlertTriangle, Trash2 } from 'lucide-react';

import { useI18n } from '@/i18n';
import { Badge, Button, Select, SelectItem } from '@/shared/components/ui/primitives';

import { useAuthoringVectorIndexes, type AuthoringVectorIndex } from '../api';
import { mixesEmbeddingSpaces, vectorChannelFromIndex } from '../model';
import type { CreateSearchProfileInput } from '../types';

type ChannelInput = NonNullable<CreateSearchProfileInput['channels']>[number];

interface SemanticChannelsSectionProps {
  channels: ChannelInput[];
  onChange: (next: ChannelInput[]) => void;
}

/** The embedding space a channel reads, from the index its route alias names. */
function spaceOf(channel: ChannelInput, indexes: AuthoringVectorIndex[]): string | null {
  return indexes.find((index) => index.slug === channel.routeAlias)?.embeddingSpace ?? null;
}

export function SemanticChannelsSection({ channels, onChange }: SemanticChannelsSectionProps) {
  const { t } = useI18n('settings');
  const { data, isLoading, isError } = useAuthoringVectorIndexes();
  // Only an index that accepts reads can serve a lane; a declared or failed one would
  // publish a channel that retrieves nothing.
  const indexes = (data?.items ?? []).filter((index) => index.status === 'active');
  const used = new Set(channels.map((channel) => channel.routeAlias));
  const available = indexes.filter((index) => !used.has(index.slug));
  const mixed = mixesEmbeddingSpaces(channels.map((channel) => spaceOf(channel, indexes)));

  return (
    <div className="space-y-3" data-testid="profile-editor-semantic-channels">
      {channels.length === 0 ? (
        <p className="text-xs text-text-secondary">{t('SEARCH_PROFILES.EDITOR.SEMANTIC_NONE')}</p>
      ) : (
        <ul className="space-y-2">
          {channels.map((channel) => {
            const index = indexes.find((candidate) => candidate.slug === channel.routeAlias);
            return (
              <li
                key={channel.channelId}
                className="flex items-center justify-between gap-3 rounded-lg border border-[var(--surface-border)] px-3 py-2"
                data-testid={`profile-editor-semantic-channel-${channel.routeAlias ?? channel.channelId}`}
              >
                <div className="min-w-0">
                  <p className="truncate text-sm text-text">{index?.name ?? channel.routeAlias}</p>
                  <p className="truncate text-xs text-text-secondary">
                    {t('SEARCH_PROFILES.EDITOR.SEMANTIC_QUERY_MODEL', {
                      model: [channel.modelProviderId ?? 'bedrock', channel.modelId ?? '—'].join(
                        ' / '
                      ),
                    })}
                  </p>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  {index?.embeddingSpace ? <Badge>{index.embeddingSpace}</Badge> : null}
                  <Button
                    variant="ghost"
                    size="sm"
                    isIconOnly
                    aria-label={t('SEARCH_PROFILES.EDITOR.SEMANTIC_REMOVE', {
                      name: index?.name ?? channel.routeAlias ?? '',
                    })}
                    onPress={() =>
                      onChange(channels.filter((other) => other.channelId !== channel.channelId))
                    }
                    data-testid={`profile-editor-semantic-remove-${channel.routeAlias ?? channel.channelId}`}
                  >
                    <Trash2 aria-hidden="true" className="h-3.5 w-3.5" />
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {mixed ? (
        <p
          className="flex items-start gap-2 rounded-lg border border-status-warning-text/25 bg-status-warning-bg/50 px-3 py-2 text-xs text-status-warning-text"
          data-testid="profile-editor-semantic-mixed-warning"
        >
          <AlertTriangle aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          {t('SEARCH_PROFILES.EDITOR.SEMANTIC_MIXED_SPACES')}
        </p>
      ) : null}

      {isError ? (
        <p
          role="alert"
          className="flex items-start gap-2 rounded-lg border border-status-error-text/25 bg-status-error-bg/50 px-3 py-2 text-xs text-status-error-text"
          data-testid="profile-editor-semantic-load-error"
        >
          <AlertTriangle aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          {t('SEARCH_PROFILES.EDITOR.SEMANTIC_LOAD_FAILED')}
        </p>
      ) : null}

      {!isLoading && !isError && indexes.length === 0 ? (
        <p className="text-xs text-text-secondary" data-testid="profile-editor-semantic-no-indexes">
          {t('SEARCH_PROFILES.EDITOR.SEMANTIC_NO_INDEXES')}
        </p>
      ) : null}

      <Select
        label={t('SEARCH_PROFILES.EDITOR.SEMANTIC_ADD')}
        placeholder={
          isLoading
            ? t('SEARCH_PROFILES.EDITOR.SEMANTIC_LOADING')
            : t('SEARCH_PROFILES.EDITOR.SEMANTIC_ADD_PLACEHOLDER')
        }
        items={available.map((index) => ({
          id: index.slug,
          name: index.embeddingSpace ? `${index.name} · ${index.embeddingSpace}` : index.name,
        }))}
        selectedKey={null}
        isDisabled={available.length === 0}
        onSelectionChange={(key) => {
          const index = available.find((candidate) => candidate.slug === String(key));
          if (index) onChange([...channels, vectorChannelFromIndex(index)]);
        }}
        data-testid="profile-editor-semantic-add"
      >
        {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
      </Select>
      <p className="text-xs text-text-secondary">{t('SEARCH_PROFILES.EDITOR.SEMANTIC_HINT')}</p>
    </div>
  );
}
