/**
 * LinkAsVersionDialog — "Link as a new version of…".
 *
 * Merges this asset into another one: this asset's file becomes the chosen asset's
 * newest source version, its derivatives move with it, and this asset is deleted.
 * The S3 object itself is untouched. The dialog says so before the reader commits,
 * because the action cannot be undone from here.
 *
 * Candidates come from the same `GET assets` route the asset list uses, so tenant
 * scoping and visibility are the server's. This asset is never offered.
 */

import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { api, type ApiItemsResponse } from '@/shared/api';
import { Button, Dialog, Input, Spinner } from '@/shared/components/ui/primitives';
import { toast } from '@/shared/toast';
import { useLinkAsVersion } from '../api/versions';

const PAGE_SIZE = 20;

interface RawCandidate {
  assetId?: string;
  title?: string;
  name?: string;
  type?: string;
}

interface Candidate {
  assetId: string;
  title: string;
  type?: string;
}

function useLinkCandidates(assetId: string, search: string, enabled: boolean) {
  return useQuery<Candidate[]>({
    queryKey: ['assets', 'link-as-version-candidates', assetId, search] as const,
    enabled,
    queryFn: async () => {
      const params = new URLSearchParams({ pageSize: String(PAGE_SIZE) });
      if (search.trim() !== '') params.set('search', search.trim());
      const response = await api.get<ApiItemsResponse<RawCandidate>>(`assets?${params.toString()}`);
      return response.data.items
        .filter(
          (item): item is RawCandidate & { assetId: string } =>
            Boolean(item.assetId) && item.assetId !== assetId
        )
        .map((item) => ({
          assetId: item.assetId,
          title: item.title ?? item.name ?? item.assetId,
          type: item.type,
        }));
    },
    retry: false,
    staleTime: 30 * 1000,
  });
}

export interface LinkAsVersionDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** The asset being merged away. */
  assetId: string;
  assetName: string;
  /** Called with the target once the link succeeded (this asset no longer exists). */
  onLinked: (targetAssetId: string) => void;
}

export function LinkAsVersionDialog({
  isOpen,
  onClose,
  assetId,
  assetName,
  onLinked,
}: LinkAsVersionDialogProps) {
  const { t } = useI18n(['assets', 'common']);
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState<Candidate | null>(null);
  const candidates = useLinkCandidates(assetId, search, isOpen);
  const link = useLinkAsVersion(assetId);

  const close = () => {
    setSelected(null);
    setSearch('');
    onClose();
  };

  const confirm = () => {
    if (!selected) return;
    link.mutate(
      { targetAssetId: selected.assetId },
      {
        onSuccess: (result) => {
          toast.success(t('LINK_AS_VERSION.LINKED', { target: selected.title }));
          close();
          onLinked(result.assetId);
        },
        onError: () => toast.error(t('LINK_AS_VERSION.FAILED')),
      }
    );
  };

  return (
    <Dialog isOpen={isOpen} onClose={close} size="md" aria-label={t('LINK_AS_VERSION.TITLE')}>
      <div className="space-y-3" data-testid="link-as-version-dialog">
        <h2 className="text-base font-semibold text-text">{t('LINK_AS_VERSION.TITLE')}</h2>
        <p className="text-sm text-text-secondary">
          {t('LINK_AS_VERSION.EXPLAIN', { name: assetName })}
        </p>
        <Input
          value={search}
          onChange={(value) => {
            setSearch(value);
            setSelected(null);
          }}
          placeholder={t('LINK_AS_VERSION.SEARCH')}
          aria-label={t('LINK_AS_VERSION.SEARCH')}
          data-testid="link-as-version-search"
        />
        <div className="max-h-64 overflow-y-auto rounded-md border border-border" role="listbox">
          {candidates.isLoading && (
            <div className="flex justify-center p-4">
              <Spinner size="sm" />
            </div>
          )}
          {candidates.isError && (
            <p className="p-3 text-sm text-status-error-text">{t('LINK_AS_VERSION.LIST_FAILED')}</p>
          )}
          {candidates.data?.length === 0 && (
            <p className="p-3 text-sm text-text-secondary">{t('LINK_AS_VERSION.NO_MATCHES')}</p>
          )}
          {candidates.data?.map((candidate) => (
            <button
              key={candidate.assetId}
              type="button"
              role="option"
              aria-selected={selected?.assetId === candidate.assetId}
              data-testid={`link-candidate-${candidate.assetId}`}
              onClick={() => setSelected(candidate)}
              className={clsx(
                'flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-sm',
                selected?.assetId === candidate.assetId
                  ? 'bg-primary/10 text-text'
                  : 'text-text hover:bg-surface/80'
              )}
            >
              <span className="truncate">{candidate.title}</span>
              {candidate.type && (
                <span className="text-xs text-text-tertiary">{candidate.type}</span>
              )}
            </button>
          ))}
        </div>
        {selected && (
          <p className="text-sm text-text" data-testid="link-as-version-consequence">
            {t('LINK_AS_VERSION.CONSEQUENCE', { name: assetName, target: selected.title })}
          </p>
        )}
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onPress={close}>
            {t('ACTIONS.CANCEL')}
          </Button>
          <Button
            onPress={confirm}
            isDisabled={!selected || link.isPending}
            data-testid="link-as-version-confirm"
          >
            {t('LINK_AS_VERSION.CONFIRM')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
