/**
 * previewCapability tests.
 *
 * The preview region is gated on output handle types: image/video/text/
 * structured map to a preview shape; flow/logic/trigger nodes never do.
 */

import { describe, it, expect } from 'vitest';
import { previewTypeForOutputs } from '../utils/previewCapability';
import type { HandleConfig } from '../types';

function output(dataTypes: string[]): HandleConfig {
  return { id: 'out', type: 'output', label: 'Out', dataTypes };
}

describe('previewTypeForOutputs', () => {
  it('maps image outputs to image previews', () => {
    expect(previewTypeForOutputs([output(['image', 'media'])])).toBe('image');
  });

  it('maps video outputs to video previews', () => {
    expect(previewTypeForOutputs([output(['video'])])).toBe('video');
  });

  it('prefers the richest shape when multiple outputs exist', () => {
    expect(previewTypeForOutputs([output(['text']), output(['image'])])).toBe('image');
  });

  it('maps text outputs to text previews', () => {
    expect(previewTypeForOutputs([output(['text'])])).toBe('text');
  });

  it('maps json/data outputs to structured previews', () => {
    expect(previewTypeForOutputs([output(['json'])])).toBe('structured');
    expect(previewTypeForOutputs([output(['data'])])).toBe('structured');
  });

  it('returns null for flow/logic and trigger nodes (never render the region)', () => {
    // conditional-branch style: any-typed dynamic outputs
    expect(previewTypeForOutputs([output(['any'])])).toBeNull();
    // trigger node
    expect(previewTypeForOutputs([output(['trigger'])])).toBeNull();
    // error-only output
    expect(previewTypeForOutputs([output(['error'])])).toBeNull();
    // no outputs at all
    expect(previewTypeForOutputs([])).toBeNull();
  });

  it('media generic maps to image (thumbnail-able)', () => {
    expect(previewTypeForOutputs([output(['media'])])).toBe('image');
  });

  it('maps audio outputs to audio previews', () => {
    // Audio previously had no entry, so an audio-producing node resolved to
    // null and the canvas never rendered a preview region for it — even though
    // the delivery API serves audio.
    expect(previewTypeForOutputs([output(['audio'])])).toBe('audio');
  });

  it('ranks audio below image and video but above text', () => {
    expect(previewTypeForOutputs([output(['audio']), output(['video'])])).toBe('video');
    expect(previewTypeForOutputs([output(['audio']), output(['text'])])).toBe('audio');
  });
});
