/**
 * A system block's text in the reader's language: the palette item, its
 * hover card and search read the served translations; the block itself is unchanged.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen } from '@/test/utils';
import i18n from '@/i18n/i18n';
import type { Block } from '../api/blockHooks';
import { localizeBlock, resetManifestText } from '../utils/localizedManifestText';

const BLOCK = {
  blockId: 'speaker-diarization',
  version: '1.1.0',
  name: 'Speaker diarization',
  description: 'Who spoke when.',
  icon: 'mic',
  origin: 'system',
  ownerTenantId: null,
  tags: [],
  category: 'content_analysis',
  members: [
    {
      memberId: 'm1',
      nodeType: 'voice-embed',
      version: '1.0.0',
      alias: 'voice_embed',
      label: 'Collect Voiceprints',
      position: { x: 0, y: 0 },
      configuration: {},
    },
  ],
  edges: [],
  inputs: [],
  outputs: [],
  presets: [
    { presetId: 'speech_aws', name: 'Speech', description: 'English speech.', members: {} },
  ],
  translations: {
    fr: {
      name: 'Diarisation des locuteurs',
      description: 'Qui parle quand.',
      'members.m1.label': 'Collecter les empreintes vocales',
      'presets.speech_aws.name': 'Parole',
    },
  },
  revision: 0,
  deprecated: false,
  deleted: false,
  deletedAt: null,
  createdBy: '',
  createdAt: '',
  updatedAt: '',
} as unknown as Block;

vi.mock('../api/blockHooks', () => ({
  useBlocks: () => ({ data: [BLOCK], isLoading: false }),
  useDeleteBlock: () => ({ mutateAsync: vi.fn() }),
  useUpdateBlock: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

import { BlocksSection } from '../components/BlocksSection';

beforeEach(async () => {
  await act(async () => {
    await i18n.changeLanguage('fr');
  });
});

afterEach(async () => {
  resetManifestText();
  await act(async () => {
    await i18n.changeLanguage('en');
  });
});

describe('localized blocks', () => {
  it('localizes text only, keyed by member and preset id', () => {
    const fr = localizeBlock(BLOCK, 'fr');
    expect(fr.name).toBe('Diarisation des locuteurs');
    expect(fr.members[0]!.label).toBe('Collecter les empreintes vocales');
    expect(fr.members[0]!.alias).toBe('voice_embed');
    expect(fr.presets[0]!.name).toBe('Parole');
    // Untranslated text falls back to English.
    expect(fr.presets[0]!.description).toBe('English speech.');
    expect(BLOCK.name).toBe('Speaker diarization');
    // The same copy while nothing changed, so memoized items keep their props.
    expect(localizeBlock(BLOCK, 'fr')).toBe(fr);
  });

  it('the palette shows the French name, and search finds it in either language', () => {
    const { rerender } = render(<BlocksSection density="list" searchQuery="" />);
    expect(screen.getByText('Diarisation des locuteurs')).toBeInTheDocument();
    rerender(<BlocksSection density="list" searchQuery="locuteurs" />);
    expect(screen.getByText('Diarisation des locuteurs')).toBeInTheDocument();
    rerender(<BlocksSection density="list" searchQuery="speaker" />);
    expect(screen.getByText('Diarisation des locuteurs')).toBeInTheDocument();
  });
});
