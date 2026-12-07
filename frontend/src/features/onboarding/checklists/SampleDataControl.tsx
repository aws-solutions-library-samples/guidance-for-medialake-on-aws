/**
 * SampleDataControl — load the starter sample set, or remove it.
 *
 * Loading asks first, says what will be added, and offers one choice: whether
 * deployed pipelines may process the records. Off by default — the records have
 * no media, so a matching pipeline would start and fail. Turning pipelines off
 * needs `assets:suppress_triggers`, so a viewer without it is told plainly that
 * matching pipelines will run.
 *
 * Removal asks first and names what goes: only the records this user loaded (by
 * id), never anything else.
 */

import { useState } from 'react';
import { Database, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import { usePermission } from '@/authorization';
import { Button, Checkbox, Dialog, toast } from '@/shared/components/ui/primitives';
import {
  SampleDataAlreadyLoadedError,
  useIsSampleDataBusy,
  useLoadSampleData,
  useRemoveSampleData,
  useSampleData,
} from '../api/sampleData';

export function SampleDataControl({ compact = false }: { compact?: boolean }) {
  const { t } = useI18n('onboarding');
  const { can } = usePermission();
  const sample = useSampleData();
  const load = useLoadSampleData();
  const remove = useRemoveSampleData();
  const busy = useIsSampleDataBusy();
  const [confirming, setConfirming] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const [runPipelines, setRunPipelines] = useState(false);
  // Suppressing pipelines needs its own asset capability; without it the records trigger.
  const canSuppress = can('suppress_triggers', 'Asset');

  if (!can('create', 'Asset') || !can('create', 'Collection')) return null;

  const count = sample
    ? sample.assetIds.length + sample.collectionIds.length + sample.entityIds.length
    : 0;

  const onLoad = () => {
    setChoosing(false);
    load.mutate(
      {
        runPipelines: canSuppress ? runPipelines : true,
        collectionName: t('SAMPLE.COLLECTION_NAME'),
        collectionDescription: t('SAMPLE.COLLECTION_DESC'),
        assetTitle: (slug) => t(`SAMPLE.ASSETS.${toKeySegment(slug)}`),
      },
      {
        onSuccess: () =>
          toast.success(t('SAMPLE.LOADED'), { description: t('SAMPLE.LOADED_DESC') }),
        onError: (error) => {
          if (!(error instanceof SampleDataAlreadyLoadedError))
            toast.error(t('SAMPLE.LOAD_FAILED'));
        },
      }
    );
  };

  const onRemove = () => {
    if (!sample) return;
    remove.mutate(sample, {
      onSuccess: ({ failed }) => {
        setConfirming(false);
        if (failed === 0) toast.success(t('SAMPLE.REMOVED'));
        else toast.warning(t('SAMPLE.REMOVE_PARTIAL', { count: failed }));
      },
      onError: () => toast.error(t('SAMPLE.REMOVE_FAILED')),
    });
  };

  return (
    <div className="flex flex-wrap items-center gap-2">
      {sample ? (
        <>
          {!compact && (
            <span className="text-sm text-text-secondary">{t('SAMPLE.PRESENT', { count })}</span>
          )}
          <Button variant="ghost" size="sm" onPress={() => setConfirming(true)} isDisabled={busy}>
            <Trash2 className="mr-1 h-4 w-4" aria-hidden="true" />
            {t('SAMPLE.REMOVE')}
          </Button>
        </>
      ) : (
        <Button variant="ghost" size="sm" onPress={() => setChoosing(true)} isDisabled={busy}>
          <Database className="mr-1 h-4 w-4" aria-hidden="true" />
          {busy ? t('SAMPLE.LOADING') : t('SAMPLE.LOAD')}
        </Button>
      )}

      {choosing && !sample && (
        <Dialog
          isOpen
          onClose={() => setChoosing(false)}
          size="sm"
          aria-labelledby="sample-load-title"
        >
          <div className="space-y-4">
            <h2 id="sample-load-title" className="text-lg font-semibold text-text">
              {t('SAMPLE.LOAD_TITLE')}
            </h2>
            <p className="text-sm text-text-secondary">{t('SAMPLE.LOAD_BODY')}</p>
            {canSuppress ? (
              <Checkbox isSelected={runPipelines} onChange={setRunPipelines}>
                <span className="text-sm text-text">{t('SAMPLE.RUN_PIPELINES')}</span>
              </Checkbox>
            ) : (
              <p className="rounded border border-border px-3 py-2 text-sm text-text-secondary">
                {t('SAMPLE.PIPELINES_WILL_RUN')}
              </p>
            )}
            {canSuppress && (
              <p className="text-xs text-text-secondary">
                {runPipelines ? t('SAMPLE.RUN_PIPELINES_ON') : t('SAMPLE.RUN_PIPELINES_OFF')}
              </p>
            )}
            <div className="flex justify-end gap-2">
              <Button variant="ghost" size="sm" onPress={() => setChoosing(false)}>
                {t('ACTIONS.CANCEL')}
              </Button>
              <Button variant="primary" size="sm" onPress={onLoad} isDisabled={busy}>
                {t('SAMPLE.LOAD_CONFIRM')}
              </Button>
            </div>
          </div>
        </Dialog>
      )}

      {confirming && sample && (
        <Dialog
          isOpen
          onClose={() => setConfirming(false)}
          size="sm"
          aria-label={t('SAMPLE.REMOVE_TITLE')}
        >
          <div className="space-y-4">
            <h2 className="text-lg font-semibold text-text">{t('SAMPLE.REMOVE_TITLE')}</h2>
            <p className="text-sm text-text-secondary">
              {t('SAMPLE.REMOVE_BODY', {
                assets: sample.assetIds.length,
                collections: sample.collectionIds.length,
                entities: sample.entityIds.length,
              })}
            </p>
            <div className="flex justify-end gap-2">
              <Button variant="ghost" size="sm" onPress={() => setConfirming(false)}>
                {t('ACTIONS.CANCEL')}
              </Button>
              <Button variant="danger" size="sm" onPress={onRemove} isDisabled={busy}>
                {remove.isPending ? t('SAMPLE.REMOVING') : t('SAMPLE.REMOVE_CONFIRM')}
              </Button>
            </div>
          </div>
        </Dialog>
      )}
    </div>
  );
}
