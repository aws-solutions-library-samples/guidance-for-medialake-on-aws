/**
 * McpServerWizard.
 *
 * Endpoint → Authentication → Checks → Finished. Registering answers 202
 * `validating`; the wizard polls the server until its checks end. A secret is
 * typed once and never shown again. A Sign in (user-delegated) server shows
 * the redirect URL to add to the OAuth client before anyone signs in. Leaving
 * after registering never deletes the server silently.
 */
import { useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import {
  Button,
  Dialog,
  Input,
  Radio,
  RadioGroup,
  Spinner,
} from '@/shared/components/ui/primitives';
import {
  readServer,
  registerServer,
  serverKeys,
  type CredentialKind,
  type McpServer,
  type OwnerScope,
} from './serversApi';
import { needsFirstSignIn, ServerFirstSignIn } from './ServerFirstSignIn';

type Step = 'endpoint' | 'auth' | 'checks' | 'done';
const STILL_CHECKING_MS = 120_000;
const POLL_MS = 4000;

const isHttps = (v: string) => {
  try {
    return new URL(v).protocol === 'https:';
  } catch {
    return false;
  }
};

function reasonText(t: (k: string, o?: Record<string, unknown>) => string, reason: string): string {
  const known: Record<string, string> = {
    unreachable: t('agents:WIZARD.REASON_UNREACHABLE', {
      defaultValue: "The server couldn't be reached over HTTPS.",
    }),
    'authorization-pending': t('agents:WIZARD.REASON_AUTH_PENDING', {
      defaultValue: 'The server needs a first sign-in before its tools can be listed.',
    }),
    'callback-url-missing': t('agents:WIZARD.REASON_CALLBACK_MISSING', {
      defaultValue:
        'The sign-in provider gave no redirect URL, so no one can sign in to this server.',
    }),
    'address-not-allowed': t('agents:WIZARD.REASON_ADDRESS', {
      defaultValue: "The server's address isn't allowed.",
    }),
    'no-tools': t('agents:WIZARD.REASON_NO_TOOLS', { defaultValue: 'The server lists no tools.' }),
  };
  return known[reason] ?? reason;
}

export function McpServerWizard({
  ownerScope,
  teamId,
  onClose,
}: {
  ownerScope: OwnerScope;
  teamId?: string;
  onClose: () => void;
}) {
  const { t } = useI18n(['agents']);
  const { can } = usePermission();
  const queryClient = useQueryClient();
  const machineAllowed = can('manage', 'PlatformAgent') || can('manage', 'Agent');
  const [step, setStep] = useState<Step>('endpoint');
  const [name, setName] = useState('');
  const [endpoint, setEndpoint] = useState('');
  const [touched, setTouched] = useState<Record<string, boolean>>({});
  const [kind, setKind] = useState<CredentialKind>('none');
  const [apiKey, setApiKey] = useState('');
  const [headerName, setHeaderName] = useState('');
  const [prefix, setPrefix] = useState('');
  const [provider, setProvider] = useState('');
  const [scopes, setScopes] = useState('');
  const [clientId, setClientId] = useState('');
  const [clientSecret, setClientSecret] = useState('');
  const [discoveryUrl, setDiscoveryUrl] = useState('');
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [server, setServer] = useState<McpServer | null>(null);
  const [slow, setSlow] = useState(false);
  const [copied, setCopied] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const started = useRef<number>(0);

  const nameError =
    touched.name && !name.trim()
      ? t('agents:WIZARD.NAME_REQUIRED', { defaultValue: 'Enter a name.' })
      : null;
  const endpointError =
    touched.endpoint && !isHttps(endpoint)
      ? t('agents:WIZARD.ENDPOINT_HTTPS', { defaultValue: 'Enter an https:// address.' })
      : null;
  const oauth = kind === 'user-delegated' || kind === 'm2m';
  const authValid =
    kind === 'none' ||
    (kind === 'api-key' && apiKey.trim() !== '') ||
    (oauth &&
      provider.trim() !== '' &&
      clientId.trim() !== '' &&
      clientSecret !== '' &&
      isHttps(discoveryUrl));

  // Poll the registered server until its checks end.
  useEffect(() => {
    // Poll while checking, and while a first sign-in may restart the checks.
    if (
      step !== 'checks' ||
      !server ||
      (server.status !== 'validating' && !needsFirstSignIn(server))
    )
      return undefined;
    const id = window.setTimeout(async () => {
      try {
        const next = await readServer(server.id);
        setServer(next);
        if (Date.now() - started.current > STILL_CHECKING_MS) setSlow(true);
      } catch {
        // keep polling; the list shows the server's status either way
      }
    }, POLL_MS);
    return () => window.clearTimeout(id);
  }, [step, server]);

  const submit = async () => {
    setSubmitError(null);
    const profile: Record<string, unknown> & { kind: CredentialKind } = { kind };
    if (kind === 'api-key') {
      profile.apiKey = apiKey;
      if (headerName.trim()) profile.apiKeyHeaderName = headerName.trim();
      if (prefix.trim()) profile.apiKeyPrefix = prefix.trim();
    }
    if (oauth) {
      Object.assign(profile, {
        provider: provider.trim(),
        scopes: scopes.split(/[\s,]+/).filter(Boolean),
        clientId: clientId.trim(),
        clientSecret,
        discoveryUrl: discoveryUrl.trim(),
      });
    }
    try {
      const saved = await registerServer({
        ownerScope,
        ...(teamId ? { teamId } : {}),
        displayName: name.trim(),
        endpoint: endpoint.trim(),
        credentialProfile: profile,
      });
      // The secret leaves the form once it is sent (never shown again).
      setApiKey('');
      setClientSecret('');
      started.current = Date.now();
      setServer(saved);
      setStep('checks');
      void queryClient.invalidateQueries({ queryKey: serverKeys.all });
    } catch (error) {
      const e = error as { status?: number; message?: string } | null;
      if (e?.status === 403)
        setSubmitError(
          t('agents:WIZARD.FORBIDDEN', { defaultValue: "You can't add servers here." })
        );
      else if (e?.status === 422) {
        setStep('endpoint');
        setSubmitError(
          e.message || t('agents:WIZARD.INVALID', { defaultValue: "The server wasn't accepted." })
        );
      } else
        setSubmitError(
          t('agents:WIZARD.FAILED', { defaultValue: "The server couldn't be added. Retry." })
        );
    }
  };

  const close = () => {
    if (step === 'endpoint' && !name && !endpoint) return onClose();
    setLeaving(true);
  };

  const reasons = (server?.validationReport?.reasons as string[] | undefined) ?? [];
  const callbackUrl = server?.credentialProfile?.callbackUrl ?? null;

  return (
    <Dialog
      isOpen
      onClose={close}
      size="lg"
      aria-label={t('agents:WIZARD.TITLE', { defaultValue: 'Add an MCP server' })}
    >
      <div className="flex flex-col gap-4">
        <h2 className="text-lg font-medium">
          {t('agents:WIZARD.TITLE', { defaultValue: 'Add an MCP server' })}
        </h2>

        {leaving ? (
          <div className="flex flex-col gap-3">
            <p>
              {!server
                ? t('agents:WIZARD.DISCARD', { defaultValue: 'Discard this server?' })
                : server.status === 'validating'
                  ? t('agents:WIZARD.LEAVE_CHECKING', {
                      defaultValue:
                        'The server is added and still being checked. You can delete it from the list when the checks end.',
                    })
                  : t('agents:WIZARD.LEAVE_ADDED', {
                      defaultValue:
                        'The server is added and waiting for approval. You can delete it from the list.',
                    })}
            </p>
            <div className="flex justify-end gap-2">
              {!server && (
                <Button variant="ghost" onPress={() => setLeaving(false)}>
                  {t('agents:WIZARD.KEEP_EDITING', { defaultValue: 'Keep editing' })}
                </Button>
              )}
              <Button variant="primary" onPress={onClose}>
                {!server
                  ? t('agents:WIZARD.DISCARD_OK', { defaultValue: 'Discard' })
                  : t('agents:WIZARD.CLOSE', { defaultValue: 'Close' })}
              </Button>
            </div>
          </div>
        ) : null}

        {!leaving && step === 'endpoint' && (
          <div className="flex flex-col gap-3">
            <Input
              label={t('agents:WIZARD.NAME', { defaultValue: 'Name' })}
              value={name}
              onChange={setName}
              onBlur={() => setTouched((x) => ({ ...x, name: true }))}
              isInvalid={!!nameError}
            />
            {nameError && <p className="text-xs text-danger">{nameError}</p>}
            <Input
              label={t('agents:WIZARD.ENDPOINT', {
                defaultValue: 'Server address (https://…/mcp)',
              })}
              value={endpoint}
              onChange={setEndpoint}
              onBlur={() => setTouched((x) => ({ ...x, endpoint: true }))}
              isInvalid={!!endpointError}
            />
            {endpointError && <p className="text-xs text-danger">{endpointError}</p>}
            {submitError && <p role="alert">{submitError}</p>}
            <div className="flex justify-end">
              <Button
                variant="primary"
                isDisabled={!name.trim() || !isHttps(endpoint)}
                onPress={() => setStep('auth')}
              >
                {t('agents:WIZARD.NEXT', { defaultValue: 'Next' })}
              </Button>
            </div>
          </div>
        )}

        {!leaving && step === 'auth' && (
          <div className="flex flex-col gap-3">
            <RadioGroup
              label={t('agents:WIZARD.AUTH', { defaultValue: 'How the server is signed in to' })}
              value={kind}
              onChange={(v) => setKind(v as CredentialKind)}
            >
              <Radio value="none">
                {t('agents:WIZARD.AUTH_NONE', { defaultValue: 'No sign-in' })}
              </Radio>
              <Radio value="api-key">
                {t('agents:WIZARD.AUTH_KEY', { defaultValue: 'API key' })}
              </Radio>
              <Radio value="user-delegated">
                {t('agents:WIZARD.AUTH_USER', { defaultValue: 'Each user signs in' })}
              </Radio>
              {machineAllowed && (
                <Radio value="m2m">
                  {t('agents:WIZARD.AUTH_M2M', { defaultValue: 'Machine credentials' })}
                </Radio>
              )}
            </RadioGroup>
            {kind === 'api-key' && (
              <>
                <Input
                  type="password"
                  label={t('agents:WIZARD.API_KEY', { defaultValue: 'API key' })}
                  value={apiKey}
                  onChange={setApiKey}
                />
                <Input
                  label={t('agents:WIZARD.HEADER', { defaultValue: 'Header name (optional)' })}
                  value={headerName}
                  onChange={setHeaderName}
                />
                <Input
                  label={t('agents:WIZARD.PREFIX', { defaultValue: 'Value prefix (optional)' })}
                  value={prefix}
                  onChange={setPrefix}
                />
                <p className="text-xs opacity-70">
                  {t('agents:WIZARD.SECRET_NOTE', {
                    defaultValue: 'It is stored encrypted and never shown again.',
                  })}
                </p>
              </>
            )}
            {oauth && (
              <>
                <Input
                  label={t('agents:WIZARD.PROVIDER', { defaultValue: 'Provider name' })}
                  value={provider}
                  onChange={setProvider}
                />
                <Input
                  label={t('agents:WIZARD.SCOPES', { defaultValue: 'Scopes (space separated)' })}
                  value={scopes}
                  onChange={setScopes}
                />
                <Input
                  label={t('agents:WIZARD.CLIENT_ID', { defaultValue: 'Client id' })}
                  value={clientId}
                  onChange={setClientId}
                />
                <Input
                  type="password"
                  label={t('agents:WIZARD.CLIENT_SECRET', { defaultValue: 'Client secret' })}
                  value={clientSecret}
                  onChange={setClientSecret}
                />
                <Input
                  label={t('agents:WIZARD.DISCOVERY', {
                    defaultValue: 'Discovery URL (https://…/.well-known/…)',
                  })}
                  value={discoveryUrl}
                  onChange={setDiscoveryUrl}
                />
                <p className="text-xs opacity-70">
                  {t('agents:WIZARD.SECRET_NOTE', {
                    defaultValue: 'It is stored encrypted and never shown again.',
                  })}
                </p>
              </>
            )}
            {submitError && <p role="alert">{submitError}</p>}
            <div className="flex justify-between">
              <Button variant="ghost" onPress={() => setStep('endpoint')}>
                {t('agents:WIZARD.BACK', { defaultValue: 'Back' })}
              </Button>
              <Button variant="primary" isDisabled={!authValid} onPress={() => void submit()}>
                {t('agents:WIZARD.ADD_AND_CHECK', { defaultValue: 'Add and check' })}
              </Button>
            </div>
          </div>
        )}

        {!leaving && step === 'checks' && server && (
          <div className="flex flex-col gap-3">
            {server.status === 'validating' ? (
              <p role="status" className="flex items-center gap-2">
                <Spinner size="sm" />
                {t('agents:WIZARD.CHECKING', {
                  defaultValue:
                    'Checking: reachable over HTTPS, MCP version, address, tools and their descriptions…',
                })}
              </p>
            ) : needsFirstSignIn(server) ? (
              <ServerFirstSignIn server={server} canEdit />
            ) : server.status === 'failed-validation' ? (
              <div role="alert" className="flex flex-col gap-1">
                <p>{t('agents:WIZARD.CHECKS_FAILED', { defaultValue: 'The checks failed:' })}</p>
                <ul className="list-disc pl-5 text-sm">
                  {(reasons.length ? reasons : ['unreachable']).map((r) => (
                    <li key={r}>{reasonText(t, r)}</li>
                  ))}
                </ul>
              </div>
            ) : (
              <p role="status">
                {server.approvalStatus === 'approved'
                  ? t('agents:WIZARD.DONE_APPROVED', {
                      defaultValue: 'Approved, off by default. Users turn it on in the chat.',
                    })
                  : t('agents:WIZARD.DONE_PENDING', {
                      defaultValue: 'Added. It waits for approval before anyone can use it.',
                    })}
              </p>
            )}
            {slow && server.status === 'validating' && (
              <p className="text-xs">
                {t('agents:WIZARD.STILL_CHECKING', {
                  defaultValue:
                    'Still checking. You can close this; the server keeps its status in the list.',
                })}
              </p>
            )}
            {kind === 'user-delegated' && callbackUrl && (
              <div className="flex flex-col gap-1">
                <Input
                  label={t('agents:WIZARD.CALLBACK', { defaultValue: 'Redirect URL' })}
                  value={callbackUrl}
                  isReadOnly
                />
                <p className="text-xs opacity-70">
                  {t('agents:WIZARD.CALLBACK_NOTE', {
                    defaultValue:
                      "Add this to the OAuth client's allowed redirect URIs before anyone signs in.",
                  })}
                </p>
                <div>
                  <Button
                    size="sm"
                    onPress={() => {
                      void navigator.clipboard?.writeText(callbackUrl);
                      setCopied(true);
                    }}
                  >
                    {t('agents:WIZARD.COPY', { defaultValue: 'Copy URL' })}
                  </Button>
                  {copied && (
                    <span role="status" className="ml-2 text-xs">
                      {t('agents:WIZARD.COPIED', { defaultValue: 'URL copied.' })}
                    </span>
                  )}
                </div>
              </div>
            )}
            <div className="flex justify-end">
              <Button variant="primary" onPress={onClose}>
                {t('agents:WIZARD.CLOSE', { defaultValue: 'Close' })}
              </Button>
            </div>
          </div>
        )}
      </div>
    </Dialog>
  );
}
