/**
 * POST /generate/image accepts the body the pipeline node client sends.
 *
 * `medialake_node_core.models.ModelsClient` adds `callerContext` to every body.
 * The image schema is `.strict()`, so before this was declared every
 * image-generation pipeline step failed with "Invalid request body" (test deployment).
 */
import { describe, it, expect } from 'vitest';
import { ImageGenerateRequestSchema } from '../../api/models.js';

describe('ImageGenerateRequestSchema node-client body', () => {
    it('accepts callerContext alongside model/input/metadata', () => {
        const r = ImageGenerateRequestSchema.safeParse({
            model: { providerId: 'higgsfield', providerModelId: 'higgsfield-ai/soul/v2/standard' },
            input: { prompt: 'a lighthouse', config: { size: '1024x1024' } },
            metadata: {},
            callerContext: { pipelineId: 'p-1', executionId: 'e-1', nodeId: 'image-generation' },
        });
        expect(r.success).toBe(true);
    });

    it('still rejects genuinely unknown top-level keys', () => {
        const r = ImageGenerateRequestSchema.safeParse({
            model: 'x',
            input: { prompt: 'a lighthouse' },
            notAField: true,
        });
        expect(r.success).toBe(false);
    });
});
