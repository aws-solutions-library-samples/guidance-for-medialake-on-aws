/**
 * PipelineStateDialog — the canvas's State surface.
 *
 * Two tabs:
 *
 * - **Settings** — `settings.state`: enable, group key (with the `{{trigger.*}}`
 *   fields this pipeline's triggers offer), single flight with its caveat, the
 *   shard count, each scope's TTL and size, and "Reset state on next deploy",
 *   which raises the epoch after a confirmation that names what is lost. Saved
 *   to the STORED definition on its own Save (the canvas's unsaved graph edits
 *   are left alone); the backend validates it (`PIPE_049`) and the next deploy
 *   applies it.
 * - **Browse** — the read-only state browser.
 *
 * The canvas has no other pipeline-settings surface, so this dialog is also where
 * the pipeline detail's State view lives.
 */

import { useState } from 'react';
import { Database, RotateCcw } from 'lucide-react';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import {
  Button,
  Checkbox,
  Dialog,
  Input,
  Spinner,
  Switch,
  Tab,
  TabList,
  TabPanel,
  Tabs,
  toast,
} from '@/shared/components/ui/primitives';
import { usePipeline } from '@/features/pipelines/api';
import { useSavePipelineStateSettings } from '@/features/pipelines/api/pipelineState';
import {
  PipelineStateBrowser,
  type PipelineStateSelection,
} from '@/features/pipelines/components/PipelineStateBrowser';
import {
  PIPELINE_STATE_SCOPES,
  type PipelineStateSettingsRequest,
} from '@/features/pipelines/model/pipelineSettings';
import {
  groupKeySuggestions,
  toStateSettings,
  toStateSettingsForm,
  type StateSettingsForm,
} from '@/features/pipelines/model/pipelineStateSettings';
import { useWorkflowPermissions } from '@/authorization';
import { useWorkflowNodes } from '../store';
import { deserializePipeline, serializePipeline } from '../services/pipelineSerializer';

export interface PipelineStateDialogProps {
  pipelineId: string;
  isOpen: boolean;
  onClose: () => void;
  /** Open on the Browse tab at this document. */
  initialSelection?: PipelineStateSelection;
}

export function PipelineStateDialog({
  pipelineId,
  isOpen,
  onClose,
  initialSelection,
}: PipelineStateDialogProps) {
  const { t } = useI18n('workflows');
  const [tab, setTab] = useState<string>(initialSelection ? 'browse' : 'settings');
  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="2xl" aria-label={t('STATE.DIALOG_TITLE')}>
      <h2 className="mb-3 flex items-center gap-2 text-lg font-semibold text-text">
        <Database className="h-4 w-4" aria-hidden />
        {t('STATE.DIALOG_TITLE')}
      </h2>
      <Tabs selectedKey={tab} onSelectionChange={(key) => setTab(String(key))}>
        <TabList aria-label={t('STATE.DIALOG_TITLE')}>
          <Tab id="settings">{t('STATE.TAB_SETTINGS')}</Tab>
          <Tab id="browse">{t('STATE.TAB_BROWSE')}</Tab>
        </TabList>
        <TabPanel id="settings">
          <div className="py-3">
            <PipelineStateSettingsPanel pipelineId={pipelineId} />
          </div>
        </TabPanel>
        <TabPanel id="browse">
          <div className="py-3">
            <PipelineStateBrowser pipelineId={pipelineId} initial={initialSelection} />
          </div>
        </TabPanel>
      </Tabs>
    </Dialog>
  );
}

function toNumber(value: string, fallback: number): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? Math.trunc(parsed) : fallback;
}

function PipelineStateSettingsPanel({ pipelineId }: { pipelineId: string }) {
  const { data: pipeline, isLoading } = usePipeline(pipelineId);
  if (isLoading || !pipeline) return <Spinner size="sm" />;
  const stored = (pipeline.configuration?.settings as Record<string, unknown> | undefined)
    ?.state as PipelineStateSettingsRequest | null | undefined;
  // Keyed on the stored block, so a save (which refetches the record) re-seeds
  // the form from what the server accepted.
  return (
    <PipelineStateSettingsForm
      key={JSON.stringify(stored ?? null)}
      pipelineId={pipelineId}
      pipeline={pipeline}
      stored={stored ?? null}
    />
  );
}

