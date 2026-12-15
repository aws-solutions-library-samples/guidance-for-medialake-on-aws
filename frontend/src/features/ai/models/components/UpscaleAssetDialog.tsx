/**
 * UpscaleAssetDialog — upscale one library asset (image or video) with a model that
 * declares the `upscale` capability.
 *
 * The model list is the catalog filtered by that capability, never a fixed id, so a
 * newly installed upscaling model appears here without a change. The asset is the
 * input; the result is saved back through the job save route as a derivative of it.
 */

import { useMemo, useState } from 'react';
import { Wand2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Dialog, Select, SelectItem, Spinner } from '@/shared/components/ui/primitives';
import { useProviderModelsInfinite } from '../api/providerHooks';
import { UpscalePanel, type UpscaleSourceAsset } from './UpscalePanel';

interface UpscaleAssetDialogProps {
  isOpen: boolean;
  onClose: () => void;
  asset: UpscaleSourceAsset;
}

const keyOf = (m: { providerId: string; providerModelId: string; region: string }) =>
  `${m.providerId}/${m.providerModelId}/${m.region}`;

export function UpscaleAssetDialog({ isOpen, onClose, asset }: UpscaleAssetDialogProps) {
  const { t } = useI18n(['workflows', 'common']);
  const catalog = useProviderModelsInfinite(
    { capability: 'upscale', status: 'active' },
    { pageSize: 50, enabled: isOpen }
  );
  const models = useMemo(
    () =>
      (catalog.data?.pages.flatMap((p) => p.data.items) ?? []).filter(
        (m) => !m.unsupportedReason && m.access !== 'request_access'
      ),
    [catalog.data]
  );
  const [chosen, setChosen] = useState<string | null>(null);
  // The user's pick while it is still offered, otherwise the first model.
  const selected = models.some((m) => keyOf(m) === chosen)
    ? chosen
    : models[0]
      ? keyOf(models[0])
      : null;

  const model = models.find((m) => keyOf(m) === selected);
  const items = models.map((m) => ({
    id: keyOf(m),
    label: m.modelName || m.providerModelId,
  }));

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="lg"
      aria-label={t('AI_MODELS.TEST.UPSCALE.TITLE')}
    >
      <div className="space-y-4">
        <h2 className="flex items-center gap-2 text-lg font-semibold text-text">
          <Wand2 className="h-5 w-5 text-primary" aria-hidden="true" />
          {t('AI_MODELS.TEST.UPSCALE.TITLE')}
        </h2>

        {catalog.isLoading ? (
          <Spinner size="sm" />
        ) : catalog.isError ? (
          <p className="text-sm text-status-error-text" role="alert">
            {t('common:ERRORS.GENERIC')}
          </p>
        ) : models.length === 0 ? (
          <p className="text-sm text-text-secondary" role="status">
            {t('AI_MODELS.TEST.UPSCALE.NO_MODELS')}
          </p>
        ) : (
          <>
            <Select
              label={t('AI_MODELS.TEST.UPSCALE.MODEL_LABEL')}
              items={items}
              selectedKey={selected}
              onSelectionChange={(key) => setChosen(String(key))}
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
            {model && (
              <UpscalePanel
                key={`${keyOf(model)}/${asset.id}`}
                model={{
                  providerId: model.providerId,
                  providerModelId: model.providerModelId,
                  region: model.region || undefined,
                }}
                fixedAsset={asset}
              />
            )}
          </>
        )}

        <div className="flex justify-end">
          <Button variant="ghost" onPress={onClose}>
            {t('common:ACTIONS.CLOSE')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
