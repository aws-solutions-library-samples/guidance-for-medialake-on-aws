/**
 * CreateIntegrationDialog
 *
 * Dialog for creating a new integration with form fields for a friendly name,
 * description, type, authMethod, credentials (dynamic based on authMethod),
 * tags, and rotation config.
 *
 * The form asks for ONE label. The technical `name` the service resolves
 * credentials by used to be a second, required field next to "Display Name",
 * which read as a request for an identifier — people typed the same words twice
 * or invented a slug. The server now derives it from the display name and
 * suffixes it until unique, so nothing here asks for it.
 *
 * Validates inputs client-side matching backend rules.
 * Uses useCreateIntegration mutation and closes on success.
 */

import { useState, useCallback, useMemo } from 'react';
import { useI18n } from '@/i18n';
import {
  Dialog,
  Button,
  Input,
  TextArea,
  Select,
  SelectItem,
  Switch,
} from '@/shared/components/ui/primitives';
import { useCreateIntegration } from '@/features/integrations/api';
import { ApiError } from '@/shared/api';
import {
  authMethodsForType,
  initialAuthMethodFor,
} from '@/shared/components/integrations/integrationAuthMethods';
import { defaultUrlProvider, oauthRedirectUri } from '@/features/integrations/oauth';
import { IntegrationHelpLink } from './IntegrationHelpLink';
import { IntegrationAccessFields } from './IntegrationAccessFields';
import type {
  IntegrationType,
  AuthMethod,
  CreateIntegrationInput,
} from '@/features/integrations/types';

// Types

export interface CreateIntegrationDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onCreated?: (integrationId: string) => void;
  defaultType?: IntegrationType;
  /**
   * Provider the new integration is for (e.g. a node field's `provider`). When
   * set it is submitted as-is and shown read-only: the deploy refuses an
   * integration whose provider differs from the field's.
   */
  defaultProvider?: string | null;
  /** Auth method to preselect, used only when the chosen type allows it. */
  defaultAuthMethod?: string | null;
  /** Provider page where a key can be obtained; rendered as a link. */
  helpUrl?: string | null;
}

// Constants

const INTEGRATION_TYPES: { id: IntegrationType; labelKey: string }[] = [
  { id: 'inference_provider', labelKey: 'TYPES.INFERENCE_PROVIDER' },
  { id: 'search_provider', labelKey: 'TYPES.SEARCH_PROVIDER' },
  { id: 'storage_connector', labelKey: 'TYPES.STORAGE_CONNECTOR' },
  { id: 'pipeline_node', labelKey: 'TYPES.PIPELINE_NODE' },
  { id: 'secure_value', labelKey: 'TYPES.SECURE_VALUE' },
  { id: 'notification_channel', labelKey: 'TYPES.NOTIFICATION_CHANNEL' },
  { id: 'custom', labelKey: 'TYPES.CUSTOM' },
];
// `storage_connector` is offered for the providers that sign in with OAuth (Box).

/**
 * Auth methods the server will accept for a given type.
 *
 * The API enforces a biconditional in `validate_type_auth_method`: `secure_value`
 * only accepts `opaque`, and `opaque` is only accepted for `secure_value`. Offering
 * the full list regardless of type let the form build a request the server always
 * rejects, and the rejection is a 400 the user had no way to anticipate.
 */

/** Matches the server's `display_name` max_length. */
const MAX_NAME_LENGTH = 255;
const MAX_TAGS = 20;
const MIN_INTERVAL = 1;
const MAX_INTERVAL = 365;

/** Providers offered for a storage connector: those that sign in with OAuth. */
const STORAGE_PROVIDER_OPTIONS: { id: string; labelKey: string }[] = [
  { id: 'box', labelKey: 'PROVIDERS.BOX' },
];

