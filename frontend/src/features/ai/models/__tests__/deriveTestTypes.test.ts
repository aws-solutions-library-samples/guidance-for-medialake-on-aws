/**
 * deriveTestTypes — Unit Tests
 *
 * The dialog derives the offered test types from a model's synced modalities;
 * this mirrors the backend's derivation so the picker never offers a type the
 * API would reject with UNSUPPORTED_TEST_TYPE.
 */

import { describe, it, expect, vi } from 'vitest';

vi.mock('@/utils/logger');

import { deriveTestTypes } from '../components/TestModelDialog';
import type { ProviderModel } from '../types';

function makeModel(overrides: Partial<ProviderModel> = {}): ProviderModel {
  return {
    providerId: 'bedrock',
    providerModelId: 'anthropic.claude-3-haiku',
    modelName: 'Claude 3 Haiku',
    providerName: 'Anthropic',
    region: 'us-east-1',
    inputModalities: ['text'],
    outputModalities: ['text'],
    responseStreamingSupported: true,
    inferenceTypesSupported: ['ON_DEMAND'],
    status: 'active',
    lastSyncedAt: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}

describe('deriveTestTypes', () => {
  it('text→text is chat', () => {
    expect(deriveTestTypes(makeModel())).toEqual(['chat']);
  });

  it('image+text→text is multimodal-first with chat fallback', () => {
    expect(deriveTestTypes(makeModel({ inputModalities: ['text', 'image'] }))).toEqual([
      'multimodal',
      'chat',
    ]);
  });

  it('audio→text is transcribe', () => {
    expect(
      deriveTestTypes(
        makeModel({ providerId: 'fal', inputModalities: ['audio'], outputModalities: ['text'] })
      )
    ).toEqual(['transcribe']);
  });

  it('embedding output is embed-only', () => {
    expect(deriveTestTypes(makeModel({ outputModalities: ['embedding'] }))).toEqual(['embed']);
  });

  it('text→image is image-generate', () => {
    expect(deriveTestTypes(makeModel({ outputModalities: ['image'] }))).toEqual(['image-generate']);
  });

  it('twelvelabs Marengo is an embedding test', () => {
    expect(
      deriveTestTypes(
        makeModel({
          providerId: 'twelvelabs',
          inputModalities: ['text', 'video'],
          outputModalities: ['embedding'],
        })
      )
    ).toEqual(['embed']);
  });

  it('twelvelabs Pegasus is video-analyze', () => {
    expect(
      deriveTestTypes(
        makeModel({
          providerId: 'twelvelabs',
          inputModalities: ['video'],
          outputModalities: ['text'],
        })
      )
    ).toEqual(['video-analyze']);
  });

  // Bedrock syncs Pegasus as video+text → text, which the generic rules would turn
  // into multimodal/chat — tests Pegasus can never pass.
  const bedrockVideoModel = (providerModelId: string, overrides: Partial<ProviderModel> = {}) =>
    makeModel({
      providerId: 'bedrock',
      providerModelId,
      inputModalities: ['TEXT', 'VIDEO'],
      outputModalities: ['TEXT'],
      ...overrides,
    });

  it('Bedrock Pegasus 1.5 (bare model id) is video-analyze', () => {
    expect(deriveTestTypes(bedrockVideoModel('twelvelabs.pegasus-1-5-v1:0'))).toEqual([
      'video-analyze',
    ]);
  });

  it('Bedrock Pegasus 1.5 (us. inference-profile id) is video-analyze', () => {
    expect(deriveTestTypes(bedrockVideoModel('us.twelvelabs.pegasus-1-5-v1:0'))).toEqual([
      'video-analyze',
    ]);
  });

  it('matches a Bedrock Pegasus id case-insensitively', () => {
    expect(deriveTestTypes(bedrockVideoModel('TwelveLabs.Pegasus-1-5-v1:0'))).toEqual([
      'video-analyze',
    ]);
  });

  it('a non-Pegasus Bedrock video model keeps the generic derivation', () => {
    expect(deriveTestTypes(bedrockVideoModel('amazon.nova-pro-v1:0'))).toEqual([
      'multimodal',
      'chat',
    ]);
  });

  it('the server-sent supportedTestTypes still wins over the Bedrock Pegasus fallback', () => {
    expect(
      deriveTestTypes(
        bedrockVideoModel('twelvelabs.pegasus-1-5-v1:0', { supportedTestTypes: ['multimodal'] })
      )
    ).toEqual(['multimodal']);
  });

  it('uppercase modalities (bedrock sync casing) still derive correctly', () => {
    expect(deriveTestTypes(makeModel({ inputModalities: ['TEXT', 'IMAGE'] }))).toEqual([
      'multimodal',
      'chat',
    ]);
  });

  it('no declared modalities falls back to chat', () => {
    expect(deriveTestTypes(makeModel({ inputModalities: [], outputModalities: [] }))).toEqual([
      'chat',
    ]);
  });

  it('ElevenLabs text-to-audio is audio-generate, not chat', () => {
    expect(
      deriveTestTypes(
        makeModel({
          providerId: 'elevenlabs',
          providerModelId: 'eleven_flash_v2_5',
          inputModalities: ['text'],
          outputModalities: ['audio'],
        })
      )
    ).toEqual(['audio-generate']);
  });

  // AudioShake is async-only (every call is a billed task), so a synchronous test
  // never exists for it. Its rows must not fall back to a type the service refuses.
  const audioshakeModel = (overrides: Partial<ProviderModel> = {}) =>
    makeModel({
      providerId: 'audioshake',
      providerModelId: 'vocals',
      modelName: 'Vocals',
      providerName: 'AudioShake',
      region: '',
      inputModalities: ['audio', 'video'],
      outputModalities: ['audio'],
      responseStreamingSupported: false,
      ...overrides,
    });

  it('AudioShake audio→audio separation offers no test type, never chat', () => {
    const types = deriveTestTypes(audioshakeModel());
    expect(types).toEqual([]);
    expect(types).not.toContain('chat');
  });

  it('AudioShake lyric transcription (audio→text) offers no transcribe test', () => {
    expect(
      deriveTestTypes(
        audioshakeModel({ providerModelId: 'transcription', outputModalities: ['text'] })
      )
    ).toEqual([]);
  });

  it('AudioShake with an explicitly empty server list stays empty', () => {
    expect(deriveTestTypes(audioshakeModel({ supportedTestTypes: [] }))).toEqual([]);
  });

  it('the server-sent supportedTestTypes still wins for AudioShake', () => {
    expect(deriveTestTypes(audioshakeModel({ supportedTestTypes: ['transcribe'] }))).toEqual([
      'transcribe',
    ]);
  });
});
