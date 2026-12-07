import { describe, expect, it } from 'vitest';
import {
  AUTH_CHOICES,
  PRIMARY_SECRET_REF,
  buildCreateProviderInput,
  buildCreateTriggerInput,
  curlExample,
  verifierSpec,
} from '../utils/authChoices';

describe('authChoices', () => {
  it('generates a Standard Webhooks secret by default shape', () => {
    const input = buildCreateTriggerInput({
      pipelineId: 'pipe-1',
      triggerInstanceId: 'n_hook',
      type: 'standard_webhooks',
    });
    expect(input).toEqual({
      kind: 'trigger',
      target: { pipelineId: 'pipe-1', triggerInstanceId: 'n_hook' },
      auth: {
        mode: 'all',
        verifiers: [{ type: 'standard_webhooks', config: { secretRef: PRIMARY_SECRET_REF } }],
      },
      secrets: [{ ref: PRIMARY_SECRET_REF, generate: 'standard_webhooks' }],
      mapping: { params: {} },
    });
  });

  it('passes a provider-issued secret through for TwelveLabs', () => {
    const input = buildCreateTriggerInput({
      pipelineId: 'p',
      triggerInstanceId: 'n',
      type: 'twelvelabs',
      providedSecret: 'tl-secret-from-dashboard',
    });
    expect(input.secrets).toEqual([{ ref: PRIMARY_SECRET_REF, value: 'tl-secret-from-dashboard' }]);
  });

  it('refuses a provided-secret choice without the secret', () => {
    expect(() =>
      buildCreateTriggerInput({ pipelineId: 'p', triggerInstanceId: 'n', type: 'twelvelabs' })
    ).toThrow();
  });

  it('creates no secret for keyless verifiers', () => {
    for (const type of ['jwt', 'fal', 'ip_allowlist', 'url_secret'] as const) {
      const input = buildCreateTriggerInput({ pipelineId: 'p', triggerInstanceId: 'n', type });
      expect(input.secrets).toEqual([]);
      expect(input.auth.verifiers[0].config.secretRef).toBeUndefined();
    }
  });

  it('drops empty optional strings but keeps an empty HMAC prefix', () => {
    expect(verifierSpec('hmac', { timestampHeader: '' }).config).toEqual({
      header: 'X-Signature',
      prefix: '',
      encoding: 'hex',
      signedPayload: '{body}',
      secretRef: PRIMARY_SECRET_REF,
    });
  });

  it('every choice has a curl example that targets the URL', () => {
    for (const choice of AUTH_CHOICES) {
      expect(curlExample('https://hooks.example.com/hooks/whk_x', choice.type)).toContain(
        "'https://hooks.example.com/hooks/whk_x'"
      );
    }
  });
});

describe('buildCreateProviderInput', () => {
  it('maps the TwelveLabs custom_id so the consumer can find its job', () => {
    const input = buildCreateProviderInput({
      type: 'twelvelabs',
      providedSecret: 'secret-from-the-dashboard',
      integrationId: 'int-tl',
    });
    expect(input.kind).toBe('provider');
    expect(input.target).toEqual({ integrationId: 'int-tl' });
    expect(input.mapping).toEqual({ params: { job_id: 'data.custom_id', event_type: 'type' } });
  });

  it('fal needs no secret and no target', () => {
    const input = buildCreateProviderInput({ type: 'fal' });
    expect(input.secrets).toEqual([]);
    expect(input.target).toEqual({});
  });
});