/** Predefined inference provider options shown when type is inference_provider */
const AI_PROVIDER_OPTIONS: { id: string; labelKey: string }[] = [
  { id: 'fireworks', labelKey: 'PROVIDERS.FIREWORKS' },
  { id: 'fal', labelKey: 'PROVIDERS.FAL' },
  { id: 'twelvelabs', labelKey: 'PROVIDERS.TWELVELABS' },
  { id: 'higgsfield', labelKey: 'PROVIDERS.HIGGSFIELD' },
  { id: 'elevenlabs', labelKey: 'PROVIDERS.ELEVENLABS' },
  { id: 'audioshake', labelKey: 'PROVIDERS.AUDIOSHAKE' },
  { id: 'huggingface', labelKey: 'PROVIDERS.HUGGINGFACE' },
  { id: 'openai', labelKey: 'PROVIDERS.OPENAI' },
  { id: 'anthropic', labelKey: 'PROVIDERS.ANTHROPIC' },
  { id: 'cohere', labelKey: 'PROVIDERS.COHERE' },
  { id: 'custom', labelKey: 'PROVIDERS.CUSTOM' },
];

// Component

export function CreateIntegrationDialog({
  isOpen,
  onClose,
  onCreated,
  defaultType,
  defaultProvider,
  defaultAuthMethod,
  helpUrl,
}: CreateIntegrationDialogProps) {
  const { t } = useI18n('integrations');
  const createIntegration = useCreateIntegration();
  const lockedProvider = defaultProvider?.trim() ?? '';

  // Form state
  const [displayName, setDisplayName] = useState('');
  const [description, setDescription] = useState('');
  const [type, setType] = useState<IntegrationType | ''>(defaultType ?? '');
  const [provider, setProvider] = useState(lockedProvider);
  const [authMethod, setAuthMethod] = useState<AuthMethod | ''>(
    initialAuthMethodFor(defaultType ?? '', defaultAuthMethod)
  );
  const [credentials, setCredentials] = useState<Record<string, string>>({});
  const [tags, setTags] = useState<string[]>([]);
  const [nodeTypes, setNodeTypes] = useState<string[]>([]);
  const [allowedHosts, setAllowedHosts] = useState<string[]>([]);
  const [tagInput, setTagInput] = useState('');
  const [rotationEnabled, setRotationEnabled] = useState(false);
  const [intervalDays, setIntervalDays] = useState('90');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [submitError, setSubmitError] = useState('');

  const availableAuthMethods = useMemo(() => authMethodsForType(type), [type]);

  const resetForm = useCallback(() => {
    setDisplayName('');
    setDescription('');
    setType(defaultType ?? '');
    setProvider(lockedProvider);
    setAuthMethod(initialAuthMethodFor(defaultType ?? '', defaultAuthMethod));
    setCredentials({});
    setTags([]);
    setTagInput('');
    setNodeTypes([]);
    setAllowedHosts([]);
    setRotationEnabled(false);
    setIntervalDays('90');
    setErrors({});
    setSubmitError('');
  }, [defaultType, lockedProvider, defaultAuthMethod]);

  const handleClose = useCallback(() => {
    resetForm();
    onClose();
  }, [resetForm, onClose]);

  const validate = useCallback((): boolean => {
    const newErrors: Record<string, string> = {};

    if (!displayName.trim()) {
      newErrors.name = t('VALIDATION.NAME_REQUIRED');
    } else if (displayName.length > MAX_NAME_LENGTH) {
      newErrors.name = t('VALIDATION.NAME_TOO_LONG');
    }

    if (!type) {
      newErrors.type = t('VALIDATION.TYPE_REQUIRED');
    }

    if (!authMethod) {
      newErrors.authMethod = t('VALIDATION.AUTH_METHOD_REQUIRED');
    }

    // The opaque method carries a single stored value with no other identifying
    // field, so an empty one would submit a blank secret and come back as a generic
    // server-side schema error. (Credential validation for the pre-existing auth
    // methods relies on the inputs' isRequired and is out of scope here.)
    if (authMethod === 'opaque' && !credentials.value?.trim()) {
      newErrors.credentials = t('VALIDATION.SECURE_VALUE_REQUIRED');
    }

    if (tags.length > MAX_TAGS) {
      newErrors.tags = t('VALIDATION.TAGS_MAX');
    }

    if (rotationEnabled) {
      const interval = parseInt(intervalDays, 10);
      if (isNaN(interval) || interval < MIN_INTERVAL || interval > MAX_INTERVAL) {
        newErrors.intervalDays = t('VALIDATION.INTERVAL_RANGE');
      }
    }

    setErrors(newErrors);
    return Object.keys(newErrors).length === 0;
  }, [displayName, type, authMethod, credentials, tags, rotationEnabled, intervalDays, t]);

  const handleSubmit = useCallback(() => {
    if (!validate()) return;

    const input: CreateIntegrationInput = {
      displayName: displayName.trim(),
      ...(description.trim() && { description: description.trim() }),
      type: type as IntegrationType,
      ...(provider && { provider }),
      authMethod: authMethod as AuthMethod,
      credentials,
      ...(tags.length > 0 && { tags }),
      ...(nodeTypes.length > 0 && { nodeTypes }),
      ...(allowedHosts.length > 0 && { allowedHosts }),
      ...(rotationEnabled && {
        rotationConfig: {
          enabled: true,
          intervalDays: parseInt(intervalDays, 10),
        },
      }),
    };

    setSubmitError('');
    createIntegration.mutate(input, {
      onSuccess: (data) => {
        const id = (data as { integrationId?: string })?.integrationId ?? '';
        onCreated?.(id);
        handleClose();
      },
      // Without this the dialog stayed open with no visible change when the server
      // rejected the request — the reason only reached the browser console, so a
      // rejected create looked like a dead button.
      onError: (error: unknown) => {
        setSubmitError(
          ApiError.isApiError(error) ? error.toUserMessage() : t('ERRORS.CREATE_FAILED')
        );
      },
    });
  }, [
    validate,
    displayName,
    description,
    type,
    provider,
    authMethod,
    credentials,
    tags,
    nodeTypes,
    allowedHosts,
    rotationEnabled,
    intervalDays,
    createIntegration,
    onCreated,
    handleClose,
    t,
  ]);

  const handleAddTag = useCallback(
    (e: React.KeyboardEvent<HTMLInputElement>) => {
      if (e.key === 'Enter' && tagInput.trim()) {
        e.preventDefault();
        if (tags.length < MAX_TAGS && !tags.includes(tagInput.trim())) {
          setTags((prev) => [...prev, tagInput.trim()]);
        }
        setTagInput('');
      }
    },
    [tagInput, tags]
  );

  const handleRemoveTag = useCallback((tag: string) => {
    setTags((prev) => prev.filter((t) => t !== tag));
  }, []);

  const updateCredential = useCallback((key: string, value: string) => {
    setCredentials((prev) => ({ ...prev, [key]: value }));
  }, []);

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg" aria-label={t('DIALOGS.CREATE_TITLE')}>
      <div className="space-y-6">
        {/* Header */}
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {t('DIALOGS.CREATE_TITLE')}
        </h2>

        {/* The one label the person gives it. The technical key is derived
            server-side, so there is deliberately no second "identifier" field. */}
        <div>
          <Input
            label={t('FORM.NAME')}
            placeholder={t('FORM.NAME_PLACEHOLDER')}
            value={displayName}
            onChange={setDisplayName}
            maxLength={MAX_NAME_LENGTH}
            isRequired
          />
          {errors.name && <p className="text-xs text-danger mt-1">{errors.name}</p>}
        </div>

        <TextArea
          label={t('FORM.DESCRIPTION')}
          placeholder={t('FORM.DESCRIPTION_PLACEHOLDER')}
          value={description}
          onChange={setDescription}
          rows={2}
        />

        <div className="grid grid-cols-2 gap-4">
          <div>
            <Select
              label={t('FORM.TYPE')}
              items={INTEGRATION_TYPES}
              selectedKey={type || null}
              onSelectionChange={(key) => {
                const nextType = key as IntegrationType;
                setType(nextType);
                // A caller-fixed provider survives a type change; only the
                // free inference-provider choice is cleared.
                if (nextType !== type && !lockedProvider) setProvider('');
                // Keep the auth method consistent with the new type rather than
                // leaving a pair the server rejects. `secure_value` has exactly one
                // valid method, so pick it; otherwise drop `opaque` if it was held.
                if (nextType === 'secure_value') {
                  if (authMethod !== 'opaque') {
                    setAuthMethod('opaque');
                    setCredentials({});
                  }
                } else if (authMethod === 'opaque') {
                  setAuthMethod('');
                  setCredentials({});
                }
              }}
              placeholder={t('FORM.TYPE_PLACEHOLDER')}
            >
              {(item) => (
                <SelectItem id={item.id} textValue={t(item.labelKey)}>
                  {t(item.labelKey)}
                </SelectItem>
              )}
            </Select>
            {errors.type && <p className="text-xs text-danger mt-1">{errors.type}</p>}
          </div>
          <div>
            <Select
              label={t('FORM.AUTH_METHOD')}
              items={availableAuthMethods}
              selectedKey={authMethod || null}
              onSelectionChange={(key) => {
                setAuthMethod(key as AuthMethod);
                setCredentials({});
              }}
              placeholder={t('FORM.AUTH_METHOD_PLACEHOLDER')}
            >
              {(item) => (
                <SelectItem id={item.id} textValue={t(item.labelKey)}>
                  {t(item.labelKey)}
                </SelectItem>
              )}
            </Select>
            {errors.authMethod && <p className="text-xs text-danger mt-1">{errors.authMethod}</p>}
          </div>
        </div>

        {/* Provider fixed by the caller (a node field's `provider`) — shown, not
            editable: the deploy refuses an integration for any other provider. */}
        {lockedProvider ? (
          <div>
            <Input label={t('FORM.PROVIDER')} value={lockedProvider} isReadOnly />
            <p className="text-xs text-[var(--color-text-secondary)] mt-1">
              {t('FORM.PROVIDER_LOCKED_HINT')}
            </p>
          </div>
        ) : (
          /* Inference Provider selector — shown when type is inference_provider */
          (type === 'inference_provider' || type === 'storage_connector') && (
            <div>
              <Select
                label={t('FORM.PROVIDER')}
                items={
                  type === 'storage_connector' ? STORAGE_PROVIDER_OPTIONS : AI_PROVIDER_OPTIONS
                }
                selectedKey={provider || null}
                onSelectionChange={(key) => {
                  setProvider(key as string);
                  // Box signs in with OAuth and nothing else.
                  if (key === 'box') {
                    setAuthMethod('oauth2_authorization_code');
                    setCredentials({});
                  }
                }}
                placeholder={t('FORM.PROVIDER_PLACEHOLDER')}
              >
                {(item) => (
                  <SelectItem id={item.id} textValue={t(item.labelKey)}>
                    {t(item.labelKey)}
                  </SelectItem>
                )}
              </Select>
              {errors.provider && <p className="text-xs text-danger mt-1">{errors.provider}</p>}
            </div>
          )
        )}

        <IntegrationHelpLink href={helpUrl} />

        {/* Dynamic credential fields */}
        {authMethod && (
          <CredentialFields
            authMethod={authMethod as AuthMethod}
            integrationType={type as IntegrationType}
            provider={provider}
            credentials={credentials}
            onUpdate={updateCredential}
            t={t}
          />
        )}

        {/* Tags */}
        <div>
          <Input
            label={t('FORM.TAGS')}
            placeholder={t('FORM.TAGS_PLACEHOLDER')}
            value={tagInput}
            onChange={setTagInput}
            onKeyDown={handleAddTag}
          />
          {errors.tags && <p className="text-xs text-danger mt-1">{errors.tags}</p>}
          {tags.length > 0 && (
            <div className="flex flex-wrap gap-1.5 mt-2">
              {tags.map((tag) => (
                <span
                  key={tag}
                  className="inline-flex items-center gap-1 px-2 py-0.5 text-xs rounded-full bg-[var(--color-primary)]/10 text-[var(--color-primary)] border border-[var(--color-primary)]/20"
                >
                  {tag}
                  <button
                    type="button"
                    onClick={() => handleRemoveTag(tag)}
                    className="hover:text-danger cursor-pointer"
                    aria-label={`${t('common:ACTIONS.DELETE')} ${tag}`}
                  >
                    ×
                  </button>
                </span>
              ))}
            </div>
          )}
        </div>

        {/* Who may use it, and where it may go */}
        <IntegrationAccessFields
          nodeTypes={nodeTypes}
          onNodeTypesChange={setNodeTypes}
          allowedHosts={allowedHosts}
          onAllowedHostsChange={setAllowedHosts}
        />

        {/* Rotation config */}
        <div className="space-y-3">
          <Switch isSelected={rotationEnabled} onChange={setRotationEnabled}>
            {t('FORM.ROTATION_ENABLED')}
          </Switch>
          {rotationEnabled && (
            <div className="max-w-xs">
              <Input
                label={t('FORM.ROTATION_INTERVAL')}
                type="number"
                value={intervalDays}
                onChange={setIntervalDays}
              />
              {errors.intervalDays && (
                <p className="text-xs text-danger mt-1">{errors.intervalDays}</p>
              )}
            </div>
          )}
        </div>

        {submitError && (
          <p role="alert" className="text-sm text-danger">
            {submitError}
          </p>
        )}

        {/* Actions */}
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onPress={handleClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button variant="primary" onPress={handleSubmit} isDisabled={createIntegration.isPending}>
            {createIntegration.isPending ? t('common:ACTIONS.SAVING') : t('ACTIONS.CREATE')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

// Credential Fields Sub-component

export function CredentialFields({
  authMethod,
  integrationType,
  provider,
  credentials,
  onUpdate,
  t,
}: {
  authMethod: AuthMethod;
  integrationType?: IntegrationType;
  /** A provider with fixed OAuth addresses (Box) asks for far fewer fields. */
  provider?: string | null;
  credentials: Record<string, string>;
  onUpdate: (key: string, value: string) => void;
  t: (key: string) => string;
}) {
  const isInferenceProvider = integrationType === 'inference_provider';
  const fixedProvider =
    authMethod === 'oauth2_authorization_code' ? defaultUrlProvider(provider) : undefined;

  return (
    <div className="space-y-3">
      <p className="text-sm font-medium text-[var(--color-text)]">{t('FORM.CREDENTIALS')}</p>
      {authMethod === 'opaque' && (
        <Input
          label={t('FORM.SECURE_VALUE')}
          placeholder={t('FORM.SECURE_VALUE_PLACEHOLDER')}
          type="password"
          value={credentials.value ?? ''}
          onChange={(v) => onUpdate('value', v)}
          isRequired
        />
      )}
      {authMethod === 'basic_auth' && (
        <div className="grid grid-cols-2 gap-4">
          <Input
            label={t('FORM.USERNAME')}
            placeholder={t('FORM.USERNAME_PLACEHOLDER')}
            value={credentials.username ?? ''}
            onChange={(v) => onUpdate('username', v)}
            isRequired
          />
          <Input
            label={t('FORM.PASSWORD')}
            placeholder={t('FORM.PASSWORD_PLACEHOLDER')}
            type="password"
            value={credentials.password ?? ''}
            onChange={(v) => onUpdate('password', v)}
            isRequired
          />
        </div>
      )}
      {authMethod === 'api_key' && (
        <div className="space-y-3">
          <Input
            label={t('FORM.API_KEY')}
            placeholder={t('FORM.API_KEY_PLACEHOLDER')}
            type="password"
            value={credentials.apiKey ?? ''}
            onChange={(v) => onUpdate('apiKey', v)}
            isRequired
          />
          {!isInferenceProvider && (
            <div className="grid grid-cols-2 gap-4">
              <Input
                label={t('FORM.HEADER_NAME')}
                placeholder={t('FORM.HEADER_NAME_PLACEHOLDER')}
                value={credentials.headerName ?? ''}
                onChange={(v) => onUpdate('headerName', v)}
              />
              <Input
                label={t('FORM.HEADER_PREFIX')}
                placeholder={t('FORM.HEADER_PREFIX_PLACEHOLDER')}
                value={credentials.headerPrefix ?? ''}
                onChange={(v) => onUpdate('headerPrefix', v)}
              />
            </div>
          )}
        </div>
      )}
      {authMethod === 'aws_iam_role' && (
        <div className="space-y-3">
          <Input
            label={t('FORM.ROLE_ARN')}
            placeholder={t('FORM.ROLE_ARN_PLACEHOLDER')}
            value={credentials.roleArn ?? ''}
            onChange={(v) => onUpdate('roleArn', v)}
            isRequired
          />
          <div className="grid grid-cols-2 gap-4">
            <Input
              label={t('FORM.EXTERNAL_ID')}
              placeholder={t('FORM.EXTERNAL_ID_PLACEHOLDER')}
              value={credentials.externalId ?? ''}
              onChange={(v) => onUpdate('externalId', v)}
            />
            <Input
              label={t('FORM.SESSION_DURATION')}
              type="number"
              value={credentials.sessionDuration ?? ''}
              onChange={(v) => onUpdate('sessionDuration', v)}
            />
          </div>
        </div>
      )}
      {authMethod === 'oauth2_client_credentials' && (
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-4">
            <Input
              label={t('FORM.CLIENT_ID')}
              placeholder={t('FORM.CLIENT_ID_PLACEHOLDER')}
              value={credentials.clientId ?? ''}
              onChange={(v) => onUpdate('clientId', v)}
              isRequired
            />
            <Input
              label={t('FORM.CLIENT_SECRET')}
              placeholder={t('FORM.CLIENT_SECRET_PLACEHOLDER')}
              type="password"
              value={credentials.clientSecret ?? ''}
              onChange={(v) => onUpdate('clientSecret', v)}
              isRequired
            />
          </div>
          <Input
            label={t('FORM.TOKEN_URL')}
            placeholder={t('FORM.TOKEN_URL_PLACEHOLDER')}
            value={credentials.tokenUrl ?? ''}
            onChange={(v) => onUpdate('tokenUrl', v)}
            isRequired
          />
          <Input
            label={t('FORM.SCOPES')}
            placeholder={t('FORM.SCOPES_PLACEHOLDER')}
            value={credentials.scopes ?? ''}
            onChange={(v) => onUpdate('scopes', v)}
          />
        </div>
      )}
      {fixedProvider && (
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-4">
            <Input
              label={t('FORM.CLIENT_ID')}
              placeholder={t('FORM.CLIENT_ID_PLACEHOLDER')}
              value={credentials.clientId ?? ''}
              onChange={(v) => onUpdate('clientId', v)}
              isRequired
            />
            <Input
              label={t('FORM.CLIENT_SECRET')}
              placeholder={t('FORM.CLIENT_SECRET_PLACEHOLDER')}
              type="password"
              value={credentials.clientSecret ?? ''}
              onChange={(v) => onUpdate('clientSecret', v)}
              isRequired
            />
          </div>
          {fixedProvider.extraFields.map((field) => (
            <Input
              key={field}
              label={t(
                `FORM.${field === 'webhookSigningKeyPrimary' ? 'WEBHOOK_KEY_PRIMARY' : 'WEBHOOK_KEY_SECONDARY'}`
              )}
              type="password"
              value={credentials[field] ?? ''}
              onChange={(v) => onUpdate(field, v)}
            />
          ))}
          <p className="text-xs text-[var(--color-text-secondary)]">
            {t('FORM.WEBHOOK_KEYS_HINT')}
          </p>
          <Input label={t('FORM.REDIRECT_URI')} value={oauthRedirectUri()} isReadOnly />
          <p className="text-xs text-[var(--color-text-secondary)]">
            {t('FORM.REDIRECT_URI_HINT')}
          </p>
        </div>
      )}
      {authMethod === 'oauth2_authorization_code' && !fixedProvider && (
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-4">
            <Input
              label={t('FORM.CLIENT_ID')}
              placeholder={t('FORM.CLIENT_ID_PLACEHOLDER')}
              value={credentials.clientId ?? ''}
              onChange={(v) => onUpdate('clientId', v)}
              isRequired
            />
            <Input
              label={t('FORM.CLIENT_SECRET')}
              placeholder={t('FORM.CLIENT_SECRET_PLACEHOLDER')}
              type="password"
              value={credentials.clientSecret ?? ''}
              onChange={(v) => onUpdate('clientSecret', v)}
              isRequired
            />
          </div>
          <Input
            label={t('FORM.AUTHORIZATION_URL')}
            placeholder={t('FORM.AUTHORIZATION_URL_PLACEHOLDER')}
            value={credentials.authorizationUrl ?? ''}
            onChange={(v) => onUpdate('authorizationUrl', v)}
            isRequired
          />
          <Input
            label={t('FORM.TOKEN_URL')}
            placeholder={t('FORM.TOKEN_URL_PLACEHOLDER')}
            value={credentials.tokenUrl ?? ''}
            onChange={(v) => onUpdate('tokenUrl', v)}
            isRequired
          />
          <Input
            label={t('FORM.SCOPES')}
            placeholder={t('FORM.SCOPES_PLACEHOLDER')}
            value={credentials.scopes ?? ''}
            onChange={(v) => onUpdate('scopes', v)}
          />
        </div>
      )}
    </div>
  );
}
