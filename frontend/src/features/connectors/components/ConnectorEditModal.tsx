/**
 * ConnectorEditModal Component
 *
 * Edit a connector: its name and description, and its settings — rendered from the
 * declaration of the version it runs, in the node settings form, with the settings
 * fixed at create (its identity) read-only. Saving sends the settings as a JSON merge
 * patch over the stored ones.
 */

import { useMemo, useState } from 'react';
import {
  Button,
  Checkbox,
  Input,
  TextArea,
  Dialog,
  Select,
  SelectItem,
  Spinner,
} from '@/shared/components/ui/primitives';
import { Label } from '@/config/design-system';
import { AlertTriangle } from 'lucide-react';
import { useI18n } from '@/i18n';
import { ApiError } from '@/shared/api';
import { formatRelativeTime } from '@/features/asset-detail/utils/metadata-formatters';
import { NodeForm } from '@/features/workflow-canvas/components/NodeForm';
import { formParameters } from '@/features/workflow-canvas/api/nodeTypes';
import {
  jsonSchemaToZod,
  type JSONSchema7,
} from '@/features/workflow-canvas/utils/jsonSchemaToZod';
import { useConnector } from '../api';
import { roleDisplayName } from '../model/roleArn';
import {
  problemsByField,
  refusalProblems,
  translatedProblems,
  settingsForRequest,
  settingsPatch,
  setupOutputNames,
  withOptionalParameters,
  withOptionalSchema,
  type SettingProblem,
} from '../model/settings';
import { webhookReasonText } from '../model/webhook';
import type { Connector, UpdateConnectorInput, VersionRetention } from '../types';
import { VersionRetentionReadout } from './VersionRetentionReadout';

export interface ConnectorEditModalProps {
  connector: Connector | null;
  isOpen: boolean;
  onClose: () => void;
  /**
   * Save the edit. A returned promise that rejects with the service's refusal keeps the
   * dialog open and shows what was refused; otherwise the dialog closes.
   */
  onSave: (updates: UpdateConnectorInput) => void | Promise<unknown>;
}

export function ConnectorEditModal({
  connector,
  isOpen,
  onClose,
  onSave,
}: ConnectorEditModalProps) {
  const { t } = useI18n('settings');
  // ALWAYS hydrate the form from the authoritative detail endpoint before rendering
  // it: only the detail carries the declaration the settings are edited against, and
  // a list row seeding the form once fabricated empty settings that then SAVED. The
  // detail query is cache-shared with the detail page, so this is instant when the
  // data is already loaded.
  const { data: detail } = useConnector(isOpen && connector ? connector.connectorId : '');

  if (!connector) return null;

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="lg"
      className="max-h-[85vh] overflow-y-auto"
      aria-label={t('CONNECTORS.EDIT_TITLE')}
    >
      {detail ? (
        <ConnectorEditForm
          key={detail.connectorId}
          connector={detail}
          onClose={onClose}
          onSave={onSave}
        />
      ) : (
        <div className="flex justify-center p-10" data-testid="connector-edit-loading">
          <Spinner size="sm" />
        </div>
      )}
    </Dialog>
  );
}

interface ConnectorEditFormProps {
  /** The FULL connector detail (never a list summary). */
  connector: Connector;
  onClose: () => void;
  onSave: ConnectorEditModalProps['onSave'];
}

const noop = () => undefined;

/**
 * The statuses in which the server takes a connector's settings without its setup outputs
 * (`manage_connectors.update_connector_config`): waiting for the setup, and running after it.
 */
const OUTPUTS_OPTIONAL_IN: ReadonlySet<string> = new Set(['awaiting_setup', 'active', 'syncing']);

/** The S3 classes a tier may map to (the asset service accepts exactly these). */
const STORAGE_CLASSES = [
  'STANDARD',
  'INTELLIGENT_TIERING',
  'STANDARD_IA',
  'ONEZONE_IA',
  'GLACIER_IR',
  'GLACIER',
  'DEEP_ARCHIVE',
] as const;

