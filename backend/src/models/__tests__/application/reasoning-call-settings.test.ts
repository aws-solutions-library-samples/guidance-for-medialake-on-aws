/** `input.reasoning` -> the AI SDK's Bedrock reasoningConfig, per model family. */
import { describe, expect, it } from 'vitest';
import { reasoningCallSettings } from '../../application/execute-invocation.js';

const NOVA = { providerId: 'bedrock', providerModelId: 'amazon.nova-2-lite-v1:0' };
const CLAUDE = { providerId: 'bedrock', providerModelId: 'anthropic.claude-sonnet-5-5' };

describe('reasoningCallSettings', () => {
    it('passes settings through when no reasoning is requested', () => {
        expect(reasoningCallSettings(NOVA, { temperature: 0, maxTokens: 100 })).toEqual({ temperature: 0, maxTokens: 100 });
    });
    it("maps effort to the SDK's enabled reasoningConfig for Nova", () => {
        const s = reasoningCallSettings(NOVA, { reasoning: { effort: 'low' }, temperature: 0, maxTokens: 2000 });
        expect(s.providerOptions).toEqual({
            bedrock: { reasoningConfig: { type: 'enabled', maxReasoningEffort: 'low' } },
        });
        expect(s.temperature).toBe(0);
        expect(s.maxTokens).toBe(2000);
    });
    it('drops temperature and maxTokens at high effort (Nova 2 refuses them)', () => {
        const s = reasoningCallSettings(NOVA, { reasoning: { effort: 'high' }, temperature: 0, maxTokens: 2000 });
        expect(s.temperature).toBeUndefined();
        expect(s.maxTokens).toBeUndefined();
    });
    it('maps effort to adaptive thinking for Claude, without a temperature', () => {
        // Nova's request field sent to Claude failed: "reasoningConfig: Extra inputs are not
        // permitted" (live, Claude Sonnet 5.5). Thinking excludes temperature.
        const s = reasoningCallSettings(CLAUDE, { reasoning: { effort: 'medium' }, temperature: 0, maxTokens: 8000 });
        expect(s.providerOptions).toEqual({
            bedrock: { reasoningConfig: { type: 'adaptive', maxReasoningEffort: 'medium' } },
        });
        expect(s.temperature).toBeUndefined();
        expect(s.maxTokens).toBe(8000);
    });
    it('recognises Claude behind an inference-profile prefix', () => {
        const s = reasoningCallSettings(
            { providerId: 'bedrock', providerModelId: 'us.anthropic.claude-sonnet-5-5' },
            { reasoning: { effort: 'low' } },
        );
        expect(s.providerOptions).toEqual({
            bedrock: { reasoningConfig: { type: 'adaptive', maxReasoningEffort: 'low' } },
        });
    });
    it('ignores reasoning for providers without a mapping', () => {
        expect(reasoningCallSettings({ providerId: 'openai' }, { reasoning: { effort: 'low' }, temperature: 0.2 })).toEqual({ temperature: 0.2, maxTokens: undefined });
    });
});
