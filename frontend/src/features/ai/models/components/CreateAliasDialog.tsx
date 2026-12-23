/**
 * CreateAliasDialog — create a passthrough (single target) or routed
 * (multiple prioritized routes) alias. Targets are picked from the
 * capability-filtered `/selectable` provider models.
 */

import { useMemo, useState } from 'react';
import {
  Dialog,
  Button,
  Input,
  Select,
  SelectItem,
  Spinner,
  ignoreCleared,
} from '@/shared/components/ui/primitives';
import { Plus, X } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useCreateAlias, useSelectable } from '../api';
import { AliasFitCheckPanel } from './AliasFitCheckPanel';
import type {
  Alias,
  Capability,
  CreateAliasInput,
  AliasRoute,
  RoutingStrategy,
  SelectableProviderModel,
} from '../types';
import { TrainsOnInputChip } from './TrainsOnInputChip';
import { previewAliasId } from '../utils/stableId';
import { ApiError } from '@/shared/api';

// Must stay in step with the `Capability` union (and the backend's
// CapabilitySchema). An omission here is invisible at compile time but silently
// makes a whole capability un-aliasable from the UI — `transcribe` was missing,
// so no speech-to-text alias could be created even though the API accepted one.
const CAPABILITY_OPTIONS: { id: Capability; labelKey: string }[] = [
  { id: 'chat', labelKey: 'AI_MODELS.CAPABILITIES.CHAT' },
  { id: 'embed', labelKey: 'AI_MODELS.CAPABILITIES.EMBED' },
  { id: 'image', labelKey: 'AI_MODELS.CAPABILITIES.IMAGE' },
  { id: 'audio', labelKey: 'AI_MODELS.CAPABILITIES.AUDIO' },
  { id: 'video', labelKey: 'AI_MODELS.CAPABILITIES.VIDEO' },
  { id: 'transcribe', labelKey: 'AI_MODELS.CAPABILITIES.TRANSCRIBE' },
];

type Mode = 'passthrough' | 'routed';

/** Mirrors the backend `RoutingStrategySchema`; labels live in i18n. */
const STRATEGY_OPTIONS: { id: RoutingStrategy; labelKey: string; helpKey: string }[] = [
  {
    id: 'rule_based',
    labelKey: 'AI_MODELS.ALIASES.STRATEGY.RULE_BASED',
    helpKey: 'AI_MODELS.ALIASES.STRATEGY.RULE_BASED_HELP',
  },
  {
    id: 'cost_optimized',
    labelKey: 'AI_MODELS.ALIASES.STRATEGY.COST_OPTIMIZED',
    helpKey: 'AI_MODELS.ALIASES.STRATEGY.COST_OPTIMIZED_HELP',
  },
  {
    id: 'latency_optimized',
    labelKey: 'AI_MODELS.ALIASES.STRATEGY.LATENCY_OPTIMIZED',
    helpKey: 'AI_MODELS.ALIASES.STRATEGY.LATENCY_OPTIMIZED_HELP',
  },
  {
    id: 'weighted',
    labelKey: 'AI_MODELS.ALIASES.STRATEGY.WEIGHTED',
    helpKey: 'AI_MODELS.ALIASES.STRATEGY.WEIGHTED_HELP',
  },
];

interface RouteDraft {
  targetKey: string;
  priority: number;
  /** Only meaningful under `weighted`; kept on the draft so switching strategy back and forth does not lose it. */
  weight: number;
}

const pointerKey = (m: { providerId: string; providerModelId: string }) =>
  `${m.providerId}/${m.providerModelId}`;

/**
 * Whether an alias may target this model. Shared by the selectable list and the
 * disabled keys so the two can never disagree about a model.
 */
const isTargetable = (m: SelectableProviderModel) =>
  typeof m.unsupportedReason !== 'string' &&
  m.accessRequired !== true &&
  m.allowedByPolicy !== false;

interface CreateAliasDialogProps {
  isOpen: boolean;
  onClose: () => void;
}