function ConnectorEditForm({ connector, onClose, onSave }: ConnectorEditFormProps) {
  const { t } = useI18n(['settings', 'common']);
  const declaration = connector.declaration?.declared ? connector.declaration : undefined;
  // A setting the customer types back after their setup (`setup.outputs`) is edited here
  // too: it is how a wrong value is corrected (read-only only when the type fixes it). The
  // server lets it be absent while the connector waits for its setup and once it runs, so
  // the form does not require it then either.
  const optionalOutputs = useMemo(
    () => (OUTPUTS_OPTIONAL_IN.has(connector.status) ? setupOutputNames(declaration) : []),
    [declaration, connector.status]
  );
  const parameters = useMemo(
    () => withOptionalParameters(formParameters(declaration?.parameters), optionalOutputs),
    [declaration, optionalOutputs]
  );
  const configSchema = useMemo(
    () => withOptionalSchema(declaration?.configSchema, optionalOutputs),
    [declaration, optionalOutputs]
  );
  const zodSchema = useMemo(
    () => jsonSchemaToZod((configSchema ?? {}) as JSONSchema7),
    [configSchema]
  );

  const [name, setName] = useState(connector.name);
  const [description, setDescription] = useState(connector.description ?? '');
  // The form is seeded once from the stored settings; it owns its state from there.
  const [initialSettings] = useState<Record<string, unknown>>(() => ({ ...connector.config }));
  const [values, setValues] = useState<Record<string, unknown>>(initialSettings);
  const [isSaving, setIsSaving] = useState(false);
  // Version retention, history import and storage tiering are the platform's own policy
  // for an S3 connector, beside its declared settings (
  // storage tiering).
  const isS3 = connector.connectorType === 's3';
  const [retentionMode, setRetentionMode] = useState<VersionRetention['mode']>(
    connector.versionRetention?.mode ?? 'inherit'
  );
  const [maxVersions, setMaxVersions] = useState(
    String(
      connector.versionRetention?.maxVersions ??
        connector.effectiveVersionRetention?.maxVersions ??
        10
    )
  );
  const [importHistory, setImportHistory] = useState(Boolean(connector.importHistory));
  const [tieringEnabled, setTieringEnabled] = useState(Boolean(connector.tiering?.enabled));
  const [tierClasses, setTierClasses] = useState({
    online: connector.tiering?.classes.online ?? 'STANDARD',
    nearline: connector.tiering?.classes.nearline ?? 'GLACIER_IR',
    offline: connector.tiering?.classes.offline ?? 'DEEP_ARCHIVE',
  });
  const [refusal, setRefusal] = useState<{
    byField: Record<string, string>;
    unplaced: SettingProblem[];
    config: string;
  } | null>(null);

  const config = settingsForRequest(parameters, values);
  const configJson = JSON.stringify(config);
  const isConfigValid = !declaration || zodSchema.safeParse(config).success;
  const canSave = name.trim().length > 0 && isConfigValid && !isSaving;
  const fieldErrors = refusal && refusal.config === configJson ? refusal.byField : undefined;

  const handleSave = async () => {
    if (!canSave) return;
    const updates: UpdateConnectorInput = {
      name: name.trim(),
      description: description.trim() || undefined,
    };
    // Every mutable setting's current value, null for one cleared; the identity is
    // never sent. A connector whose version declares nothing keeps its settings.
    if (declaration) updates.config = settingsPatch(declaration, connector.config, values);
    if (isS3) {
      const parsedMax = Number.parseInt(maxVersions, 10);
      const validMax = Number.isFinite(parsedMax) && parsedMax >= 0 && parsedMax <= 1000;
      if (retentionMode === 'inherit') {
        updates.versionRetention = { mode: 'inherit' };
      } else if (retentionMode === 'fixed' && validMax) {
        updates.versionRetention = { mode: 'fixed', maxVersions: parsedMax };
      } else if (retentionMode === 'match_s3') {
        updates.versionRetention = validMax
          ? { mode: 'match_s3', maxVersions: parsedMax }
          : { mode: 'match_s3' };
      }
      updates.importHistory = importHistory;
      updates.tiering = { enabled: tieringEnabled, classes: tierClasses };
    }
    setIsSaving(true);
    setRefusal(null);
    try {
      await onSave(updates);
      onClose();
    } catch (error) {
      const { byField, unplaced } = problemsByField(
        parameters,
        translatedProblems(refusalProblems(error), t)
      );
      const named = Object.keys(byField).length > 0 || unplaced.length > 0;
      // A webhook refusal (`409 WEBHOOK_TRANSITION_IN_PROGRESS`, …) has its own copy.
      const message =
        (ApiError.isApiError(error) ? webhookReasonText(error.code, t) : undefined) ??
        (ApiError.isApiError(error) && !/^HTTP \d+ error$/.test(error.message)
          ? error.message
          : t('CONNECTORS.TOAST.UPDATE_FAILED'));
      setRefusal({
        byField,
        unplaced: named ? unplaced : [{ field: '', message }],
        config: configJson,
      });
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <div className="space-y-5" data-testid="connector-edit-modal">
      <div>
        <h2 className="text-xl font-semibold text-text">{t('CONNECTORS.EDIT_TITLE')}</h2>
        <p className="text-sm text-text-secondary font-normal">{connector.name}</p>
        {/* updatedAt is bumped by the backend on every mutation, so this reads
            as the version-deploy time until a later change supersedes it. */}
        {connector.updatedAt && (
          <p
            className="text-xs text-text-secondary mt-0.5"
            title={new Date(connector.updatedAt).toLocaleString()}
            data-testid="connector-edit-last-updated"
          >
            {t('CONNECTORS.DETAIL.LAST_UPDATED')}:{' '}
            {formatRelativeTime(new Date(connector.updatedAt).getTime())}
          </p>
        )}
      </div>

      <div className="space-y-1.5">
        <Label className="text-sm font-medium text-text">{t('CONNECTORS.CONNECTOR_NAME')}</Label>
        <Input
          value={name}
          onChange={setName}
          aria-label={t('CONNECTORS.CONNECTOR_NAME')}
          data-testid="connector-name-input"
        />
      </div>
      <div className="space-y-1.5">
        <Label className="text-sm font-medium text-text">{t('CONNECTORS.DESCRIPTION')}</Label>
        <TextArea
          value={description}
          onChange={setDescription}
          rows={2}
          aria-label={t('CONNECTORS.DESCRIPTION')}
          data-testid="connector-description-input"
        />
      </div>

      {refusal && refusal.unplaced.length > 0 && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-lg border border-danger/40 bg-danger/10 p-3"
          data-testid="connector-edit-refusal"
        >
          <AlertTriangle className="w-4 h-4 text-danger shrink-0 mt-0.5" aria-hidden="true" />
          <ul className="min-w-0 space-y-0.5 text-xs text-text-secondary">
            {refusal.unplaced.map((problem, index) => (
              <li key={`${problem.field}-${index}`}>
                {problem.field ? `${problem.field}: ${problem.message}` : problem.message}
              </li>
            ))}
          </ul>
        </div>
      )}

      {declaration ? (
        <div className="space-y-2">
          {declaration.immutableParameters.length > 0 && (
            <p className="text-xs text-text-secondary" data-testid="connector-edit-fixed-hint">
              {t('CONNECTORS.EDIT.FIXED_SETTINGS_HINT')}
            </p>
          )}
          <NodeForm
            fields={parameters}
            configSchema={configSchema ?? undefined}
            defaultValues={initialSettings}
            readOnlyFields={declaration.immutableParameters}
            hideActions
            validateOnChange
            onSubmit={noop}
            onValuesChange={setValues}
            errors={fieldErrors}
          />
        </div>
      ) : (
        <p className="text-sm text-text-secondary" data-testid="connector-edit-undeclared">
          {t('CONNECTORS.EDIT.SETTINGS_UNDECLARED')}
        </p>
      )}

      {isS3 && (
        <>
          {/* Version retention: the rule, and what is in force. */}
          <div className="space-y-2" data-testid="connector-versions-section">
            <Label className="text-sm font-medium text-text">
              {t('CONNECTORS.VERSIONS.TITLE')}
            </Label>
            <Select
              items={(['inherit', 'fixed', 'match_s3'] as const).map((mode) => ({
                id: mode,
                name: t(`CONNECTORS.VERSIONS.MODE_${mode.toUpperCase()}`),
              }))}
              selectedKey={retentionMode}
              onSelectionChange={(k) => setRetentionMode(k as VersionRetention['mode'])}
              aria-label={t('CONNECTORS.VERSIONS.TITLE')}
              data-testid="connector-retention-mode"
            >
              {(item: { id: string; name: string }) => (
                <SelectItem id={item.id}>{item.name}</SelectItem>
              )}
            </Select>
            {retentionMode !== 'inherit' && (
              <div className="space-y-1">
                <Label className="text-xs text-text-secondary">
                  {t(
                    retentionMode === 'match_s3'
                      ? 'CONNECTORS.VERSIONS.FALLBACK_MAX'
                      : 'CONNECTORS.VERSIONS.MAX'
                  )}
                </Label>
                <Input
                  value={maxVersions}
                  onChange={setMaxVersions}
                  inputMode="numeric"
                  aria-label={t('CONNECTORS.VERSIONS.MAX')}
                  data-testid="connector-retention-max"
                />
              </div>
            )}
            <Checkbox
              isSelected={importHistory}
              onChange={setImportHistory}
              data-testid="connector-import-history"
            >
              {t('CONNECTORS.VERSIONS.IMPORT_HISTORY')}
            </Checkbox>
            <p className="text-xs text-text-secondary">
              {t('CONNECTORS.VERSIONS.IMPORT_HISTORY_DESC')}
            </p>
            <VersionRetentionReadout policy={connector.effectiveVersionRetention} />
          </div>
          {/* Storage tiering (storage tiering): opt into Media Lake-managed
              lifecycle rules (colder moves need them) and map the three tiers. */}
          <div className="space-y-2" data-testid="connector-tiering-section">
            <Label className="text-sm font-medium text-text">{t('CONNECTORS.TIERING.TITLE')}</Label>
            <Checkbox
              isSelected={tieringEnabled}
              onChange={setTieringEnabled}
              isDisabled={connector.tiering?.available === false}
              data-testid="connector-tiering-enabled"
            >
              {t('CONNECTORS.TIERING.ENABLE')}
            </Checkbox>
            <p className="text-xs text-text-secondary">
              {connector.tiering?.available === false
                ? t('CONNECTORS.TIERING.UNAVAILABLE', {
                    reason: connector.tiering.unavailableReason ?? '',
                  })
                : t('CONNECTORS.TIERING.ENABLE_DESC')}
            </p>
            <div className="grid grid-cols-3 gap-2">
              {(['online', 'nearline', 'offline'] as const).map((tier) => (
                <div key={tier} className="space-y-1">
                  <Label className="text-xs text-text-secondary">
                    {t(`CONNECTORS.TIERING.TIER_${tier.toUpperCase()}`)}
                  </Label>
                  <Select
                    items={STORAGE_CLASSES.map((c) => ({ id: c, name: c }))}
                    selectedKey={tierClasses[tier]}
                    onSelectionChange={(k) =>
                      setTierClasses((prev) => ({ ...prev, [tier]: String(k) }))
                    }
                    aria-label={t(`CONNECTORS.TIERING.TIER_${tier.toUpperCase()}`)}
                    data-testid={`connector-tiering-${tier}`}
                  >
                    {(item: { id: string; name: string }) => (
                      <SelectItem id={item.id}>{item.name}</SelectItem>
                    )}
                  </Select>
                </div>
              ))}
            </div>
          </div>
        </>
      )}

      {/* Read-only identity context (edited nowhere): the Worker role the
          provisioner created. */}
      <div className="space-y-1.5">
        <Label className="text-sm font-medium text-text">
          {t('CONNECTORS.DETAIL.WORKER_ROLE')}
        </Label>
        <p
          className="text-xs font-mono text-text-secondary break-all"
          title={connector.connectorRoleArn ?? undefined}
          data-testid="connector-edit-worker-role"
        >
          {roleDisplayName(connector.connectorRoleArn) ?? '-'}
        </p>
      </div>

      <div className="flex justify-end gap-2 pt-2">
        <Button variant="ghost" onPress={onClose} className="text-text-secondary">
          {t('ACTIONS.CANCEL')}
        </Button>
        <Button
          onPress={() => void handleSave()}
          isDisabled={!canSave}
          isPending={isSaving}
          data-testid="connector-save-btn"
        >
          {t('ACTIONS.SAVE')}
        </Button>
      </div>
    </div>
  );
}
