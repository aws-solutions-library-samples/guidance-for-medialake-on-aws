/**
 * UpscalePanel — run `POST /models/upscale` against one model and watch the job.
 *
 * Upscaling is a job, not a request: a clip is minutes of GPU time on a scale-to-zero
 * endpoint. The panel submits (202 + jobId), polls `GET /models/jobs/{jobId}` and
 * renders the stored output with its size, frames, duration and cost, or the job's
 * error. The input is an EXISTING asset, referenced by id (`kind: 'asset'`), so the
 * service resolves it; either the caller fixes it (the asset detail action) or the
 * user searches the library (the model test dialog).
 *
 * The job record has two states while it works: `queued` (accepted) and `processing`
 * (a worker owns it, including the time the GPU endpoint takes to start). The record
 * does not say more, so the panel does not claim more.
 *
 * Keeping the output reuses the chat's save row: `POST /models/jobs/{jobId}/save`
 * with the source asset, which records the result as a derivative of its input.
 */

import { useMemo, useState } from 'react';
import { AlertTriangle, CheckCircle2, Wand2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  Badge,
  Button,
  ComboBox,
  ComboBoxItem,
  NumberField,
  Select,
  SelectItem,
  Spinner,
} from '@/shared/components/ui/primitives';
import { formatBytes, formatCurrency, formatDuration, formatNumber } from '@/shared/utils';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useContentSearch } from '@/features/search/api';
import type { AssetSearchItem } from '@/features/search/types';
import { GeneratedMediaSaveRow } from '@/features/chat/runtime/GeneratedMediaSaveRow';
import { useSubmitUpscale, useUpscaleJob } from '../api/upscaleHooks';
import type { UpscaleColorFix, UpscaleOptions, UpscaleTask } from '../types';

type SizeMode = 'scale' | 'resolution';
type MediaClass = 'image' | 'video';

// Bounds of `UpscaleRequestSchema` (backend/src/models/api/models.ts).
const SCALE_MIN = 1;
const SCALE_MAX = 4;
const RESOLUTION_MIN = 64;
const RESOLUTION_MAX = 2160;
const SEED_MAX = 4294967295;

export interface UpscaleTarget {
  providerId: string;
  providerModelId: string;
  region?: string;
}

export interface UpscaleSourceAsset {
  id: string;
  name: string;
  type: MediaClass;
}

interface UpscalePanelProps {
  model: UpscaleTarget;
  /** When set, the input is this asset and the picker is not shown. */
  fixedAsset?: UpscaleSourceAsset;
}

const taskFor = (media: MediaClass): UpscaleTask =>
  media === 'video' ? 'video-upscale' : 'image-upscale';

