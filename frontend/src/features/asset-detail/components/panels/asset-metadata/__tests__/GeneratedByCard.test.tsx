/**
 * GeneratedByCard — how a generated asset was made, from its own stamp.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import type { Provenance } from '@/shared/provenance/types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

let canRead = true;
vi.mock('@/authorization', () => ({
  useAssetPermissions: () => ({ canRead, canUpdate: false }),
}));

vi.mock('@/features/review/hooks/useUserLabels', () => ({
  useUserLabels: () => ({ resolveUser: (id: string) => (id === 'u-1' ? 'Rachel Avery' : id) }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, params }: { children: ReactNode; params: { assetId: string } }) => (
    <a href={`/assets/${params.assetId}`}>{children}</a>
  ),
}));

const { GeneratedByCard } = await import('../GeneratedByCard');

const PROMPT = 'A cinematic portrait of a lighthouse keeper at dusk, 35mm film grain';

function stamp(
  over: Partial<Provenance> = {},
  contribution: Record<string, unknown> = {}
): Provenance {
  return {
    contractVersion: 1,
    origin: 'model',
    actor: { kind: 'user', id: 'u-1' },
    contributions: [
      {
        role: 'generation',
        invocationId: 'job-01JABC',
        assurance: 'asserted',
        invokedAt: '2026-10-03T20:30:00Z',
        model: {
          kind: 'model',
          id: 'higgsfield-soul-v2',
          coordinate: 'higgsfield/higgsfield-ai/soul/v2/standard',
          nameAtWrite: 'Higgsfield SOUL V2',
        },
        provider: { kind: 'provider', id: 'higgsfield', nameAtWrite: 'Higgsfield' },
        inlinePrompt: { id: 'sha256:' + 'a'.repeat(64), text: PROMPT, length: PROMPT.length },
        parameters: { aspectRatio: '3:4', seed: 42, styles: ['cinematic', 'warm'] },
        ...contribution,
      },
    ],
    derivedFrom: [{ kind: 'asset', id: 'src-asset-1' }],
    writtenAt: '2026-10-03T20:31:00Z',
    ...over,
  } as Provenance;
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function asset(provenance: Provenance | null): any {
  return {
    assetId: 'a-1',
    name: '0-image-0.png',
    representations: [
      { representationId: 'rep-proxy', purposes: ['proxy/web'], provenance: null },
      {
        representationId: 'rep-1',
        purposes: ['source/original'],
        originalSource: { provider: 's3' },
        provenance,
      },
    ],
  };
}

afterEach(() => {
  cleanup();
  canRead = true;
});

describe('GeneratedByCard', () => {
  it('names the model and provider first, with ids as secondary detail', () => {
    render(<GeneratedByCard asset={asset(stamp())} />);
    const model = screen.getByTestId('generated-by-model');
    expect(model).toHaveTextContent('Higgsfield SOUL V2');
    expect(model).toHaveTextContent('higgsfield/higgsfield-ai/soul/v2/standard');
    expect(screen.getByTestId('generated-by-provider')).toHaveTextContent('Higgsfield');
    expect(screen.getByTestId('generated-by-saved-by')).toHaveTextContent('Rachel Avery');
    expect(screen.getByTestId('generated-by-job')).toHaveTextContent('job-01JABC');
    // Localised, with the full timestamp (zone included) as the tooltip.
    const when = screen.getByTestId('generated-by-when');
    expect(when.querySelector('[title]')?.getAttribute('title')).toBeTruthy();
  });

  it('keeps the prompt collapsed to a preview, and shows it whole on request', async () => {
    render(<GeneratedByCard asset={asset(stamp())} />);
    expect(screen.queryByTestId('generated-by-prompt-text')).toBeNull();
    expect(screen.getByTestId('generated-by-prompt-toggle')).toHaveTextContent(
      'A cinematic portrait'
    );
    await userEvent.click(screen.getByTestId('generated-by-prompt-toggle'));
    expect(screen.getByTestId('generated-by-prompt-text')).toHaveTextContent(PROMPT);
    expect(screen.queryByTestId('generated-by-prompt-truncated')).toBeNull();
  });

  it('says when the stored prompt was cut at the cap', () => {
    const text = 'x'.repeat(4096);
    render(
      <GeneratedByCard
        asset={asset(
          stamp(
            {},
            {
              inlinePrompt: { id: 'sha256:' + 'b'.repeat(64), text, length: 9000, truncated: true },
            }
          )
        )}
      />
    );
    expect(screen.getByTestId('generated-by-prompt-truncated')).toHaveTextContent('4096 9000');
  });

  it('lists the parameters and links the source assets', () => {
    render(<GeneratedByCard asset={asset(stamp())} />);
    const params = screen.getByTestId('generated-by-parameters');
    expect(params).toHaveTextContent('aspectRatio');
    expect(params).toHaveTextContent('3:4');
    expect(params).toHaveTextContent('cinematic, warm');
    const link = screen.getByTestId('generated-by-sources').querySelector('a');
    expect(link?.getAttribute('href')).toBe('/assets/src-asset-1');
  });

  it('renders a legacy (tags-only) asset honestly: ids, no prompt, no break', () => {
    const legacy = stamp(
      { origin: 'connector', actor: { kind: 'connector', id: 'conn-intake' }, derivedFrom: [] },
      {
        model: {
          kind: 'model',
          id: 'higgsfield-ai/soul/v2/standard',
          coordinate: 'higgsfield/higgsfield-ai/soul/v2/standard',
          nameAtWrite: '',
        },
        provider: undefined,
        inlinePrompt: undefined,
        parameters: undefined,
      }
    );
    render(<GeneratedByCard asset={asset(legacy)} />);
    expect(screen.getByTestId('generated-by-model')).toHaveTextContent(
      'higgsfield-ai/soul/v2/standard'
    );
    expect(screen.getByTestId('generated-by-provider')).toHaveTextContent('higgsfield');
    expect(screen.getByTestId('generated-by-prompt-missing')).toHaveTextContent(
      'GENERATED_PROMPT_NOT_RECORDED_LEGACY'
    );
    expect(screen.queryByTestId('generated-by-saved-by')).toBeNull();
    expect(screen.queryByTestId('generated-by-parameters')).toBeNull();
  });

  it('renders nothing for an asset no model made', () => {
    const pipeline = stamp({ origin: 'pipeline', contributions: [] });
    const { container } = render(<GeneratedByCard asset={asset(pipeline)} />);
    expect(container).toBeEmptyDOMElement();
    const { container: none } = render(<GeneratedByCard asset={asset(null)} />);
    expect(none).toBeEmptyDOMElement();
  });

  it('is hidden from a principal who cannot read the asset', () => {
    canRead = false;
    const { container } = render(<GeneratedByCard asset={asset(stamp())} />);
    expect(container).toBeEmptyDOMElement();
  });
});
