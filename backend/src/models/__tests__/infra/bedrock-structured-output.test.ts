/**
 * Structured output on a Claude model that always thinks.
 *
 * Claude Sonnet 5.5 runs with adaptive thinking that cannot be switched off, and
 * Claude refuses a forced `tool_choice` while thinking. `@ai-sdk/amazon-bedrock`
 * 5.0.115 did not know the 5.x line, so `generateObject` fell back to a forced
 * `json` tool and every prompt with an output contract failed with
 * `tool_choice: type "tool" and "any" are not supported for this model`.
 * 5.0.142 sends the schema as `output_config.format` instead. This pins the
 * request shape so a downgrade cannot bring the failure back silently.
 */
import { createAmazonBedrock } from '@ai-sdk/amazon-bedrock';
import { generateObject, jsonSchema } from 'ai';
import { describe, expect, it } from 'vitest';

const SCHEMA = {
    type: 'object',
    additionalProperties: false,
    required: ['topics', 'summary'],
    properties: {
        topics: { type: 'array', items: { type: 'string' } },
        summary: { type: 'string' },
    },
} as const;

async function sentConverseBody(modelId: string): Promise<Record<string, unknown>> {
    const bodies: Record<string, unknown>[] = [];
    const bedrock = createAmazonBedrock({
        region: 'us-east-1',
        accessKeyId: 'AKIDEXAMPLE',
        secretAccessKey: 'secret',
        fetch: async (_url, init) => {
            bodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
            return new Response(
                JSON.stringify({
                    output: {
                        message: {
                            role: 'assistant',
                            content: [{ text: '{"topics":["a","b","c"],"summary":"s"}' }],
                        },
                    },
                    stopReason: 'end_turn',
                    usage: { inputTokens: 1, outputTokens: 1, totalTokens: 2 },
                }),
                { status: 200, headers: { 'content-type': 'application/json' } },
            );
        },
    });

    await generateObject({
        model: bedrock(modelId),
        schema: jsonSchema(SCHEMA),
        prompt: 'Summarize.',
    }).catch(() => undefined);

    expect(bodies).toHaveLength(1);
    return bodies[0];
}

describe('Bedrock structured output for Claude 5.x', () => {
    it('Sonnet 5.5 gets the schema as an output format, with no forced tool', async () => {
        const body = await sentConverseBody('us.anthropic.claude-sonnet-5-5');

        const toolChoice = (body.toolConfig as { toolChoice?: Record<string, unknown> } | undefined)
            ?.toolChoice;
        expect(toolChoice?.any).toBeUndefined();
        expect(toolChoice?.tool).toBeUndefined();
        const fields = body.additionalModelRequestFields as
            | { output_config?: { format?: unknown } }
            | undefined;
        expect(fields?.output_config?.format).toBeDefined();
    });
});
