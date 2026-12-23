/**
 * ConnectorSetupPanel — the customer-side setup of a connector, step by step.
 *
 * The detail page shows it while the connector is `awaiting_setup`, and again, on request,
 * as "Setup details" once it is active. It reads `GET /connectors/{id}/setup` and builds
 * numbered steps from the view alone: get the template, give it the values, make each
 * secret's key (a stored key is never read back; "Make a new key" makes one and shows it
 * once), fill in the outputs the deployment gave, and Check connection. A pass on a waiting connector makes
 * it active on the server; the connector is read again and the page leaves this state.
 *
 * A `file` template with a download reads: download the file, deploy it in the cloud
 * provider's console, paste each named secret into its hidden field, type the outputs back
 * here, Check connection. The file already holds the values, so they are not listed.
 *
 * Check connection waits until every output is saved: the check would fail without them.
 *
 * Generic: nothing here names a connector type or a provider.
 */

import { useState } from 'react';
import { clsx } from 'clsx';
import {
  AlertTriangle,
  CheckCircle,
  Copy,
  Download,
  Eye,
  EyeOff,
  KeyRound,
  XCircle,
} from 'lucide-react';
import { useI18n } from '@/i18n';
import { PermissionGate } from '@/authorization';
import {
  Button,
  Dialog,
  Input,
  Spinner,
  Surface,
  ToggleButton,
  toast,
} from '@/shared/components/ui/primitives';
import { formatDateTime } from '@/shared/utils/format';
import { logger } from '@/utils/logger';
import {
  useCheckConnectorSetup,
  useConnectorSetup,
  useDownloadSetupTemplate,
  useMakeSetupSecret,
  useUpdateConnector,
} from '../api';
import {
  failedChecks,
  isAwaitingSetup,
  setupRefusalKey,
  setupSecretRefusalKey,
  setupTemplate,
  setupUnavailableDetail,
  setupValueRows,
} from '../model/setup';
import type {
  Connector,
  ConnectorSetupView,
  SetupCheckResult,
  SetupCheckStatus,
  SetupSecretMade,
} from '../types';

const CHECK_STATUS_TEXT: Record<SetupCheckStatus, string> = {
  pass: 'CONNECTORS.SETUP.CHECK_PASS',
  warn: 'CONNECTORS.SETUP.CHECK_WARN',
  fail: 'CONNECTORS.SETUP.CHECK_FAIL',
};

const CHECK_STATUS_CLASSES: Record<SetupCheckStatus, string> = {
  pass: 'bg-status-success-bg text-status-success-text',
  warn: 'bg-status-warning-bg text-status-warning-text',
  fail: 'bg-status-error-bg text-status-error-text',
};

/** One value with its name and a button that puts it on the clipboard. */
export function CopyValue({
  name,
  value,
  mono = true,
}: {
  name: string;
  value: string;
  mono?: boolean;
}) {
  const { t } = useI18n(['settings', 'common']);
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch (err) {
      logger.warn('[ConnectorSetupPanel] Copy failed', {
        name,
        error: err instanceof Error ? err.message : String(err),
      });
    }
  };

  return (
    <div className="flex items-start gap-2" data-testid={`setup-value-${name}`}>
      <div className="min-w-0 flex-1">
        <div className="text-xs text-text-secondary">{name}</div>
        <div
          className={clsx('break-all text-sm text-text', mono && 'font-mono')}
          data-testid={`setup-value-text-${name}`}
        >
          {value}
        </div>
      </div>
      <Button
        size="sm"
        variant="ghost"
        onPress={copy}
        aria-label={t('CONNECTORS.SETUP.COPY_ARIA', { name })}
        data-testid={`setup-copy-${name}`}
      >
        <Copy className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
        {copied ? t('CONNECTORS.SETUP.COPIED') : t('CONNECTORS.SETUP.COPY')}
      </Button>
    </div>
  );
}

function Step({
  index,
  title,
  children,
}: {
  index: number;
  title: string;
  children: React.ReactNode;
}) {
  return (
    <li className="space-y-2" data-testid={`setup-step-${index}`}>
      <div className="flex items-center gap-2">
        <span
          className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-primary/15 text-xs font-semibold text-primary"
          aria-hidden="true"
        >
          {index}
        </span>
        <h3 className="text-sm font-semibold text-text">{title}</h3>
      </div>
      <div className="space-y-2 pl-8">{children}</div>
    </li>
  );
}

