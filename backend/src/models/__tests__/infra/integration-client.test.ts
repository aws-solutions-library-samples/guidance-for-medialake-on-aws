/**
 * Unit tests for infra/integration-client.ts — the credential-resolution path
 * every non-Bedrock provider depends on.
 *
 * These pin down two things that were broken and silently blocked provider
 * onboarding entirely (observed live against a dev environment as a bare
 * `401 Invalid or expired authentication token`):
 *
 *  1. **The caller must be proven, and name its service id.** A REQUEST
 *     authorizer sees no `requestContext.identity.userArn` and API Gateway does
 *     not verify SigV4 on a CUSTOM method, so the call carries a signed identity
 *     proof (a presigned `sts:GetCallerIdentity` the authorizer redeems at STS)
 *     and `X-Source-Service` selects which of the role's ids it acts as. Without
 *     them the IAM strategy fails closed and every models→integrations call 401s
 *     no matter how correct the signature.
 *  2. **The URL must not double its slash.** `PLATFORM_API_BASE_URL` is wired
 *     with a trailing `/v1/`, so a naive join produced `/v1//integrations/...`,
 *     which changes both the request path and the SigV4 canonical path.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

const ENDPOINT_WITH_V1_SLASH = 'https://a1b2c3d4e5.execute-api.us-east-1.amazonaws.com/v1/';

// Credentials must resolve for SigV4 signing; supply static ones.
process.env.AWS_ACCESS_KEY_ID = 'AKIAIOSFODNN7EXAMPLE';
process.env.AWS_SECRET_ACCESS_KEY = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY';
process.env.AWS_REGION = 'us-east-1';
process.env.PLATFORM_API_BASE_URL = ENDPOINT_WITH_V1_SLASH;

const mockSend = vi.fn();
vi.mock('@aws-sdk/client-secrets-manager', () => ({
    SecretsManagerClient: class {
        send = mockSend;
    },
    GetSecretValueCommand: class {
        constructor(public input: unknown) {}
    },
}));

const { getIntegration, resolveProviderCredentials, _setFetchFn, _resetFetchFn } = await import(
    '../../infra/integration-client.js'
);

const INTEGRATION = {
    integrationId: '47c5af70-749c-4ef4-8c04-df1c13fe321a',
    name: 'fal-inference',
    type: 'inference_provider',
    provider: 'fal',
    authMethod: 'api_key',
    secretArn: 'arn:aws:secretsmanager:us-east-1:123456789012:secret:ml2-dev/x-1pP6Gt',
    status: 'active',
};

function okFetch(body: unknown = { data: INTEGRATION }) {
    return vi.fn(async (_url?: string, _init?: RequestInit) =>
        new Response(JSON.stringify(body), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
        }),
    );
}

beforeEach(() => {
    mockSend.mockReset();
});

afterEach(() => {
    _resetFetchFn();
});

describe('getIntegration request shape', () => {
    it('names the calling service so the authorizer can resolve an identity', async () => {
        const fetchMock = okFetch();
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await getIntegration(INTEGRATION.integrationId, 'default');

        const headers = (fetchMock.mock.calls[0][1] as RequestInit).headers as Record<
            string,
            string
        >;
        // Header casing is normalized by the signer, so match case-insensitively.
        const lower = Object.fromEntries(
            Object.entries(headers).map(([k, v]) => [k.toLowerCase(), v]),
        );
        expect(lower['x-source-service']).toBe('models-api');
    });

    it('covers the service header with the SigV4 signature', async () => {
        const fetchMock = okFetch();
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await getIntegration(INTEGRATION.integrationId, 'default');

        const headers = (fetchMock.mock.calls[0][1] as RequestInit).headers as Record<
            string,
            string
        >;
        const lower = Object.fromEntries(
            Object.entries(headers).map(([k, v]) => [k.toLowerCase(), v]),
        );
        // An unsigned header would let a proxy strip or forge it; the signed
        // header list must include it.
        expect(lower.authorization).toMatch(/AWS4-HMAC-SHA256/);
        expect(lower.authorization).toMatch(/x-source-service/);
    });

    it('proves the caller with a presigned GetCallerIdentity bound to the API host', async () => {
        // The authorizer identifies a service caller from this proof (redeemed at
        // STS), not from X-Source-Service (signed service identity).
        const fetchMock = okFetch();
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await getIntegration(INTEGRATION.integrationId, 'default');

        const headers = (fetchMock.mock.calls[0][1] as RequestInit).headers as Record<
            string,
            string
        >;
        const lower = Object.fromEntries(
            Object.entries(headers).map(([k, v]) => [k.toLowerCase(), v]),
        );
        const proof = new URLSearchParams(lower['x-ml-identity-proof']);
        expect(proof.get('Action')).toBe('GetCallerIdentity');
        expect(proof.get('X-Amz-SignedHeaders')).toBe('host;x-ml-audience');
        expect(proof.get('X-Amz-Credential')).toMatch(/\/sts\/aws4_request$/);
        // Inside the execute-api signature, with the identity headers.
        expect(lower.authorization).toMatch(/x-ml-identity-proof/);
    });

    it('builds exactly one /v1 segment from an endpoint that already carries it', async () => {
        const fetchMock = okFetch();
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await getIntegration(INTEGRATION.integrationId, 'default');

        const url = fetchMock.mock.calls[0][0] as string;
        expect(url).toBe(
            `https://a1b2c3d4e5.execute-api.us-east-1.amazonaws.com/v1/integrations/${INTEGRATION.integrationId}`,
        );
        expect(url).not.toContain('//integrations');
    });

    it('forwards the tenant so the lookup is tenant-scoped', async () => {
        const fetchMock = okFetch();
        _setFetchFn(fetchMock as unknown as typeof globalThis.fetch);

        await getIntegration(INTEGRATION.integrationId, 'tenant-42');

        const headers = (fetchMock.mock.calls[0][1] as RequestInit).headers as Record<
            string,
            string
        >;
        const lower = Object.fromEntries(
            Object.entries(headers).map(([k, v]) => [k.toLowerCase(), v]),
        );
        expect(lower['x-tenant-id']).toBe('tenant-42');
    });

    it('surfaces the status and body when the service rejects the call', async () => {
        _setFetchFn(
            vi.fn(async () =>
                new Response(JSON.stringify({ error: { code: 'UNAUTHORIZED' } }), { status: 401 }),
            ) as unknown as typeof globalThis.fetch,
        );

        await expect(getIntegration('missing', 'default')).rejects.toThrow(
            /returned 401 for integration 'missing'/,
        );
    });
});

describe('resolveProviderCredentials', () => {
    it('resolves the apiKey from Secrets Manager', async () => {
        _setFetchFn(okFetch() as unknown as typeof globalThis.fetch);
        mockSend.mockResolvedValue({
            SecretString: JSON.stringify({ apiKey: 'key-id:key-secret' }),
        });

        const resolved = await resolveProviderCredentials(INTEGRATION.integrationId, 'default');

        expect(resolved.provider).toBe('fal');
        expect(resolved.credentials.apiKey).toBe('key-id:key-secret');
    });

    it('leaves the endpoint undefined when the secret carries none', async () => {
        // Load-bearing for fal: the transcription adapter falls back to
        // https://fal.run only when `endpoint` is absent.
        _setFetchFn(okFetch() as unknown as typeof globalThis.fetch);
        mockSend.mockResolvedValue({ SecretString: JSON.stringify({ apiKey: 'k:s' }) });

        const resolved = await resolveProviderCredentials(INTEGRATION.integrationId, 'default');

        expect(resolved.credentials.endpoint).toBeUndefined();
    });

    it('accepts the snake_case api_key spelling', async () => {
        _setFetchFn(okFetch() as unknown as typeof globalThis.fetch);
        mockSend.mockResolvedValue({ SecretString: JSON.stringify({ api_key: 'k:s' }) });

        const resolved = await resolveProviderCredentials(INTEGRATION.integrationId, 'default');

        expect(resolved.credentials.apiKey).toBe('k:s');
    });

    it('refuses an inactive integration before reading the secret', async () => {
        _setFetchFn(
            okFetch({
                data: { ...INTEGRATION, status: 'revoked' },
            }) as unknown as typeof globalThis.fetch,
        );

        await expect(
            resolveProviderCredentials(INTEGRATION.integrationId, 'default'),
        ).rejects.toThrow(/is not active \(status: revoked\)/);
        expect(mockSend).not.toHaveBeenCalled();
    });

    it('fails clearly when the secret has no api key', async () => {
        _setFetchFn(okFetch() as unknown as typeof globalThis.fetch);
        mockSend.mockResolvedValue({ SecretString: JSON.stringify({ username: 'u' }) });

        await expect(
            resolveProviderCredentials(INTEGRATION.integrationId, 'default'),
        ).rejects.toThrow(/does not contain an apiKey/);
    });
});