export function UpscalePanel({ model, fixedAsset }: UpscalePanelProps) {
  const { t } = useI18n(['workflows', 'common']);
  const submit = useSubmitUpscale();
  const [jobId, setJobId] = useState<string | null>(null);
  const job = useUpscaleJob(jobId);

  const [mediaClass, setMediaClass] = useState<MediaClass>(fixedAsset?.type ?? 'video');
  const [assetQuery, setAssetQuery] = useState('');
  const [picked, setPicked] = useState<{ id: string; name: string } | null>(null);
  const [mode, setMode] = useState<SizeMode>('scale');
  const [scale, setScale] = useState(2);
  const [resolution, setResolution] = useState(1080);
  const [colorFix, setColorFix] = useState<UpscaleColorFix>('wavelet');
  const [seed, setSeed] = useState<number | undefined>(undefined);

  const source = fixedAsset ?? (picked ? { ...picked, type: mediaClass } : null);

  const debouncedQuery = useDebouncedValue(assetQuery);
  const assetSearch = useContentSearch(
    // A logical field ID, resolved through the profile's bindings (see TestModelDialog).
    { query: debouncedQuery, facetValues: { 'asset.assetType': [mediaClass] } },
    { field: 'relevance', order: 'desc' },
    10,
    { enabled: !fixedAsset }
  );
  const assetItems = useMemo(
    () =>
      (assetSearch.data?.pages.flatMap((p) => p.items) ?? [])
        .filter((item): item is AssetSearchItem => item.documentKind === 'asset')
        .map((item) => ({ id: item.assetId, name: item.title || item.assetId })),
    [assetSearch.data]
  );

  const sizeValid =
    mode === 'scale'
      ? scale >= SCALE_MIN && scale <= SCALE_MAX
      : Number.isInteger(resolution) &&
        resolution >= RESOLUTION_MIN &&
        resolution <= RESOLUTION_MAX;
  const working = submit.isPending || (jobId !== null && !isTerminal(job.data?.status));
  const canRun = source !== null && sizeValid && !working;

  const run = () => {
    if (!source) return;
    const options: UpscaleOptions = {
      ...(mode === 'scale' ? { scale } : { resolution }),
      colorFix,
      ...(seed !== undefined ? { seed } : {}),
    };
    setJobId(null);
    submit.mutate(
      {
        ...model,
        task: taskFor(source.type),
        assetId: source.id,
        options,
      },
      { onSuccess: (accepted) => setJobId(accepted.jobId) }
    );
  };

  const modeItems = [
    { id: 'scale', label: t('AI_MODELS.TEST.UPSCALE.MODE_SCALE') },
    { id: 'resolution', label: t('AI_MODELS.TEST.UPSCALE.MODE_RESOLUTION') },
  ];
  const mediaItems = [
    { id: 'video', label: t('AI_MODELS.TEST.UPSCALE.MEDIA_VIDEO') },
    { id: 'image', label: t('AI_MODELS.TEST.UPSCALE.MEDIA_IMAGE') },
  ];
  const colorItems = (['wavelet', 'adain', 'none'] as const).map((id) => ({
    id,
    label: t(`AI_MODELS.TEST.UPSCALE.COLOR_FIX_${id.toUpperCase()}`),
  }));

  const finished = job.data;
  const output = finished?.status === 'succeeded' ? finished.mediaOutputs?.[0] : undefined;
  const failure =
    submit.isError || job.isError || finished?.status === 'failed'
      ? {
          code: finished?.result?.error?.code,
          message:
            finished?.result?.error?.message ??
            (submit.error?.message || t('common:ERRORS.GENERIC')),
        }
      : null;

  return (
    <div className="space-y-4" data-testid="upscale-panel">
      {fixedAsset ? (
        <p className="text-sm text-text">
          {t('AI_MODELS.TEST.UPSCALE.SOURCE', { name: fixedAsset.name })}
        </p>
      ) : (
        <>
          <Select
            label={t('AI_MODELS.TEST.UPSCALE.MEDIA_LABEL')}
            items={mediaItems}
            selectedKey={mediaClass}
            onSelectionChange={(key) => {
              setMediaClass(key as MediaClass);
              setPicked(null);
              setAssetQuery('');
            }}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
          <div className="space-y-1">
            <ComboBox
              label={t('AI_MODELS.TEST.ASSET_LABEL', { mediaType: mediaClass })}
              items={assetItems}
              inputValue={assetQuery}
              onInputChange={(value) => {
                setAssetQuery(value);
                if (picked && value !== picked.name) setPicked(null);
              }}
              selectedKey={picked?.id ?? null}
              onSelectionChange={(key) => {
                const asset = assetItems.find((a) => a.id === key) ?? null;
                setPicked(asset);
                if (asset) setAssetQuery(asset.name);
              }}
              placeholder={t('AI_MODELS.TEST.ASSET_PLACEHOLDER')}
              menuTrigger="focus"
              allowsEmptyCollection
              emptyLabel={t('AI_MODELS.TEST.ASSET_NO_MATCH')}
            >
              {(item) => <ComboBoxItem id={item.id}>{item.name}</ComboBoxItem>}
            </ComboBox>
            <p className="text-xs text-text-secondary">{t('AI_MODELS.TEST.UPSCALE.ASSET_HINT')}</p>
          </div>
        </>
      )}

      <div className="grid grid-cols-2 gap-3">
        <Select
          label={t('AI_MODELS.TEST.UPSCALE.MODE_LABEL')}
          items={modeItems}
          selectedKey={mode}
          onSelectionChange={(key) => setMode(key as SizeMode)}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        {mode === 'scale' ? (
          <NumberField
            label={t('AI_MODELS.TEST.UPSCALE.SCALE_LABEL')}
            value={scale}
            onChange={(v) => setScale(Number.isNaN(v) ? SCALE_MIN - 1 : v)}
            minValue={SCALE_MIN}
            maxValue={SCALE_MAX}
            step={0.5}
          />
        ) : (
          <NumberField
            label={t('AI_MODELS.TEST.UPSCALE.RESOLUTION_LABEL')}
            value={resolution}
            onChange={(v) => setResolution(Number.isNaN(v) ? 0 : v)}
            minValue={RESOLUTION_MIN}
            maxValue={RESOLUTION_MAX}
            step={1}
            unit="px"
          />
        )}
        <Select
          label={t('AI_MODELS.TEST.UPSCALE.COLOR_FIX_LABEL')}
          items={colorItems}
          selectedKey={colorFix}
          onSelectionChange={(key) => setColorFix(key as UpscaleColorFix)}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <NumberField
          label={t('AI_MODELS.TEST.UPSCALE.SEED_LABEL')}
          value={seed ?? Number.NaN}
          onChange={(v) => setSeed(Number.isNaN(v) ? undefined : Math.trunc(v))}
          minValue={0}
          maxValue={SEED_MAX}
          step={1}
        />
      </div>

      {working && (
        <div className="flex items-center gap-2 rounded-xl bg-surface p-3" role="status">
          <Spinner size="sm" />
          <span className="text-sm text-text-secondary">
            {submit.isPending
              ? t('AI_MODELS.TEST.UPSCALE.SUBMITTING')
              : finished?.status === 'processing'
                ? t('AI_MODELS.TEST.UPSCALE.PROCESSING')
                : t('AI_MODELS.TEST.UPSCALE.QUEUED')}
          </span>
        </div>
      )}

      {failure && !working && (
        <div className="space-y-1 rounded-xl bg-status-error-bg p-3" role="alert">
          <p className="flex items-center gap-2 text-sm font-medium text-status-error-text">
            <AlertTriangle className="h-4 w-4" aria-hidden="true" />
            {t('AI_MODELS.TEST.UPSCALE.FAILED')}
          </p>
          {failure.code ? (
            <p className="font-mono text-xs text-status-error-text">{failure.code}</p>
          ) : null}
          <p className="text-sm text-text">{failure.message}</p>
        </div>
      )}

      {finished && output?.url && (
        <div className="space-y-2 rounded-xl bg-status-success-bg p-3" role="status">
          <p className="flex items-center gap-2 text-sm font-medium text-status-success-text">
            <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
            {t('AI_MODELS.TEST.UPSCALE.DONE')}
          </p>
          {output.contentType?.startsWith('video/') ? (
            <video
              src={output.url}
              controls
              className="max-h-72 w-full rounded-lg bg-black"
              data-testid="upscale-result-video"
            />
          ) : (
            <img
              src={output.url}
              alt={t('AI_MODELS.TEST.UPSCALE.RESULT_ALT')}
              className="max-h-72 w-full rounded-lg object-contain"
              data-testid="upscale-result-image"
            />
          )}
          <div className="flex flex-wrap gap-2">
            {output.width && output.height ? (
              <Badge variant="default">{`${output.width}×${output.height}`}</Badge>
            ) : null}
            {output.sizeBytes ? (
              <Badge variant="default">{formatBytes(output.sizeBytes)}</Badge>
            ) : null}
            {output.frames && output.frames > 1 ? (
              <Badge variant="default">
                {t('AI_MODELS.TEST.UPSCALE.FRAMES', { count: output.frames })}
              </Badge>
            ) : null}
            {output.durationSeconds ? (
              <Badge variant="default">{formatDuration(output.durationSeconds)}</Badge>
            ) : null}
            <Badge variant="default">
              {typeof finished.cost?.totalCost === 'number'
                ? formatCurrency(finished.cost.totalCost, finished.cost.currency ?? 'USD', {
                    maximumFractionDigits: 4,
                  })
                : t('AI_MODELS.TEST.UPSCALE.COST_UNKNOWN')}
            </Badge>
            {typeof finished.usage?.computeSeconds === 'number' ? (
              <Badge variant="default">
                {t('AI_MODELS.TEST.UPSCALE.COMPUTE', {
                  seconds: formatNumber(Math.round(finished.usage.computeSeconds)),
                })}
              </Badge>
            ) : null}
          </div>
          <GeneratedMediaSaveRow
            media={{
              url: output.url,
              key: output.s3Key,
              contentType: output.contentType,
              sizeBytes: output.sizeBytes,
              jobId: finished.jobId,
            }}
            sourceAssetIds={source ? [source.id] : undefined}
          />
        </div>
      )}

      <div className="flex justify-end">
        <Button variant="primary" onPress={run} isDisabled={!canRun}>
          <Wand2 className="mr-1 h-4 w-4" aria-hidden="true" />
          {t('AI_MODELS.TEST.UPSCALE.RUN')}
        </Button>
      </div>
    </div>
  );
}

function isTerminal(status: string | undefined): boolean {
  return status === 'succeeded' || status === 'failed';
}