/** A refused request, in the user's language, with the server's own words when it gave some. */
function RefusalAlert({
  error,
  fallbackKey,
  messageKey,
  testId,
  children,
}: {
  error: unknown;
  fallbackKey: string;
  /** The message to show instead of the one the code maps to. */
  messageKey?: string;
  testId: string;
  children?: React.ReactNode;
}) {
  const { t } = useI18n(['settings', 'common']);
  const detail = setupUnavailableDetail(error);
  return (
    <div
      role="alert"
      className="space-y-2 rounded-lg border border-status-error-text/40 bg-status-error-bg p-3 text-sm text-status-error-text"
      data-testid={testId}
      data-code={(error as { code?: string } | null)?.code}
    >
      <p className="flex items-start gap-1.5">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
        {t(messageKey ?? setupRefusalKey(error, fallbackKey))}
      </p>
      {detail && (
        <p className="break-words pl-6" data-testid={`${testId}-detail`}>
          {detail}
        </p>
      )}
      {children}
    </div>
  );
}

/** The download of a `file` template. The file is saved by the hook; nothing is kept here. */
function DownloadStep({ index, connectorId }: { index: number; connectorId: string }) {
  const { t } = useI18n(['settings', 'common']);
  const download = useDownloadSetupTemplate();
  const [failure, setFailure] = useState<unknown>(null);

  const handleDownload = () => {
    setFailure(null);
    download.mutate(connectorId, { onError: (err) => setFailure(err) });
  };

  return (
    <Step index={index} title={t('CONNECTORS.SETUP.STEP_DOWNLOAD')}>
      <p className="text-sm text-text-secondary">{t('CONNECTORS.SETUP.STEP_DOWNLOAD_DESC')}</p>
      <Button
        size="sm"
        variant="outline"
        onPress={handleDownload}
        isPending={download.isPending}
        data-testid="setup-download"
      >
        <Download className="mr-1.5 h-4 w-4" aria-hidden="true" />
        {t('CONNECTORS.SETUP.DOWNLOAD')}
      </Button>
      {failure !== null && (
        <RefusalAlert
          error={failure}
          fallbackKey="CONNECTORS.SETUP.DOWNLOAD_FAILED"
          testId="setup-download-error"
        />
      )}
    </Step>
  );
}

/**
 * One declared secret: "Make a new key", then the new key shown once.
 *
 * The key is held in this component's state only. The request hands it here through a
 * callback (the mutation keeps only the name), it is never logged, and it goes when this
 * component unmounts: the panel closing, or another connector (the panel keys each secret
 * by connector). A stored key is never read back, so a lost key is replaced by a new one.
 *
 * On a connector that is not waiting for setup the deployment already uses a key, so the
 * button asks first: that key keeps working for the grace only.
 */
