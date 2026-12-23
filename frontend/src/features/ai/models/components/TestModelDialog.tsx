/**
 * TestModelDialog — direct, one-shot model validation from the catalog.
 *
 * Deliberately not a workflow: pick a test type (derived from the model's
 * synced modalities), optionally adjust the prompt, and run one invocation
 * through `POST /models/test`. For input modalities beyond text (image /
 * video / audio / document) the dialog references an EXISTING asset: it
 * searches the asset catalog, resolves the selection to a presigned/signed
 * URL (`POST /assets/{id}/resolve` — `source/original`, falling back to the
 * `proxy/viewing`), and passes that URL to the provider automatically.
 *
 * Failures render structured verdicts (code + message + hint) — e.g. a
 * Bedrock marketplace-subscription AccessDenied explains the missing
 * `aws-marketplace:Subscribe` permissions instead of a bare 500.
 */

import { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, CheckCircle2, FlaskConical, XCircle } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  Badge,
  Button,
  ComboBox,
  ComboBoxItem,
  Dialog,
  Select,
  SelectItem,
  Spinner,
  TextArea,
} from '@/shared/components/ui/primitives';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useContentSearch } from '@/features/search/api';
import type { AssetSearchItem } from '@/features/search/types';
import { resolvePlayback } from '@/features/asset-detail/api/playback';
import { logger } from '@/utils/logger';
import { useTestModel } from '../api';
import type { ModelTestType, ProviderModel, TestModelResult } from '../types';
import { formatNumber } from '@/shared/utils';
import { usageParts } from '../utils/usage';
import { providerTypeLabel } from '../utils/providerTypeLabel';
import { UpscalePanel } from './UpscalePanel';

const AUDIO_MODALITIES = ['audio', 'speech'];
const NEEDS_MEDIA: ModelTestType[] = ['multimodal', 'transcribe', 'video-analyze', 'image-edit'];
const HAS_PROMPT: ModelTestType[] = [
  'chat',
  'multimodal',
  'video-analyze',
  'image-generate',
  'image-edit',
  'rerank',
  'audio-generate',
];

/**
 * Which test types to offer for a model.
 *
 * The service publishes `supportedTestTypes` on every catalog row (it owns the
 * Bedrock family rules — one InvokeModel endpoint fronts many incompatible
 * schemas), so that list wins. The local derivation below is only a fallback
 * for a row from an older API that predates the field; duplicating the full
 * rules here is what previously offered a Bedrock-hosted Pegasus a `chat` test
 * it could never pass.
 */
export function deriveTestTypes(model: ProviderModel): ModelTestType[] {
  // An upscaling model (SeedVR2) has no synchronous test: its video-in, video-out
  // modalities would derive `chat`, which it can never pass. It is driven through
  // `POST /models/upscale`, so the declared capability decides, not the modalities.
  if (model.capabilities?.includes('upscale')) return ['upscale'];
  if (model.supportedTestTypes?.length) return model.supportedTestTypes;

  // AudioShake is async-only: every model runs as a billed task, so no
  // synchronous test exists for it — the server says why via `testBlocked`.
  // Without this its audio→audio rows would fall through to `chat`, and its
  // lyric-transcription rows (audio→text) to `transcribe`, offering a test the
  // service refuses.
  if (model.providerId === 'audioshake') return [];

  const inp = (model.inputModalities ?? []).map((m) => m.toLowerCase());
  const out = (model.outputModalities ?? []).map((m) => m.toLowerCase());
  const types: ModelTestType[] = [];

  // ElevenLabs text-to-audio would otherwise fall through to `chat`, which an
  // audio model can never pass. Mirrors the service's rule.
  if (
    model.providerId === 'elevenlabs' &&
    inp.includes('text') &&
    out.some((m) => AUDIO_MODALITIES.includes(m))
  ) {
    return ['audio-generate'];
  }
  // Embedding first: TwelveLabs serves Marengo (embed) as well as Pegasus (video-analyze).
  if (out.includes('embedding')) return ['embed'];
  if (model.providerId === 'twelvelabs') return ['video-analyze'];
  // Bedrock hosts Pegasus too, under a bare id (`twelvelabs.pegasus-1-5-v1:0`) or
  // an inference-profile id (`us.twelvelabs.pegasus-1-5-v1:0`). Its video-in,
  // text-out modalities would otherwise derive `multimodal`/`chat`, neither of
  // which Pegasus can answer.
  if (model.providerId === 'bedrock' && /pegasus/i.test(model.providerModelId)) {
    return ['video-analyze'];
  }
  if (inp.some((m) => AUDIO_MODALITIES.includes(m)) && out.includes('text')) {
    types.push('transcribe');
  }
  if (out.includes('image')) types.push('image-generate');
  if (out.includes('text') && inp.some((m) => ['image', 'video', 'document'].includes(m))) {
    types.push('multimodal');
  }
  if (out.includes('text') && inp.includes('text')) types.push('chat');
  if (types.length === 0) types.push('chat');
  return types;
}