export function CreateAliasDialog({ isOpen, onClose }: CreateAliasDialogProps) {
  const { t } = useI18n(['workflows', 'common']);
  const createAlias = useCreateAlias();
  // The server fit-checks the alias's followers before writing; a verdict list
  // comes back and is shown here before the dialog closes.
  const [fitCheck, setFitCheck] = useState<Alias['fitCheck'] | null>(null);

  const [displayName, setDisplayName] = useState('');
  const [capability, setCapability] = useState<Capability>('chat');
  const [mode, setMode] = useState<Mode>('passthrough');
  const [passthroughTarget, setPassthroughTarget] = useState('');
  const [strategy, setStrategy] = useState<RoutingStrategy>('rule_based');
  const [routes, setRoutes] = useState<RouteDraft[]>([
    { targetKey: '', priority: 100, weight: 50 },
  ]);

  const { data: selectable, isLoading: selectableLoading } = useSelectable(capability);
  const providerModels = useMemo<SelectableProviderModel[]>(
    () =>
      (selectable ?? []).filter(
        (item): item is SelectableProviderModel => item.kind === 'providerModel'
      ),
    [selectable]
  );
  /**
   * Models the list shows but an alias must not target: ones the integration
   * cannot invoke (ElevenLabs voice changer / voice design / realtime), ones the
   * provider account is not entitled to (access required), and ones the tenant
   * policy refuses. Kept visible, disabled and labelled — as the workflow model
   * picker does — so "not supported yet", "access required" and "withheld by
   * policy" are distinguishable from "never synced", and from each other. Before
   * this they looked selectable, and an alias built on one failed on its first
   * invocation. One label per model, in the picker's precedence: not supported,
   * then access, then policy.
   */
  const unavailableLabel = (m: SelectableProviderModel): string | null => {
    if (typeof m.unsupportedReason === 'string') return t('FORM.MODEL_NOT_INVOCABLE');
    if (m.accessRequired === true) return t('FORM.MODEL_ACCESS_REQUIRED');
    if (m.allowedByPolicy === false) return t('FORM.MODEL_NOT_ALLOWED_BY_POLICY');
    return null;
  };
  const selectableModels = useMemo(() => providerModels.filter(isTargetable), [providerModels]);
  const disabledModelKeys = useMemo(
    () => providerModels.filter((m) => !isTargetable(m)).map(pointerKey),
    [providerModels]
  );
  // Only targetable models resolve, so a disabled key can never become a route
  // even if it was somehow selected.
  const modelByKey = useMemo(() => {
    const map = new Map<string, SelectableProviderModel>();
    selectableModels.forEach((m) => map.set(pointerKey(m), m));
    return map;
  }, [selectableModels]);

  // Required-field feedback. Shown once the field has been left (or once the
  // rest of the form is ready), rather than on open, so an untouched dialog is
  // not a wall of errors — but a user is never left with a disabled Create
  // button and no reason for it.
  const [touched, setTouched] = useState<{ displayName: boolean }>({
    displayName: false,
  });

  const reset = () => {
    setTouched({ displayName: false });
    setDisplayName('');
    setCapability('chat');
    setMode('passthrough');
    setPassthroughTarget('');
    setStrategy('rule_based');
    setRoutes([{ targetKey: '', priority: 100, weight: 50 }]);
  };

  const close = () => {
    onClose();
    reset();
    createAlias.reset();
  };

  const builtRoutes: AliasRoute[] = useMemo(() => {
    const toTarget = (m: SelectableProviderModel) => ({
      providerId: m.providerId,
      providerModelId: m.providerModelId,
      region: m.region,
    });
    if (mode === 'passthrough') {
      const m = modelByKey.get(passthroughTarget);
      return m ? [{ target: toTarget(m) }] : [];
    }
    return routes
      .filter((r) => modelByKey.has(r.targetKey))
      .map((r) => ({
        target: toTarget(modelByKey.get(r.targetKey)!),
        conditions: {
          priority: r.priority,
          // Only sent under `weighted`, so a rule_based alias does not carry a
          // stray weight that would silently take effect if its strategy were
          // later switched without revisiting the routes.
          ...(strategy === 'weighted' ? { weight: r.weight } : {}),
        },
      }));
  }, [mode, passthroughTarget, routes, modelByKey, strategy]);

  const prioritiesUnique =
    mode === 'passthrough' || new Set(routes.map((r) => r.priority)).size === routes.length;
  const allRoutesResolved = mode === 'passthrough' || builtRoutes.length === routes.length;
  // The backend refuses a weighted alias with no positive weight (it would
  // degrade to priority order — legal at resolve time, a mistake when writing).
  const weightsValid =
    mode === 'passthrough' || strategy !== 'weighted' || routes.some((r) => r.weight > 0);
  const displayNameMissing = displayName.trim().length === 0;
  const targetsReady = builtRoutes.length > 0;
  const showDisplayNameError = displayNameMissing && (touched.displayName || targetsReady);
  const canSubmit =
    !displayNameMissing &&
    builtRoutes.length > 0 &&
    allRoutesResolved &&
    prioritiesUnique &&
    weightsValid &&
    !createAlias.isPending;

  const handleSubmit = () => {
    const payload: CreateAliasInput = {
      displayName: displayName.trim(),
      capability,
      routes: builtRoutes,
      ...(mode === 'routed' ? { routingStrategy: strategy } : {}),
    };
    createAlias.mutate(payload, {
      onSuccess: (created) => {
        if (created.fitCheck && created.fitCheck.followers > 0) setFitCheck(created.fitCheck);
        else close();
      },
    });
  };

  const addRoute = () =>
    setRoutes((rs) => [
      ...rs,
      { targetKey: '', priority: Math.min(...rs.map((r) => r.priority)) - 10, weight: 50 },
    ]);
  const removeRoute = (idx: number) => setRoutes((rs) => rs.filter((_, i) => i !== idx));
  const setRouteTarget = (idx: number, key: string) =>
    setRoutes((rs) => rs.map((r, i) => (i === idx ? { ...r, targetKey: key } : r)));
  const setRoutePriority = (idx: number, value: string) =>
    setRoutes((rs) => rs.map((r, i) => (i === idx ? { ...r, priority: Number(value) || 0 } : r)));
  const setRouteWeight = (idx: number, value: string) =>
    setRoutes((rs) =>
      rs.map((r, i) => (i === idx ? { ...r, weight: Math.max(0, Number(value) || 0) } : r))
    );
  const totalWeight = routes.reduce((sum, r) => sum + r.weight, 0);

  const renderModelItem = (m: SelectableProviderModel) => {
    const unavailable = unavailableLabel(m);
    return (
      <SelectItem
        id={pointerKey(m)}
        textValue={unavailable ? `${m.displayName} — ${unavailable}` : m.displayName}
      >
        {/*
        `flex-wrap` and no `truncate` on the label: the same shrink-0 chip beside a
        truncating sibling collapsed the model name to zero width in the catalog grid.
        A dropdown row can afford to wrap, so it wraps rather than risking the label
        disappearing at a narrow dialog width.
      */}
        <span className="flex flex-wrap items-center gap-1.5">
          <span>
            {m.displayName} ({m.providerModelId})
          </span>
          {/*
          The alias route editor is where a training-eligible model is most likely
          to be chosen by accident: it is picked once here and then every future
          invocation of the alias inherits it, so an unlabelled choice made now is
          not revisited.
        */}
          <TrainsOnInputChip trainsOnInput={m.trainsOnInput} />
          {unavailable && <span className="text-xs text-text-secondary">— {unavailable}</span>}
        </span>
      </SelectItem>
    );
  };

  return (
    <Dialog isOpen={isOpen} onClose={close} size="lg" aria-label={t('AI_MODELS.ALIASES.CREATE')}>
      {fitCheck ? (
        <div className="space-y-4" data-testid="create-alias-fit-check">
          <h2 className="text-lg font-semibold text-text">{t('AI_MODELS.FIT.TITLE')}</h2>
          <AliasFitCheckPanel fitCheck={fitCheck} />
          <div className="flex justify-end">
            <Button variant="primary" onPress={close}>
              {t('common:ACTIONS.CLOSE')}
            </Button>
          </div>
        </div>
      ) : (
        <>
          <h2 className="text-lg font-semibold text-text">{t('AI_MODELS.ALIASES.CREATE')}</h2>
          <div className="space-y-4 mt-4">
            <p className="text-xs text-text-secondary">{t('AI_MODELS.ALIASES.REQUIRED_HINT')}</p>
            {/* One label. The alias id — what nodes, agents and templates reference — is
            derived from it server-side (slug, suffixed on collision), so there is
            deliberately no "Alias ID" field. The preview below shows the handle an
            author would write into a template body. */}
            <div>
              <Input
                label={`${t('AI_MODELS.FIELDS.DISPLAY_NAME')} *`}
                value={displayName}
                onChange={setDisplayName}
                onBlur={() => setTouched((s) => ({ ...s, displayName: true }))}
                isRequired
                isInvalid={showDisplayNameError}
                aria-describedby={
                  showDisplayNameError
                    ? 'create-alias-display-name-error'
                    : 'create-alias-id-preview'
                }
              />
              {showDisplayNameError ? (
                <p
                  id="create-alias-display-name-error"
                  className="mt-1 text-xs text-danger"
                  role="alert"
                >
                  {t('AI_MODELS.ALIASES.FIELD_REQUIRED', {
                    field: t('AI_MODELS.FIELDS.DISPLAY_NAME'),
                  })}
                </p>
              ) : (
                <p id="create-alias-id-preview" className="mt-1 text-xs text-text-secondary">
                  {displayName.trim()
                    ? t('AI_MODELS.ALIASES.ID_WILL_BE', { id: previewAliasId(displayName) })
                    : t('AI_MODELS.ALIASES.ID_HELP')}
                </p>
              )}
            </div>
            <Select
              label={t('AI_MODELS.FIELDS.CAPABILITY')}
              items={CAPABILITY_OPTIONS}
              selectedKey={capability}
              onSelectionChange={(key) => setCapability(key as Capability)}
            >
              {(item) => (
                <SelectItem id={item.id} textValue={t(item.labelKey)}>
                  {t(item.labelKey)}
                </SelectItem>
              )}
            </Select>
            <Select
              label={t('AI_MODELS.ALIASES.MODE')}
              items={[
                { id: 'passthrough', labelKey: 'AI_MODELS.ALIASES.MODE_PASSTHROUGH' },
                { id: 'routed', labelKey: 'AI_MODELS.ALIASES.MODE_ROUTED' },
              ]}
              selectedKey={mode}
              onSelectionChange={(key) => setMode(key as Mode)}
            >
              {(item) => (
                <SelectItem id={item.id} textValue={t(item.labelKey)}>
                  {t(item.labelKey)}
                </SelectItem>
              )}
            </Select>

            {selectableLoading ? (
              <div className="flex justify-center py-4">
                <Spinner size="md" />
              </div>
            ) : mode === 'passthrough' ? (
              <Select
                label={t('AI_MODELS.ALIASES.TARGET_MODEL')}
                items={providerModels}
                selectedKey={passthroughTarget}
                disabledKeys={disabledModelKeys}
                onSelectionChange={ignoreCleared(setPassthroughTarget)}
                placeholder={t('AI_MODELS.ALIASES.SELECT_MODEL')}
              >
                {renderModelItem}
              </Select>
            ) : (
              <div className="space-y-3">
                <Select
                  label={t('AI_MODELS.ALIASES.STRATEGY.LABEL')}
                  items={STRATEGY_OPTIONS}
                  selectedKey={strategy}
                  onSelectionChange={ignoreCleared((key) => setStrategy(key as RoutingStrategy))}
                >
                  {(item) => (
                    <SelectItem id={item.id} textValue={t(item.labelKey)}>
                      {t(item.labelKey)}
                    </SelectItem>
                  )}
                </Select>
                <p className="text-xs text-text-secondary">
                  {t(STRATEGY_OPTIONS.find((o) => o.id === strategy)?.helpKey ?? '')}
                </p>
                {strategy === 'weighted' && !weightsValid && (
                  <p className="text-xs text-warning" role="alert">
                    {t('AI_MODELS.ALIASES.STRATEGY.WEIGHTED_NEEDS_WEIGHT')}
                  </p>
                )}
                <div className="flex items-center justify-between">
                  <span className="text-sm font-medium text-text">
                    {t('AI_MODELS.ALIASES.ROUTES')}
                  </span>
                  <Button variant="ghost" size="sm" onPress={addRoute}>
                    <Plus className="w-4 h-4" />
                    {t('AI_MODELS.ALIASES.ADD_ROUTE')}
                  </Button>
                </div>
                {routes.map((route, idx) => (
                  <div key={idx} className="flex items-end gap-2">
                    <div className="flex-1 min-w-0">
                      <Select
                        label={t('AI_MODELS.ALIASES.TARGET_MODEL')}
                        items={providerModels}
                        selectedKey={route.targetKey}
                        disabledKeys={disabledModelKeys}
                        onSelectionChange={ignoreCleared((key) => setRouteTarget(idx, key))}
                        placeholder={t('AI_MODELS.ALIASES.SELECT_MODEL')}
                      >
                        {renderModelItem}
                      </Select>
                    </div>
                    <div className="w-24">
                      <Input
                        label={t('AI_MODELS.ALIASES.PRIORITY')}
                        type="number"
                        value={String(route.priority)}
                        onChange={(value) => setRoutePriority(idx, value)}
                      />
                    </div>
                    {strategy === 'weighted' && (
                      <div className="w-28">
                        <Input
                          label={t('AI_MODELS.ALIASES.WEIGHT')}
                          type="number"
                          value={String(route.weight)}
                          onChange={(value) => setRouteWeight(idx, value)}
                        />
                        {totalWeight > 0 && (
                          <p className="mt-1 text-xs text-text-secondary">
                            {t('AI_MODELS.ALIASES.WEIGHT_SHARE', {
                              pct: Math.round((route.weight / totalWeight) * 100),
                            })}
                          </p>
                        )}
                      </div>
                    )}
                    {routes.length > 1 && (
                      <Button variant="ghost" size="sm" onPress={() => removeRoute(idx)}>
                        <X className="w-4 h-4" />
                      </Button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* A rejected create (a route target no longer in the catalog, a policy
          refusal) used to leave the dialog open with no visible change. */}
          {createAlias.isError && (
            <p className="mt-3 text-sm text-danger" role="alert">
              {ApiError.isApiError(createAlias.error)
                ? createAlias.error.toUserMessage()
                : t('AI_MODELS.ALIASES.CREATE_FAILED')}
            </p>
          )}

          <div className="flex justify-end gap-2 pt-4">
            <Button variant="ghost" onPress={close}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button variant="primary" onPress={handleSubmit} isDisabled={!canSubmit}>
              {t('common:ACTIONS.CREATE')}
            </Button>
          </div>
        </>
      )}
    </Dialog>
  );
}
