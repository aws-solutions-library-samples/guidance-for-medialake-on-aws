/**
 * The per-deployment end-user salt: loaded from Secrets Manager, never from the
 * environment, and never at the cost of a provider request.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { _setSaltFetch, loadEndUserSalt, parseSaltSecret } from '../../infra/end-user-salt.js';
import { configureEndUserSalt, endUserFields, endUserId } from '../../domain/end-user.js';

const ARN = 'arn:aws:secretsmanager:us-east-1:123456789012:secret:salt-AbC';
const SALT = 'k3y-material-0123456789abcdef';

afterEach(() => {
    delete process.env.END_USER_ID_SALT_ARN;
    _setSaltFetch(undefined);
    configureEndUserSalt('');
});

describe('loadEndUserSalt', () => {
    it('without an ARN hashes unsalted (local runs, tests)', async () => {
        await loadEndUserSalt();
        expect(endUserId('t', 'u')).toBe(endUserId('t', 'u', ''));
    });

    it('loads the salt once and keys every id with it', async () => {
        process.env.END_USER_ID_SALT_ARN = ARN;
        const fetch = vi.fn(async () => JSON.stringify({ salt: SALT }));
        _setSaltFetch(fetch);
        await loadEndUserSalt();
        await loadEndUserSalt();
        expect(fetch).toHaveBeenCalledTimes(1);
        expect(fetch).toHaveBeenCalledWith(ARN);
        expect(endUserId('t', 'u')).toBe(endUserId('t', 'u', SALT));
        expect(endUserId('t', 'u')).not.toBe(endUserId('t', 'u', ''));
    });

    it('sends no id (rather than an unsalted one) when the salt cannot be read, and retries', async () => {
        process.env.END_USER_ID_SALT_ARN = ARN;
        const fetch = vi
            .fn<() => Promise<string>>()
            .mockRejectedValueOnce(new Error('AccessDenied'))
            .mockResolvedValueOnce(JSON.stringify({ salt: SALT }));
        _setSaltFetch(fetch);
        await expect(loadEndUserSalt()).resolves.toBeUndefined();
        expect(endUserFields('meta', 'responses', 't', 'u')).toEqual({});
        await loadEndUserSalt();
        expect(endUserFields('meta', 'responses', 't', 'u')).toEqual({
            safety_identifier: endUserId('t', 'u', SALT),
        });
    });
});

describe('parseSaltSecret', () => {
    it('accepts the generated JSON shape or a raw value, and refuses short or empty ones', () => {
        expect(parseSaltSecret(JSON.stringify({ salt: SALT }))).toBe(SALT);
        expect(parseSaltSecret(SALT)).toBe(SALT);
        expect(parseSaltSecret(JSON.stringify({ salt: 'short' }))).toBeNull();
        expect(parseSaltSecret('')).toBeNull();
        expect(parseSaltSecret(undefined)).toBeNull();
    });
});
