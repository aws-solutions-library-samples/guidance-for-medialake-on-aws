/**
 * Models-service calls to the Media Lake API carry a caller proof inside their
 * signature (service-caller-proof design, section 9). The proof module is a copy of
 * the node middleware's `caller_proof.ts`; a test keeps them equal.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

import { PROOF_HEADER, _resetCallerProofs, callerProofHeaders } from '../../infra/caller-proof-core';

const MODELS = resolve(__dirname, '../..');
const REPO = resolve(MODELS, '../../..');

describe('caller proof', () => {
    it('is the node middleware module, unchanged', () => {
        const ours = readFileSync(join(MODELS, 'infra/caller-proof-core.ts'), 'utf8');
        const theirs = readFileSync(
            join(REPO, 'layers/node-middleware-js/nodejs/node_middleware/caller_proof.ts'),
            'utf8',
        );
        expect(ours).toBe(theirs);
    });

    it('presigns GetCallerIdentity for the API in the URL', async () => {
        _resetCallerProofs();
        const calls: Array<{ region: string; req: Record<string, unknown> }> = [];
        class Req {
            constructor(init: Record<string, unknown>) {
                Object.assign(this, init);
            }
        }
        const presigner = (region: string) => ({
            async presign(req: unknown) {
                calls.push({ region, req: req as Record<string, unknown> });
                return { query: { Action: 'GetCallerIdentity', 'X-Amz-Signature': 'ab' } };
            },
        });
        const h = await callerProofHeaders(
            'https://abc123.execute-api.us-east-1.amazonaws.com/v1/assets/a1',
            presigner,
            Req as never,
        );
        expect(h[PROOF_HEADER]).toMatch(/^https:\/\/sts\.us-east-1\.amazonaws\.com\/\?/);
        expect((calls[0].req.headers as Record<string, string>)['x-ml-audience']).toBe(
            'medialake-api:abc123',
        );
    });

    it('is added before every SigV4 signature the models service makes', () => {
        const missing: string[] = [];
        const walk = (dir: string) => {
            for (const e of readdirSync(dir, { withFileTypes: true })) {
                if (e.name === 'node_modules' || e.name === '__tests__') continue;
                const p = join(dir, e.name);
                if (e.isDirectory()) walk(p);
                else if (p.endsWith('.ts') && !p.endsWith('.d.ts')) {
                    const src = readFileSync(p, 'utf8');
                    if (/signer\.sign\(/.test(src) && !/addCallerProof\(/.test(src)) {
                        missing.push(p.slice(MODELS.length + 1));
                    }
                }
            }
        };
        walk(MODELS);
        expect(missing).toEqual([]);
    });
});
