/** Request tools carry JSON Schema; the AI SDK must receive it wrapped, not as a bare object. */
import { describe, expect, it } from 'vitest';
import { buildToolSet } from '../../application/execute-invocation.js';

describe('buildToolSet', () => {
    it('returns undefined for no tools', () => {
        expect(buildToolSet([])).toBeUndefined();
    });
    it('wraps argumentsSchema so the SDK can read it as JSON Schema', () => {
        const schema = { type: 'object', properties: { label: { type: 'string' } }, required: ['label'] };
        const set = buildToolSet([{ name: 'route_video', description: 'route', argumentsSchema: schema }])!;
        // jsonSchema() output is what generateText accepts; a bare object is read as Zod and throws on _def.typeName.
        expect((set.route_video.inputSchema as unknown as { jsonSchema: unknown }).jsonSchema).toEqual(schema);
    });
});
