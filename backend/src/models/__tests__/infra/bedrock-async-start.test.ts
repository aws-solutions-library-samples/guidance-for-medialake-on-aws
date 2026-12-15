/**
 * Where a Bedrock asynchronous invocation writes its output.
 *
 * The output goes to the shared runtime-data bucket under `models/{tenant}/...`, never
 * under `tenants/` (per-pipeline roles hold a grant there), and names the platform key
 * on the request because Bedrock writes with the caller's credentials and the bucket
 * default is that key.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import {
    BedrockRuntimeClient,
    StartAsyncInvokeCommand,
} from '@aws-sdk/client-bedrock-runtime';

const bedrockMock = mockClient(BedrockRuntimeClient);

async function load(env: Record<string, string>) {
    vi.resetModules();
    vi.stubEnv('MODELS_ASYNC_OUTPUT_BUCKET', env.bucket ?? '');
    vi.stubEnv('MODELS_ASYNC_OUTPUT_KMS_KEY_ARN', env.key ?? '');
    return import('../../infra/bedrock-async-invoke.js');
}

const KEY = 'arn:aws:kms:us-east-1:111122223333:key/11111111-2222-3333-4444-555555555555';

const params = {
    region: 'us-east-1',
    modelId: 'twelvelabs.marengo-embed-3-0-v1:0',
    modelInput: { inputType: 'video' },
    tenantId: 't-1',
    jobId: 'job-1',
};

beforeEach(() => {
    bedrockMock.reset();
    bedrockMock.on(StartAsyncInvokeCommand).resolves({ invocationArn: 'arn:aws:bedrock:inv/1' });
});

describe('outputPrefixFor', () => {
    it('is under models/, tenant first, and not under tenants/', async () => {
        const { outputPrefixFor } = await load({ bucket: 'b' });
        expect(outputPrefixFor('t-1', 'job-1')).toBe('models/t-1/embed/job-1/');
        expect(outputPrefixFor('t-1', 'job-1', 'video')).toBe('models/t-1/video/job-1/');
        expect(outputPrefixFor('t-1', 'job-1').startsWith('tenants/')).toBe(false);
    });
});

describe('startAsyncInvoke', () => {
    it('writes into the runtime-data bucket under models/ and names the key', async () => {
        const { startAsyncInvoke } = await load({ bucket: 'ml2-dev-runtime-data', key: KEY });

        const started = await startAsyncInvoke(params);

        const sent = bedrockMock.commandCalls(StartAsyncInvokeCommand)[0]!.args[0].input;
        expect(sent.outputDataConfig).toEqual({
            s3OutputDataConfig: {
                s3Uri: 's3://ml2-dev-runtime-data/models/t-1/embed/job-1/',
                kmsKeyId: KEY,
            },
        });
        expect(started.outputS3Uri).toBe('s3://ml2-dev-runtime-data/models/t-1/embed/job-1/');
    });

    it('omits kmsKeyId when no key is configured', async () => {
        const { startAsyncInvoke } = await load({ bucket: 'ml2-dev-runtime-data' });

        await startAsyncInvoke(params);

        const sent = bedrockMock.commandCalls(StartAsyncInvokeCommand)[0]!.args[0].input;
        expect(sent.outputDataConfig).toEqual({
            s3OutputDataConfig: { s3Uri: 's3://ml2-dev-runtime-data/models/t-1/embed/job-1/' },
        });
    });

    it('refuses to start without a bucket', async () => {
        const { startAsyncInvoke } = await load({});
        await expect(startAsyncInvoke(params)).rejects.toThrow(/MODELS_ASYNC_OUTPUT_BUCKET/);
    });
});