/** The media class a test type sends, given the model's input modalities. */
function mediaTypeFor(
  testType: ModelTestType,
  model: ProviderModel
): 'image' | 'video' | 'audio' | 'document' {
  if (testType === 'transcribe') return 'audio';
  if (testType === 'video-analyze') return 'video';
  // Image-to-image editing always consumes an image, whatever else the model
  // declares it can read.
  if (testType === 'image-edit') return 'image';
  const inp = (model.inputModalities ?? []).map((m) => m.toLowerCase());
  if (inp.includes('image')) return 'image';
  if (inp.includes('video')) return 'video';
  if (inp.includes('document')) return 'document';
  return 'image';
}

interface TestModelDialogProps {
  model: ProviderModel | null;
  onClose: () => void;
}

export function TestModelDialog({ model, onClose }: TestModelDialogProps) {
  const { t } = useI18n(['workflows', 'common']);
  const testModel = useTestModel();

  const supported = useMemo(() => (model ? deriveTestTypes(model) : []), [model]);
  // `null` when the model offers no test type at all (AudioShake: async-only),
  // so nothing below can act on a type the model was never offered.
  const [testType, setTestType] = useState<ModelTestType | null>(null);
  const [prompt, setPrompt] = useState('');
  const [assetQuery, setAssetQuery] = useState('');
  const [selectedAsset, setSelectedAsset] = useState<{ id: string; name: string } | null>(null);
  const [result, setResult] = useState<TestModelResult | null>(null);
  const [resolveError, setResolveError] = useState(false);

  // Reset per-model state when a new model is opened.
  const modelKey = model ? `${model.providerId}|${model.providerModelId}` : null;
  const [seenModelKey, setSeenModelKey] = useState<string | null>(null);
  if (model && modelKey !== seenModelKey) {
    setSeenModelKey(modelKey);
    const types = deriveTestTypes(model);
    // Default to the first type that runs without media (a bare "Run" works),
    // falling back to the most specific one — or to none when the list is empty.
    setTestType(types.find((type) => !NEEDS_MEDIA.includes(type)) ?? types[0] ?? null);
    setPrompt('');
    setAssetQuery('');
    setSelectedAsset(null);
    setResult(null);
    setResolveError(false);
  }
  useEffect(() => {
    if (!modelKey) return;
    testModel.reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [modelKey]);

  const needsMedia = testType !== null && NEEDS_MEDIA.includes(testType);
  const mediaType = model && testType ? mediaTypeFor(testType, model) : 'image';
  // The service tells us up front when a synchronous test is impossible (a
  // bidirectional speech model, an async video model, a provisioned-only
  // variant). Say so immediately instead of asking for an asset first.
  const blocked = model?.testBlocked;
  // No test type to offer is the same dead end, even from a server that did not
  // say why; the dialog states it rather than rendering an empty picker.
  // An upscale model is driven through its own job route, which the synchronous-test
  // preflight (`testBlocked`) does not govern.
  const isUpscale = testType === 'upscale';
  const notTestable = (Boolean(blocked) && !isUpscale) || supported.length === 0;

  // Asset reference search — scoped to the media class the test needs.
  const debouncedAssetQuery = useDebouncedValue(assetQuery);
  const assetSearch = useContentSearch(
    // A logical field ID, resolved through the profile's bindings — not the physical
    // OpenSearch field. `asset_type` is unbound and would be dropped as an unknown
    // filter, silently offering a video model an image to test with.
    { query: debouncedAssetQuery, facetValues: { 'asset.assetType': [mediaType] } },
    { field: 'relevance', order: 'desc' },
    10,
    { enabled: Boolean(model) && needsMedia }
  );
  const assetItems = useMemo(
    () =>
      (assetSearch.data?.pages.flatMap((p) => p.items) ?? [])
        // The blended list also returns timeline moments. A model test needs a file to
        // send to the provider, and a transcript line has no media of its own.
        .filter((item): item is AssetSearchItem => item.documentKind === 'asset')
        // `||`, not `??`: an indexed asset with `title: ''` produced `name: ''`, which
        // renders a BLANK ComboBoxItem, and selecting it sets `assetQuery` to `''` —
        // reopening the unfiltered list, so the row is unpickable. Any empty title
        // falls back to the id, which is at least selectable and identifiable.
        .map((item) => ({ id: item.assetId, name: item.title || item.assetId })),
    [assetSearch.data]
  );

  const canRun =
    Boolean(model) &&
    testType !== null &&
    !notTestable &&
    (!needsMedia || selectedAsset !== null) &&
    !testModel.isPending;

  const handleRun = async () => {
    if (!model || testType === null) return;
    setResult(null);
    setResolveError(false);

    let media:
      { url: string; mediaType: typeof mediaType; assetId: string; s3Uri?: string } | undefined;
    if (needsMedia && selectedAsset) {
      // Resolve the referenced asset to a URL a provider can fetch. Prefer the
      // source original (full fidelity); fall back to the viewing proxy.
      try {
        let playback = await resolvePlayback(selectedAsset.id, 'source/original').catch(() => ({
          url: '',
          format: '',
          representationId: '',
          s3Uri: undefined as string | undefined,
        }));
        if (!playback.url) {
          playback = await resolvePlayback(selectedAsset.id, 'proxy/viewing');
        }
        if (!playback.url) {
          setResolveError(true);
          return;
        }
        media = {
          url: playback.url,
          mediaType,
          assetId: selectedAsset.id,
          // Carried so destinations that read S3 directly (Bedrock-hosted
          // Pegasus) get a location they can actually use.
          ...(playback.s3Uri ? { s3Uri: playback.s3Uri } : {}),
        };
      } catch (err) {
        logger.error('Failed to resolve asset for model test', { error: String(err) });
        setResolveError(true);
        return;
      }
    }

    testModel.mutate(
      {
        providerId: model.providerId,
        providerModelId: model.providerModelId,
        region: model.region || undefined,
        testType,
        prompt: prompt.trim() || undefined,
        media,
      },
      { onSuccess: setResult }
    );
  };

  const testTypeOptions = supported.map((type) => ({
    id: type,
    label: t(`AI_MODELS.TEST.TYPES.${type.toUpperCase().replace('-', '_')}`),
  }));

  return (
    <Dialog
      isOpen={model !== null}
      onClose={onClose}
      size="lg"
      aria-label={t('AI_MODELS.TEST.TITLE')}
    >
      {model && (
        <div className="space-y-4">
          <div>
            <h2 className="flex items-center gap-2 text-lg font-semibold text-text">
              <FlaskConical className="h-5 w-5 text-primary" aria-hidden="true" />
              {t('AI_MODELS.TEST.TITLE')}
            </h2>
            <p className="mt-1 text-sm text-text-secondary">
              {model.modelName || model.providerModelId}
            </p>
            <p className="font-mono text-xs text-text-secondary">
              {`${providerTypeLabel(t, model.providerId)}/${model.providerModelId}`}
              {model.region ? ` · ${model.region}` : ''}
            </p>
          </div>

          {/* No picker when there is nothing to pick: an empty Select would read
              as a broken control, and the panel below already says why. */}
          {testTypeOptions.length > 0 && (
            <Select
              label={t('AI_MODELS.TEST.TYPE_LABEL')}
              items={testTypeOptions}
              selectedKey={testType}
              isDisabled={Boolean(blocked) && !isUpscale}
              onSelectionChange={(key) => {
                setTestType(key as ModelTestType);
                setSelectedAsset(null);
                setResult(null);
              }}
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
          )}

          {/* A model that cannot be tested synchronously: state why, up front. */}
          {notTestable ? (
            <div className="space-y-1 rounded-xl bg-status-warning-bg p-3" role="status">
              <p className="flex items-center gap-2 text-sm font-medium text-status-warning-text">
                <AlertTriangle className="h-4 w-4" aria-hidden="true" />
                {t('AI_MODELS.TEST.NOT_TESTABLE')}
              </p>
              {blocked ? (
                <>
                  <p className="font-mono text-xs text-status-warning-text">{blocked.code}</p>
                  <p className="text-sm text-text">{blocked.message}</p>
                  <p className="text-xs text-text-secondary">{blocked.hint}</p>
                </>
              ) : null}
            </div>
          ) : null}

          {!notTestable && isUpscale && (
            <UpscalePanel
              key={`${model.providerId}/${model.providerModelId}`}
              model={{
                providerId: model.providerId,
                providerModelId: model.providerModelId,
                region: model.region || undefined,
              }}
            />
          )}

          {!notTestable && testType !== null && HAS_PROMPT.includes(testType) && (
            <TextArea
              label={t('AI_MODELS.TEST.PROMPT_LABEL')}
              placeholder={t('AI_MODELS.TEST.PROMPT_PLACEHOLDER')}
              value={prompt}
              onChange={setPrompt}
              rows={2}
            />
          )}

          {!notTestable && needsMedia && (
            <div className="space-y-1">
              <ComboBox
                label={t('AI_MODELS.TEST.ASSET_LABEL', { mediaType })}
                items={assetItems}
                inputValue={assetQuery}
                onInputChange={(value) => {
                  setAssetQuery(value);
                  if (selectedAsset && value !== selectedAsset.name) setSelectedAsset(null);
                }}
                selectedKey={selectedAsset?.id ?? null}
                onSelectionChange={(key) => {
                  const asset = assetItems.find((a) => a.id === key) ?? null;
                  setSelectedAsset(asset);
                  if (asset) setAssetQuery(asset.name);
                }}
                placeholder={t('AI_MODELS.TEST.ASSET_PLACEHOLDER')}
                menuTrigger="focus"
                allowsEmptyCollection
                emptyLabel={t('AI_MODELS.TEST.ASSET_NO_MATCH')}
              >
                {(item) => <ComboBoxItem id={item.id}>{item.name}</ComboBoxItem>}
              </ComboBox>
              <p className="text-xs text-text-secondary">{t('AI_MODELS.TEST.ASSET_HINT')}</p>
              {resolveError && (
                <p className="text-xs text-danger">{t('AI_MODELS.TEST.RESOLVE_ERROR')}</p>
              )}
            </div>
          )}

          {/* Verdict */}
          {testModel.isPending && (
            <div className="flex items-center gap-2 rounded-xl bg-surface p-3">
              <Spinner size="sm" />
              <span className="text-sm text-text-secondary">{t('AI_MODELS.TEST.RUNNING')}</span>
            </div>
          )}
          {testModel.isError && !testModel.isPending && (
            <div className="rounded-xl bg-status-error-bg p-3">
              <p className="text-sm text-status-error-text">{t('common:ERRORS.GENERIC')}</p>
            </div>
          )}
          {result && !testModel.isPending && (
            <div
              className={`space-y-2 rounded-xl p-3 ${
                result.ok ? 'bg-status-success-bg' : 'bg-status-error-bg'
              }`}
              role="status"
            >
              <div className="flex items-center gap-2">
                {result.ok ? (
                  <CheckCircle2 className="h-4 w-4 text-status-success-text" aria-hidden="true" />
                ) : (
                  <XCircle className="h-4 w-4 text-status-error-text" aria-hidden="true" />
                )}
                <span
                  className={`text-sm font-medium ${
                    result.ok ? 'text-status-success-text' : 'text-status-error-text'
                  }`}
                >
                  {result.ok ? t('AI_MODELS.TEST.PASSED') : t('AI_MODELS.TEST.FAILED')}
                </span>
                <Badge variant="default">
                  {t('AI_MODELS.TEST.LATENCY', { ms: result.latencyMs })}
                </Badge>
                {/* Whatever the test actually consumed. A token-only badge showed
                    nothing for an image, transcription or rerank test — all of which
                    are real, billed calls. */}
                {usageParts(result.usage).map((part) => (
                  <Badge key={part.key} variant="default">
                    {t(`AI_MODELS.USAGE.UNITS.${part.key}`, { value: formatNumber(part.value) })}
                  </Badge>
                ))}
              </div>

              {result.output?.textPreview ? (
                <p className="whitespace-pre-wrap rounded-lg bg-surface/60 p-2 text-sm text-text">
                  {result.output.textPreview}
                </p>
              ) : null}
              {result.output?.embeddingDimensions ? (
                <p className="text-sm text-text">
                  {t('AI_MODELS.TEST.EMBEDDING_DIM', { dim: result.output.embeddingDimensions })}
                </p>
              ) : null}
              {result.output?.imageGenerated ? (
                <p className="text-sm text-text">{t('AI_MODELS.TEST.IMAGE_GENERATED')}</p>
              ) : null}
              {result.output?.audioBytes ? (
                <p className="text-sm text-text">
                  {t('AI_MODELS.TEST.AUDIO_GENERATED', {
                    bytes: formatNumber(result.output.audioBytes),
                  })}
                </p>
              ) : null}

              {result.error ? (
                <div className="space-y-1">
                  <p className="font-mono text-xs text-status-error-text">{result.error.code}</p>
                  <p className="text-sm text-text">{result.error.message}</p>
                  {result.error.hint ? (
                    <p className="text-xs text-text-secondary">{result.error.hint}</p>
                  ) : null}
                </div>
              ) : null}
            </div>
          )}

          <div className="flex justify-end gap-2">
            <Button variant="ghost" onPress={onClose}>
              {t('common:ACTIONS.CLOSE')}
            </Button>
            {/* The upscale panel carries its own Run: it submits a job, not a test. */}
            {!isUpscale && (
              <Button variant="primary" onPress={handleRun} isDisabled={!canRun}>
                <FlaskConical className="mr-1 h-4 w-4" aria-hidden="true" />
                {t('AI_MODELS.TEST.RUN')}
              </Button>
            )}
          </div>
        </div>
      )}
    </Dialog>
  );
}