function SetupSecretKey({
  connectorId,
  name,
  waiting,
  paste,
}: {
  connectorId: string;
  name: string;
  waiting: boolean;
  /** A downloaded file: the key is pasted into the file's hidden field at deploy time. */
  paste: boolean;
}) {
  const { t } = useI18n(['settings', 'common']);
  const make = useMakeSetupSecret();
  const [made, setMade] = useState<SetupSecretMade | null>(null);
  const [revealed, setRevealed] = useState(false);
  const [copied, setCopied] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);

  const request = () => {
    setMade(null);
    setRevealed(false);
    setCopied(false);
    setFailure(null);
    make.mutate(
      { connectorId, name, onMade: setMade },
      {
        onError: (err) => setFailure(err),
        // Nothing of the answer stays in the mutation either.
        onSettled: () => make.reset(),
      }
    );
  };

  const handlePress = () => {
    if (waiting) request();
    else setConfirmOpen(true);
  };

  const handleConfirm = () => {
    setConfirmOpen(false);
    request();
  };

  const copy = async () => {
    if (!made) return;
    try {
      await navigator.clipboard.writeText(made.value);
      setCopied(true);
    } catch (err) {
      // The error's own words only: never the key.
      logger.warn('[ConnectorSetupPanel] Copying the new key failed', {
        name,
        error: err instanceof Error ? err.name : 'unknown',
      });
    }
  };

  const validUntil =
    made && !waiting && made.previousValidUntil
      ? formatDateTime(made.previousValidUntil, {
          year: 'numeric',
          month: 'short',
          day: 'numeric',
          hour: '2-digit',
          minute: '2-digit',
          timeZoneName: 'short',
        })
      : '';

  return (
    <li className="space-y-2" data-testid={`setup-secret-${name}`}>
      <div className="flex flex-wrap items-center gap-2 text-sm text-text">
        <KeyRound className="h-4 w-4 text-text-secondary" aria-hidden="true" />
        <span className="font-mono">{name}</span>
        <PermissionGate action="update" subject="Connector">
          <Button
            size="sm"
            variant="outline"
            onPress={handlePress}
            isPending={make.isPending}
            isDisabled={make.isPending}
            aria-label={t('CONNECTORS.SETUP.SECRET.MAKE_ARIA', { name })}
            data-testid={`setup-secret-make-${name}`}
          >
            {t('CONNECTORS.SETUP.SECRET.MAKE')}
          </Button>
        </PermissionGate>
      </div>
      {paste && (
        <p className="pl-6 text-sm text-text-secondary" data-testid={`setup-secret-paste-${name}`}>
          {t('CONNECTORS.SETUP.SECRET_PASTE', { name })}
        </p>
      )}

      {failure !== null && (
        <RefusalAlert
          error={failure}
          fallbackKey="CONNECTORS.SETUP.SECRET.FAILED"
          messageKey={setupSecretRefusalKey(failure)}
          testId={`setup-secret-error-${name}`}
        />
      )}

      {made && (
        <div
          className="space-y-2 rounded-lg border border-border p-3"
          data-testid={`setup-secret-made-${name}`}
        >
          <div className="flex flex-wrap items-end gap-2">
            <Input
              className="min-w-0 flex-1"
              inputClassName="font-mono"
              label={t('CONNECTORS.SETUP.SECRET.FIELD_LABEL', { name })}
              type={revealed ? 'text' : 'password'}
              value={made.value}
              isReadOnly
              autoFocus
              aria-describedby={`setup-secret-once-${name}`}
              data-testid={`setup-secret-value-${name}`}
            />
            <ToggleButton
              size="sm"
              isSelected={revealed}
              onChange={setRevealed}
              data-testid={`setup-secret-reveal-${name}`}
            >
              {revealed ? (
                <EyeOff className="h-3.5 w-3.5" aria-hidden="true" />
              ) : (
                <Eye className="h-3.5 w-3.5" aria-hidden="true" />
              )}
              {t('CONNECTORS.SETUP.SECRET.REVEAL')}
            </ToggleButton>
            <Button
              size="sm"
              variant="ghost"
              onPress={copy}
              aria-label={t('CONNECTORS.SETUP.SECRET.COPY_ARIA', { name })}
              data-testid={`setup-secret-copy-${name}`}
            >
              <Copy className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
              {copied ? t('CONNECTORS.SETUP.COPIED') : t('CONNECTORS.SETUP.COPY')}
            </Button>
          </div>
          <p role="status" className="sr-only" data-testid={`setup-secret-copied-${name}`}>
            {copied ? t('CONNECTORS.SETUP.SECRET.COPIED_STATUS', { name }) : ''}
          </p>
          <div id={`setup-secret-once-${name}`} className="space-y-1 text-xs text-text-secondary">
            <p className="font-medium text-status-warning-text">
              {t('CONNECTORS.SETUP.SECRET.SHOWN_ONCE')}
            </p>
            <p>{t('CONNECTORS.SETUP.SECRET.WAIT_MINUTE')}</p>
            {validUntil && (
              <p data-testid={`setup-secret-valid-until-${name}`}>
                {t('CONNECTORS.SETUP.SECRET.OLD_KEY_UNTIL', { time: validUntil })}
              </p>
            )}
          </div>
        </div>
      )}

      <Dialog
        isOpen={confirmOpen}
        onClose={() => setConfirmOpen(false)}
        size="md"
        aria-label={t('CONNECTORS.SETUP.SECRET.CONFIRM_TITLE', { name })}
      >
        <div data-testid={`setup-secret-confirm-${name}`}>
          <h2 className="mb-2 text-lg font-semibold text-text">
            {t('CONNECTORS.SETUP.SECRET.CONFIRM_TITLE', { name })}
          </h2>
          <p className="mb-2 text-sm text-text-secondary">
            {t('CONNECTORS.SETUP.SECRET.CONFIRM_GRACE')}
          </p>
          <p className="rounded-lg bg-status-warning-bg p-3 text-xs text-text-secondary">
            {t('CONNECTORS.SETUP.SECRET.CONFIRM_TWO_KEYS')}
          </p>
          <div className="mt-6 flex justify-end gap-2">
            <Button variant="ghost" onPress={() => setConfirmOpen(false)}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="primary"
              onPress={handleConfirm}
              data-testid={`setup-secret-confirm-make-${name}`}
            >
              {t('CONNECTORS.SETUP.SECRET.CONFIRM')}
            </Button>
          </div>
        </div>
      </Dialog>
    </li>
  );
}

