/**
 * The semantic-channel picker: which vector indexes — and so which embedding
 * spaces — a profile searches.
 *
 * Pinned: a channel shows the model its QUERY will be embedded with (taken from the
 * index, provider included), a profile mixing spaces is warned about, and removing a
 * lane reports the shorter list.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

const useI18nCalls = vi.hoisted(() => [] as unknown[][]);

vi.mock('@/i18n', () => ({
  useI18n: (...args: unknown[]) => {
    useI18nCalls.push(args);
    return {
      t: (key: string, vars?: Record<string, string>) =>
        vars ? `${key}:${Object.values(vars).join(',')}` : key,
      i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
      currentLanguage: 'en',
      changeLanguage: vi.fn(),
      isRTL: false,
      ready: true,
    };
  },
}));

const INDEXES = [
  {
    indexId: 'vidx-video-visual-segment',
    slug: 'video-visual-segment',
    name: 'Video · Visual · Segment',
    modality: 'video',
    representation: 'visual',
    granularity: 'segment',
    embeddingSpace: 'marengo-3.0',
    expectedModels: [{ modelId: 'twelvelabs.marengo-embed-3-0-v1:0', providerId: 'bedrock' }],
    geometry: { dimension: 512 },
    status: 'active',
  },
  {
    indexId: 'vidx-video-visual-segment-m35',
    slug: 'video-visual-segment-m35',
    name: 'Video · Visual · Segment (Marengo 3.5)',
    modality: 'video',
    representation: 'visual',
    granularity: 'segment',
    embeddingSpace: 'marengo-3.5',
    expectedModels: [{ modelId: 'marengo3.5', providerId: 'twelvelabs' }],
    geometry: { dimension: 512 },
    status: 'active',
  },
];

const vectorIndexesState = vi.hoisted(() => ({ isError: false, empty: false }));

vi.mock('../api', () => ({
  useAuthoringVectorIndexes: () => ({
    data: vectorIndexesState.isError
      ? undefined
      : { items: vectorIndexesState.empty ? [] : INDEXES },
    isLoading: false,
    isError: vectorIndexesState.isError,
  }),
}));

import { SemanticChannelsSection } from '../components/SemanticChannelsSection';
import { vectorChannelFromIndex } from '../model';

describe('SemanticChannelsSection', () => {
  it('reads its strings from the settings namespace, where they are defined', () => {
    // The default namespace is `common`; the SEMANTIC_* keys live in settings.json,
    // so an unscoped call would render the raw keys.
    render(<SemanticChannelsSection channels={[]} onChange={vi.fn()} />);
    expect(useI18nCalls[useI18nCalls.length - 1]).toEqual(['settings']);
  });

  it('shows each lane with the model its query is embedded with', () => {
    render(
      <SemanticChannelsSection channels={[vectorChannelFromIndex(INDEXES[1])]} onChange={vi.fn()} />
    );
    const row = screen.getByTestId('profile-editor-semantic-channel-video-visual-segment-m35');
    expect(row).toHaveTextContent('Marengo 3.5');
    expect(row).toHaveTextContent('twelvelabs / marengo3.5');
    expect(row).toHaveTextContent('marengo-3.5');
    expect(screen.queryByTestId('profile-editor-semantic-mixed-warning')).toBeNull();
  });

  it('warns when lanes come from different embedding spaces', () => {
    render(
      <SemanticChannelsSection
        channels={INDEXES.map((index) => vectorChannelFromIndex(index))}
        onChange={vi.fn()}
      />
    );
    expect(screen.getByTestId('profile-editor-semantic-mixed-warning')).toHaveTextContent(
      'SEARCH_PROFILES.EDITOR.SEMANTIC_MIXED_SPACES'
    );
  });

  it('removes a lane', async () => {
    const onChange = vi.fn();
    const channels = INDEXES.map((index) => vectorChannelFromIndex(index));
    render(<SemanticChannelsSection channels={channels} onChange={onChange} />);
    await userEvent.click(
      screen.getByTestId('profile-editor-semantic-remove-video-visual-segment')
    );
    expect(onChange).toHaveBeenCalledWith([channels[1]]);
  });

  it('says so when the vector indexes cannot be loaded, and keeps existing lanes', () => {
    vectorIndexesState.isError = true;
    try {
      render(
        <SemanticChannelsSection
          channels={[vectorChannelFromIndex(INDEXES[1])]}
          onChange={vi.fn()}
        />
      );
      expect(screen.getByRole('alert')).toHaveTextContent(
        'SEARCH_PROFILES.EDITOR.SEMANTIC_LOAD_FAILED'
      );
      expect(
        screen.getByTestId('profile-editor-semantic-channel-video-visual-segment-m35')
      ).toBeInTheDocument();
    } finally {
      vectorIndexesState.isError = false;
    }
  });

  it('says so when the profile has no semantic lane', () => {
    render(<SemanticChannelsSection channels={[]} onChange={vi.fn()} />);
    expect(screen.getByText('SEARCH_PROFILES.EDITOR.SEMANTIC_NONE')).toBeInTheDocument();
  });

  it('says there is nothing to add when the tenant has no active indexes', () => {
    vectorIndexesState.empty = true;
    try {
      render(<SemanticChannelsSection channels={[]} onChange={vi.fn()} />);
      expect(screen.getByTestId('profile-editor-semantic-no-indexes')).toHaveTextContent(
        'SEARCH_PROFILES.EDITOR.SEMANTIC_NO_INDEXES'
      );
      // Not an error: nothing failed to load.
      expect(screen.queryByTestId('profile-editor-semantic-load-error')).toBeNull();
    } finally {
      vectorIndexesState.empty = false;
    }
  });
});