interface PipelineStateSettingsFormProps {
  pipelineId: string;
  pipeline: NonNullable<ReturnType<typeof usePipeline>['data']>;
  stored: PipelineStateSettingsRequest | null;
}

function PipelineStateSettingsForm({
  pipelineId,
  pipeline,
  stored,
}: PipelineStateSettingsFormProps) {
  const { t } = useI18n('workflows');
  const { canUpdate } = useWorkflowPermissions();
  const nodes = useWorkflowNodes();
  const [form, setForm] = useState<StateSettingsForm>(() => toStateSettingsForm(stored));
  const [confirmReset, setConfirmReset] = useState(false);
  const save = useSavePipelineStateSettings(pipelineId);
  const readOnly = !canUpdate;

  const suggestions = groupKeySuggestions(
    nodes.map((n) => ({
      category: (n.data as { category?: string }).category,
      eventParams: (n.data as { eventParams?: Record<string, string> | null }).eventParams,
    }))
  );
  const groupless = Object.entries(form.groupKeyByOrigin)
    .filter(([, template]) => template === null)
    .map(([origin]) => origin);

  const update = (patch: Partial<StateSettingsForm>) => setForm((prev) => ({ ...prev, ...patch }));
  const updateScope = (
    scope: (typeof PIPELINE_STATE_SCOPES)[number],
    patch: Partial<StateSettingsForm['scopes'][typeof scope]>
  ) =>
    setForm((prev) => ({
      ...prev,
      scopes: { ...prev.scopes, [scope]: { ...prev.scopes[scope], ...patch } },
    }));

  const onSave = async () => {
    // The stored graph, through the same round trip the canvas loads and saves
    // with, so this write changes settings.state and nothing else.
    const { nodes: storedNodes, edges, settings } = deserializePipeline(pipeline.configuration);
    const payload = serializePipeline(storedNodes, edges, settings, { name: pipeline.name });
    try {
      await save.mutateAsync({
        configuration: payload.configuration as unknown as Record<string, unknown>,
        state: toStateSettings(form),
      });
      toast.success(t('STATE.SAVED'));
    } catch (error) {
      toast.error(
        t('STATE.SAVE_ERROR', {
          message: error instanceof Error ? error.message : String(error ?? ''),
        })
      );
    }
  };

  return (
    <div className="flex flex-col gap-4" data-testid="pipeline-state-settings">
      {readOnly && <p className="text-sm text-text-secondary">{t('STATE.READ_ONLY')}</p>}
      <div>
        <Switch
          isSelected={form.enabled}
          isDisabled={readOnly}
          onChange={(enabled) =>
            setForm((prev) => ({
              ...prev,
              enabled,
              // Turning state on with nothing enabled would declare an empty store.
              scopes:
                enabled && !Object.values(prev.scopes).some((s) => s.enabled)
                  ? { ...prev.scopes, pipeline: { ...prev.scopes.pipeline, enabled: true } }
                  : prev.scopes,
            }))
          }
        >
          {t('STATE.ENABLE')}
        </Switch>
        <p className="mt-1 text-xs text-text-secondary">{t('STATE.ENABLE_HINT')}</p>
      </div>

      {form.enabled && (
        <>
          <div>
            <Input
              label={t('STATE.GROUP_KEY')}
              value={form.groupKey}
              isDisabled={readOnly}
              onChange={(groupKey) => update({ groupKey })}
              placeholder={suggestions[0]}
              size="sm"
            />
            <p className="mt-1 text-xs text-text-secondary">
              {t('STATE.GROUP_KEY_HINT', { example: suggestions[0] })}
            </p>
            {!readOnly && (
              <div className="mt-1 flex flex-wrap items-center gap-1">
                <span className="text-xs text-text-secondary">
                  {t('STATE.GROUP_KEY_SUGGESTIONS')}
                </span>
                {suggestions.map((s) => (
                  <Button key={s} size="sm" variant="ghost" onPress={() => update({ groupKey: s })}>
                    <span className="font-mono text-xs">{s}</span>
                  </Button>
                ))}
              </div>
            )}
            {groupless.length > 0 && (
              <p className="mt-1 text-xs text-text-secondary">
                {t('STATE.GROUPLESS_ORIGINS', { origins: groupless.join(', ') })}
              </p>
            )}
          </div>

          <div>
            <Switch
              isSelected={form.singleFlight}
              isDisabled={readOnly}
              onChange={(singleFlight) => update({ singleFlight })}
            >
              {t('STATE.SINGLE_FLIGHT')}
            </Switch>
            <p className="mt-1 text-xs text-text-secondary">{t('STATE.SINGLE_FLIGHT_HINT')}</p>
          </div>

          <div>
            <Input
              label={t('STATE.PARTITIONS')}
              type="number"
              min={1}
              max={16}
              value={String(form.partitions)}
              isDisabled={readOnly}
              onChange={(value) => update({ partitions: toNumber(value, form.partitions) })}
              size="sm"
            />
            <p className="mt-1 text-xs text-text-secondary">{t('STATE.PARTITIONS_HINT')}</p>
          </div>

          <fieldset className="flex flex-col gap-2">
            <legend className="text-sm font-medium text-text">{t('STATE.SCOPES')}</legend>
            {PIPELINE_STATE_SCOPES.map((scope) => {
              const value = form.scopes[scope];
              const label = t(`STATE.SCOPE_${toKeySegment(scope)}`);
              return (
                <div key={scope} className="flex flex-wrap items-end gap-2">
                  <Checkbox
                    isSelected={value.enabled}
                    isDisabled={readOnly}
                    onChange={(enabled) => updateScope(scope, { enabled })}
                    aria-label={t('STATE.SCOPE_ENABLE', { scope: label })}
                  >
                    {label}
                  </Checkbox>
                  {value.enabled && (
                    <>
                      <Input
                        label={t('STATE.TTL_DAYS')}
                        type="number"
                        min={1}
                        max={1095}
                        value={String(value.ttlDays)}
                        isDisabled={readOnly}
                        onChange={(v) =>
                          updateScope(scope, { ttlDays: toNumber(v, value.ttlDays) })
                        }
                        size="sm"
                      />
                      <Input
                        label={t('STATE.MAX_BYTES')}
                        type="number"
                        min={1024}
                        value={String(value.maxDocumentBytes)}
                        isDisabled={readOnly}
                        onChange={(v) =>
                          updateScope(scope, {
                            maxDocumentBytes: toNumber(v, value.maxDocumentBytes),
                          })
                        }
                        size="sm"
                      />
                    </>
                  )}
                </div>
              );
            })}
          </fieldset>

          {stored && (
            <div className="flex flex-wrap items-center gap-2">
              {form.resetOnNextDeploy ? (
                <>
                  <p className="text-sm text-warning">
                    {t('STATE.RESET_PENDING', { epoch: form.epoch + 1 })}
                  </p>
                  <Button
                    size="sm"
                    variant="ghost"
                    onPress={() => update({ resetOnNextDeploy: false })}
                  >
                    {t('STATE.RESET_UNDO')}
                  </Button>
                </>
              ) : (
                <Button
                  size="sm"
                  variant="ghost"
                  isDisabled={readOnly}
                  onPress={() => setConfirmReset(true)}
                >
                  <RotateCcw className="h-3.5 w-3.5" aria-hidden />
                  {t('STATE.RESET_EPOCH')}
                </Button>
              )}
            </div>
          )}
        </>
      )}

      {!readOnly && (
        <div className="flex justify-end">
          <Button variant="primary" onPress={onSave} isDisabled={save.isPending}>
            {save.isPending && <Spinner size="sm" />}
            {t('STATE.SAVE')}
          </Button>
        </div>
      )}

      <Dialog
        isOpen={confirmReset}
        onClose={() => setConfirmReset(false)}
        size="sm"
        aria-label={t('STATE.RESET_CONFIRM_TITLE')}
      >
        <h3 className="mb-2 text-base font-semibold text-text">{t('STATE.RESET_CONFIRM_TITLE')}</h3>
        <p className="mb-4 text-sm text-text-secondary">{t('STATE.RESET_CONFIRM_BODY')}</p>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onPress={() => setConfirmReset(false)}>
            {t('STATE.RESET_UNDO')}
          </Button>
          <Button
            variant="danger"
            onPress={() => {
              update({ resetOnNextDeploy: true });
              setConfirmReset(false);
            }}
          >
            {t('STATE.RESET_CONFIRM')}
          </Button>
        </div>
      </Dialog>
    </div>
  );
}