function TemplateStep({ index, view }: { index: number; view: ConnectorSetupView }) {
  const { t } = useI18n(['settings', 'common']);
  const template = setupTemplate(view);

  return (
    <Step index={index} title={t('CONNECTORS.SETUP.STEP_TEMPLATE')}>
      {template.kind === 'git' && (
        <>
          <p className="text-sm text-text-secondary">{t('CONNECTORS.SETUP.STEP_TEMPLATE_GIT')}</p>
          <CopyValue name={t('CONNECTORS.SETUP.REPO')} value={template.repo} />
          <CopyValue name={t('CONNECTORS.SETUP.PATH')} value={template.path} />
          <CopyValue name={t('CONNECTORS.SETUP.REF')} value={template.ref} />
        </>
      )}
      {template.kind !== 'git' && (
        <p className="text-sm text-text-secondary" data-testid="setup-template-none">
          {t('CONNECTORS.SETUP.STEP_TEMPLATE_NONE')}
        </p>
      )}
    </Step>
  );
}

function OutputsStep({
  index,
  connector,
  outputs,
  saved,
  onSaved,
}: {
  index: number;
  connector: Connector;
  outputs: ConnectorSetupView['outputs'];
  /** Outputs saved from this panel since the view was read. */
  saved: ReadonlySet<string>;
  onSaved: (names: string[]) => void;
}) {
  const { t } = useI18n(['settings', 'common']);
  const update = useUpdateConnector();
  const [draft, setDraft] = useState<Record<string, string>>({});

  const entered = Object.fromEntries(
    Object.entries(draft)
      .map(([name, value]) => [name, value.trim()] as const)
      .filter(([, value]) => value !== '')
  );
  const canSave = Object.keys(entered).length > 0;

  const handleSave = () => {
    const names = Object.keys(entered);
    update.mutate(
      { id: connector.connectorId, data: { config: entered } },
      {
        onSuccess: () => {
          setDraft({});
          onSaved(names);
          toast.success(t('CONNECTORS.SETUP.SAVED'));
        },
        onError: (err) => {
          logger.error('[ConnectorSetupPanel] Saving the outputs failed', { error: err });
          toast.error(t(setupRefusalKey(err, 'CONNECTORS.SETUP.SAVE_FAILED')));
        },
      }
    );
  };

  return (
    <Step index={index} title={t('CONNECTORS.SETUP.STEP_OUTPUTS')}>
      <p className="text-sm text-text-secondary">{t('CONNECTORS.SETUP.STEP_OUTPUTS_DESC')}</p>
      {outputs.map((output) => (
        <div key={output.name} className="space-y-1" data-testid={`setup-output-${output.name}`}>
          <div className="flex items-center justify-between gap-2 text-xs text-text-secondary">
            <span>{output.name}</span>
            <span data-testid={`setup-output-state-${output.name}`}>
              {output.set || saved.has(output.name)
                ? t('CONNECTORS.SETUP.OUTPUT_SET')
                : t('CONNECTORS.SETUP.OUTPUT_NOT_SET')}
            </span>
          </div>
          <Input
            value={draft[output.name] ?? ''}
            onChange={(value) => setDraft((d) => ({ ...d, [output.name]: value }))}
            aria-label={output.name}
            data-testid={`setup-output-input-${output.name}`}
          />
        </div>
      ))}
      <PermissionGate action="update" subject="Connector">
        <Button
          size="sm"
          onPress={handleSave}
          isDisabled={!canSave || update.isPending}
          isPending={update.isPending}
          data-testid="setup-save-outputs"
        >
          {t('CONNECTORS.SETUP.SAVE')}
        </Button>
      </PermissionGate>
    </Step>
  );
}

