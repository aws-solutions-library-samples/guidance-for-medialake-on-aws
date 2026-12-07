/**
 * Webhooks — API types (mirror of backend/src/webhooks/domain/management.py views).
 */

export type WebhookEndpointKind = 'trigger' | 'provider' | 'callback' | 'connector';

export type WebhookEndpointStatus = 'inactive' | 'active' | 'disabled' | 'paused' | 'revoked';

/** A verifier type, or a preset that expands to one. */
export type WebhookVerifierType =
  | 'hmac'
  | 'standard_webhooks'
  | 'bearer'
  | 'jwt'
  | 'ip_allowlist'
  | 'url_secret'
  | 'jira'
  | 'github'
  | 'twelvelabs'
  | 'fal';

export interface WebhookVerifierSpec {
  type: WebhookVerifierType;
  config: Record<string, unknown>;
}

export interface WebhookAuthPolicy {
  mode: 'all' | 'any';
  verifiers: WebhookVerifierSpec[];
}

export interface WebhookMapping {
  /** Mapped field name → JMESPath over the JSON body. Names are user-chosen. */
  params: Record<string, string>;
  subject?: string | null;
  location?: string | null;
}

export interface WebhookTarget {
  pipelineId?: string;
  triggerInstanceId?: string;
  integrationId?: string;
  connectorId?: string;
}

export interface WebhookSecretInfo {
  ref: string;
  rotating: boolean;
  previousValidUntil: number | null;
}

export interface WebhookEndpoint {
  endpointId: string;
  url: string;
  kind: WebhookEndpointKind;
  status: WebhookEndpointStatus;
  target: WebhookTarget;
  auth: WebhookAuthPolicy;
  secrets: WebhookSecretInfo[];
  mapping: WebhookMapping;
  description: string;
  configVersion: number;
  expiresAt: number | null;
  /** Server-derived: `expiresAt` has passed, so the hooks API refuses every request (404). */
  expired?: boolean;
  /** Present only on the create / rotate / add-secret response. Shown once. */
  revealedSecrets?: Record<string, string>;
}

export type SecretGeneration = 'hmac' | 'standard_webhooks' | 'bearer' | 'token';

export interface WebhookSecretSpec {
  ref: string;
  generate?: SecretGeneration;
  value?: string;
}

export interface CreateWebhookEndpointInput {
  kind: WebhookEndpointKind;
  target: WebhookTarget;
  auth: WebhookAuthPolicy;
  secrets: WebhookSecretSpec[];
  mapping?: WebhookMapping;
  description?: string;
}

export interface UpdateWebhookEndpointInput {
  auth?: WebhookAuthPolicy;
  addSecrets?: WebhookSecretSpec[];
  removeSecrets?: string[];
  mapping?: WebhookMapping;
  description?: string;
  status?: 'active' | 'disabled';
}

export interface WebhookDelivery {
  type: 'delivery' | 'rejection';
  deliveryId?: string;
  status?: 'pending' | 'accepted' | 'failed';
  at: number;
  finishedAt?: number | null;
  executionId?: string | null;
  runStatus?: 'started' | 'rejected' | null;
  runReason?: string | null;
  httpStatus?: number;
  code?: string | null;
  verifiers?: string[] | null;
  senderDeliveryId?: string | null;
  replayOf?: string | null;
}

export interface WebhookTestResult {
  auth: {
    ok: boolean;
    code: string;
    verifiers: { type: string; ok: boolean; code: string }[];
  } | null;
  mapping:
    | { ok: true; fields: Record<string, unknown>; envelope?: Record<string, unknown> | null }
    | { ok: false; code: string; message: string }
    | null;
}

export interface WebhookSettings {
  enabled: boolean;
  allowedVerifiers: WebhookVerifierType[] | null;
  allowUrlSecretAuth: boolean;
  requireSignature: boolean;
  maxEndpoints: number;
  ratePerEndpointRps: number | null;
  ratePerTenantRps: number | null;
  defaultIpAllowlist: string[];
  deliveryRetentionDays: number | null;
}