function CheckRows({ result }: { result: SetupCheckResult }) {
  const { t } = useI18n(['settings', 'common']);
  const failed = failedChecks(result.checks).length > 0;
  const hasWarning = result.checks.some((c) => c.status === 'warn');
  const summaryKey =
    failed || !result.passed
      ? 'CONNECTORS.SETUP.CHECK_FAILED'
      : hasWarning
        ? 'CONNECTORS.SETUP.CHECK_WARNINGS'
        : result.status === 'active'
          ? 'CONNECTORS.SETUP.CHECK_PASSED'
          : 'CONNECTORS.SETUP.CHECK_PASSED_ACTIVE';

  return (
    <div className="space-y-2" data-testid="setup-check-result" data-passed={result.passed}>
      <p
        role="status"
        className={clsx(
          'flex items-center gap-1.5 text-sm font-medium',
          result.passed ? 'text-status-success-text' : 'text-status-error-text'
        )}
      >
        {result.passed ? (
          <CheckCircle className="h-4 w-4" aria-hidden="true" />
        ) : (
          <XCircle className="h-4 w-4" aria-hidden="true" />
        )}
        {t(summaryKey)}
      </p>
      <ul className="space-y-1.5" aria-label={t('CONNECTORS.SETUP.CHECK_RESULTS_ARIA')}>
        {result.checks.map((check) => (
          <li
            key={check.name}
            className="flex items-start gap-2 text-sm"
            data-testid={`setup-check-${check.name}`}
            data-status={check.status}
          >
            <span
              className={clsx(
                'shrink-0 rounded px-1.5 py-0.5 text-xs font-medium',
                CHECK_STATUS_CLASSES[check.status]
              )}
            >
              {t(CHECK_STATUS_TEXT[check.status])}
            </span>
            <span className="min-w-0">
              <span className="font-medium text-text">{check.name}</span>
              {check.message && (
                <span className="block break-words text-text-secondary">{check.message}</span>
              )}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

type StepId = 'download' | 'deploy' | 'template' | 'values' | 'secrets' | 'outputs' | 'check';

/** The steps the view has, in order; the numbers follow what is shown. */
function stepsOf(view: ConnectorSetupView | undefined, valueCount: number): StepId[] {
  if (!view) return ['template', 'check'];
  const withOutputsAndCheck = (head: StepId[]): StepId[] => [
    ...head,
    ...(view.secrets.length > 0 ? (['secrets'] as const) : []),
    ...(view.outputs.length > 0 ? (['outputs'] as const) : []),
    'check',
  ];
  // A downloaded file already holds the values: download it, then deploy it.
  if (setupTemplate(view).kind === 'download') return withOutputsAndCheck(['download', 'deploy']);
  return withOutputsAndCheck(['template', ...(valueCount > 0 ? (['values'] as const) : [])]);
}

export interface ConnectorSetupPanelProps {
  connector: Connector;
}

export function ConnectorSetupPanel({ connector }: ConnectorSetupPanelProps) {
  const { t } = useI18n(['settings', 'common']);
  const connectorId = connector.connectorId;
  const waiting = isAwaitingSetup(connector);
  const setup = useConnectorSetup(connectorId);
  const check = useCheckConnectorSetup();
  const [result, setResult] = useState<SetupCheckResult | null>(null);
  const [savedOutputs, setSavedOutputs] = useState<ReadonlySet<string>>(() => new Set());

  const handleCheck = () => {
    check.mutate(connectorId, {
      onSuccess: (answer) => {
        setResult(answer);
        if (answer.passed && answer.status === 'active') {
          toast.success(t('CONNECTORS.SETUP.CHECK_PASSED'));
        }
      },
      onError: (err) => {
        setResult(null);
        toast.error(t(setupRefusalKey(err, 'CONNECTORS.SETUP.ERRORS.GENERIC')));
      },
    });
  };

  const handleOutputsSaved = (names: string[]) => {
    setSavedOutputs((previous) => new Set([...previous, ...names]));
    // The view's `set` flags are read again, so a reload shows the same state.
    void setup.refetch();
  };

  const view = setup.data;
  const values = view ? setupValueRows(view) : [];
  const fileDownload = !!view && setupTemplate(view).kind === 'download';
  const stepIds = stepsOf(view, values.length);
  const numberOf = (id: StepId) => stepIds.indexOf(id) + 1;
  // The check needs every output; until each is saved it would fail, so it waits.
  const missingOutputs = (view?.outputs ?? [])
    .filter((output) => !output.set && !savedOutputs.has(output.name))
    .map((output) => output.name);

  return (
    <Surface variant="card" className="space-y-5 p-6" data-testid="connector-setup-panel">
      <div className="space-y-1">
        <h2 className="text-lg font-semibold text-text">{t('CONNECTORS.SETUP.TITLE')}</h2>
        <p className="text-sm text-text-secondary">
          {waiting ? t('CONNECTORS.SETUP.DESC') : t('CONNECTORS.SETUP.ACTIVE_NOTE')}
        </p>
        {waiting && (
          <p className="text-xs text-text-secondary" data-testid="setup-reason-waiting">
            {t('CONNECTORS.SETUP.REASON_WAITING')}
          </p>
        )}
      </div>

      {setup.isLoading && (
        <div className="flex items-center gap-2 text-sm text-text-secondary" role="status">
          <Spinner size="sm" />
          {t('CONNECTORS.SETUP.LOADING')}
        </div>
      )}

      {setup.isError && (
        <RefusalAlert
          error={setup.error}
          fallbackKey="CONNECTORS.SETUP.LOAD_FAILED"
          testId="setup-load-error"
        >
          <Button size="sm" variant="outline" onPress={() => void setup.refetch()}>
            {t('CONNECTORS.SETUP.RETRY')}
          </Button>
        </RefusalAlert>
      )}

      {view && (
        <ol className="space-y-5" aria-label={t('CONNECTORS.SETUP.STEPS_ARIA')}>
          {fileDownload ? (
            <>
              <DownloadStep index={numberOf('download')} connectorId={connectorId} />
              <Step index={numberOf('deploy')} title={t('CONNECTORS.SETUP.STEP_DEPLOY')}>
                <p className="text-sm text-text-secondary">
                  {t('CONNECTORS.SETUP.STEP_DEPLOY_DESC')}
                </p>
              </Step>
            </>
          ) : (
            <TemplateStep index={numberOf('template')} view={view} />
          )}

          {!fileDownload && values.length > 0 && (
            <Step index={numberOf('values')} title={t('CONNECTORS.SETUP.STEP_VALUES')}>
              {view.pack && (
                <p className="text-sm text-text-secondary">
                  {t('CONNECTORS.SETUP.STEP_VALUES_PACKED')}
                </p>
              )}
              {values.map((row) => (
                <CopyValue key={row.name} name={row.name} value={row.value} />
              ))}
            </Step>
          )}

          {view.secrets.length > 0 && (
            <Step
              index={numberOf('secrets')}
              title={t(
                fileDownload
                  ? 'CONNECTORS.SETUP.STEP_SECRETS_PASTE'
                  : 'CONNECTORS.SETUP.STEP_SECRETS'
              )}
            >
              <p className="text-sm text-text-secondary">
                {t('CONNECTORS.SETUP.STEP_SECRETS_NOTE')}
              </p>
              <ul className="space-y-3" data-testid="setup-secrets">
                {view.secrets.map((name) => (
                  // Keyed by connector: another connector's panel never shows this key.
                  <SetupSecretKey
                    key={`${connectorId}:${name}`}
                    connectorId={connectorId}
                    name={name}
                    waiting={waiting}
                    paste={fileDownload}
                  />
                ))}
              </ul>
            </Step>
          )}

          {view.outputs.length > 0 && (
            <OutputsStep
              index={numberOf('outputs')}
              connector={connector}
              outputs={view.outputs}
              saved={savedOutputs}
              onSaved={handleOutputsSaved}
            />
          )}

          <Step index={numberOf('check')} title={t('CONNECTORS.SETUP.STEP_CHECK')}>
            <p className="text-sm text-text-secondary">{t('CONNECTORS.SETUP.STEP_CHECK_DESC')}</p>
            <PermissionGate action="update" subject="Connector">
              <Button
                onPress={handleCheck}
                isPending={check.isPending}
                isDisabled={check.isPending || missingOutputs.length > 0}
                aria-describedby={
                  missingOutputs.length > 0 ? 'setup-check-needs-outputs' : undefined
                }
                data-testid="setup-check-button"
              >
                {check.isPending ? t('CONNECTORS.SETUP.CHECKING') : t('CONNECTORS.SETUP.CHECK')}
              </Button>
            </PermissionGate>
            {missingOutputs.length > 0 && (
              <p
                id="setup-check-needs-outputs"
                className="text-xs text-text-secondary"
                data-testid="setup-check-needs-outputs"
              >
                {t('CONNECTORS.SETUP.CHECK_NEEDS_OUTPUTS', { names: missingOutputs.join(', ') })}
              </p>
            )}
            {result && <CheckRows result={result} />}
          </Step>
        </ol>
      )}
    </Surface>
  );
}
