/**
 * What the rationale is allowed to claim.
 *
 * The panel's whole value is that it is trustworthy, so most of these tests are about what
 * it must NOT say: no invented percentages, no stage reported as having run when it did
 * not, no paraphrase of the model's sentence, and nothing at all when the plan carries no
 * ranking decision.
 *
 * The `plan` fixture is copied from a real response off a test deployment, including the awkward
 * parts — channel weights that sum to 4.999 rather than 1, and a 5 ms router latency that
 * is only credible once "cached" is next to it.
 */

import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    // Echoes interpolations, so a test can pin the NUMBER that reached the string rather
    // than the prose around it. `defaultValue` is honoured because the component relies on
    // it for server-defined modality keys it has no translation for.
    t: (key: string, options?: Record<string, unknown>) => {
      if (options && 'defaultValue' in options && !key.startsWith('RATIONALE.MODALITY.'))
        return String(options.defaultValue);
      const vars = Object.entries(options ?? {})
        .filter(([name]) => name !== 'defaultValue')
        .map(([name, value]) => `${name}=${String(value)}`)
        .join(',');
      return vars ? `${key}(${vars})` : key;
    },
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/config/design-system', () => ({
  // The detail's content is what these tests are about; the dialog shell is the design
  // system's own tested behaviour. Rendered inline so queries do not have to chase a portal.
  Dialog: ({
    isOpen,
    children,
    ...rest
  }: {
    isOpen: boolean;
    children: React.ReactNode;
    'aria-label'?: string;
  }) =>
    isOpen ? (
      <div role="dialog" aria-label={rest['aria-label']}>
        {children}
      </div>
    ) : null,
}));

import {
  SearchRationale,
  SearchRationaleModal,
  hasSearchRationale,
} from '../components/SearchRationale';
import { toWeightShares } from '../components/weightShares';
import type { SearchMergeReport, SearchPlan } from '../types';

const REASONING =
  'visual elements of action scenes dominate, with audio for background music and transcription for dialogue.';

function plan(overrides: Partial<SearchPlan> = {}): SearchPlan {
  return {
    searchMode: 'hybrid',
    semantic: { requested: true, applied: true },
    channels: [
      { channelId: 'asset', searched: true, documents: 0, total: 0, state: 'ok' },
      { channelId: 'segment', searched: true, documents: 0, total: 0, state: 'ok' },
      { channelId: 'video-visual', searched: true, documents: 45, total: 45, state: 'ok' },
      { channelId: 'video-audio', searched: true, documents: 40, total: 40, state: 'ok' },
      { channelId: 'video-text', searched: true, documents: 44, total: 44, state: 'ok' },
    ],
    fusion: {
      strategy: 'rrf',
      rrfK: 60,
      normalization: 'theoretical_min_max',
      combination: 'arithmetic',
      depth: 300,
      rowsFused: 56,
      weightSource: 'router',
      // Real values. They sum to ~5, which is why raw weights cannot be printed as
      // percentages.
      channelWeights: {
        asset: 1.25,
        segment: 0.8333333333333335,
        'video-visual': 1.666666666666667,
        'video-audio': 0.41666666666666674,
        'video-text': 0.8333333333333335,
      },
      router: {
        modalityWeights: { visual: 0.4, audio: 0.1, transcription: 0.2, metadata: 0.3 },
        modelId: 'qwen25-05b-search-intent',
        cached: true,
        latencyMs: 5,
        reasoning: REASONING,
      },
    },
    rerank: { requested: false, applied: false, reason: 'rerankNotEnabled' },
    diversity: { applied: true, maxRowsPerAsset: 3, rowsSuppressed: 47 },
    ...overrides,
  };
}

const MERGE: SearchMergeReport = {
  applied: true,
  scope: 'resultSet',
  moments: 67,
  contributors: 130,
  rowsRemoved: 63,
};

describe('toWeightShares', () => {
  it('normalises raw weights into shares that sum to 1', () => {
    // THE REASON THIS FUNCTION EXISTS. `video-visual` is 1.667 on the wire; rendering the
    // raw weight as a percentage prints "167%". Only the share is a meaningful reading.
    const shares = toWeightShares(plan().fusion?.channelWeights, (key) => key);
    const total = shares.reduce((sum, slice) => sum + slice.share, 0);

    expect(total).toBeCloseTo(1, 10);
    expect(shares[0]).toMatchObject({ key: 'video-visual' });
    expect(Math.round((shares[0]?.share ?? 0) * 100)).toBe(33);
  });

  it('orders by share, descending, because the ranking IS the message', () => {
    const shares = toWeightShares({ a: 0.1, b: 0.7, c: 0.2 }, (key) => key);
    expect(shares.map((slice) => slice.key)).toEqual(['b', 'c', 'a']);
  });

  it('drops non-finite and non-positive weights rather than clamping them', () => {
    // A negative or NaN weight is a server bug. Clamping it to zero would render it as a
    // legitimate "this lane did not matter", which hides the bug behind a plausible bar.
    const shares = toWeightShares(
      { good: 1, negative: -1, nan: Number.NaN, infinite: Number.POSITIVE_INFINITY, zero: 0 },
      (key) => key
    );

    expect(shares.map((slice) => slice.key)).toEqual(['good']);
  });

  it('returns nothing when every weight is unusable, instead of dividing by zero', () => {
    expect(toWeightShares({ a: 0, b: 0 }, (key) => key)).toEqual([]);
    expect(toWeightShares(undefined, (key) => key)).toEqual([]);
  });

  it('labels through the supplied resolver so an unknown modality renders as itself', () => {
    const shares = toWeightShares({ holograph: 1 }, (key) => `LABEL:${key}`);
    expect(shares[0]?.label).toBe('LABEL:holograph');
  });
});

describe('the always-visible summary', () => {
  it('shows the weight split without being asked', () => {
    // Deliberately NOT behind the disclosure: this is the part a searcher acts on, and
    // behind a click nobody would see it.
    render(<SearchRationale plan={plan()} merge={MERGE} />);

    const weights = screen.getByTestId('search-rationale-modality-weights');
    expect(weights).toHaveTextContent('RATIONALE.MODALITY.VISUAL 40%');
    expect(weights).toHaveTextContent('RATIONALE.MODALITY.METADATA 30%');
    expect(weights).toHaveTextContent('RATIONALE.MODALITY.AUDIO 10%');
  });

  it("quotes the model's reasoning verbatim", () => {
    render(<SearchRationale plan={plan()} merge={MERGE} />);
    expect(screen.getByTestId('search-rationale-reasoning')).toHaveTextContent(REASONING);
  });

  it('says whether the weights were chosen for this query or set by the profile', () => {
    // The distinction decides the user's next move: rephrase the query, or edit the
    // profile. Collapsing the two would send them to the wrong one.
    const { unmount } = render(<SearchRationale plan={plan()} />);
    expect(screen.getByText('RATIONALE.WEIGHTS_BY_ROUTER')).toBeInTheDocument();
    unmount();

    const staticPlan = plan();
    render(
      <SearchRationale
        plan={{ ...staticPlan, fusion: { ...staticPlan.fusion, weightSource: 'profile' } }}
      />
    );
    expect(screen.getByText('RATIONALE.WEIGHTS_BY_PROFILE')).toBeInTheDocument();
  });

  it('renders nothing at all when there is no ranking decision to explain', () => {
    // An empty panel is worse than no panel: it implies the explanation exists and is
    // blank. A keyword-only profile with no fusion has nothing to account for here.
    const { container } = render(<SearchRationale plan={{ searchMode: 'keyword' }} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing when no plan came back', () => {
    const { container } = render(<SearchRationale />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('the disclosed detail', () => {
  it('stays closed until asked, then opens a labelled dialog', async () => {
    // The detail is now a modal owned by the results header, so "closed" is the modal not
    // being rendered rather than a collapsed sibling region.
    const { rerender } = render(
      <SearchRationaleModal isOpen={false} onClose={() => {}} plan={plan()} merge={MERGE} />
    );
    expect(screen.queryByTestId('search-rationale-detail')).not.toBeInTheDocument();

    rerender(<SearchRationaleModal isOpen onClose={() => {}} plan={plan()} merge={MERGE} />);

    expect(screen.getByTestId('search-rationale-detail')).toBeInTheDocument();
    expect(screen.getByRole('dialog', { name: 'RATIONALE.PANEL_LABEL' })).toBeInTheDocument();
  });

  it('reports each channel that actually yielded matches, richest first', async () => {
    render(<SearchRationaleModal isOpen onClose={() => {}} plan={plan()} merge={MERGE} />);

    const detail = screen.getByTestId('search-rationale-detail');
    expect(detail).toHaveTextContent('video-visual');
    expect(detail).toHaveTextContent('RATIONALE.CHANNEL_YIELD(count=45)');

    // A channel that returned nothing did not drive anything, so it is not listed as a
    // source. `asset` and `segment` were searched and came back empty.
    expect(detail).not.toHaveTextContent('RATIONALE.CHANNEL_YIELD(count=0)');
  });

  it('pairs the router latency with whether it was cached', async () => {
    // 5 ms for a language model is implausible on its face and reads as a broken metric
    // until "cached" is sitting next to it.
    render(<SearchRationaleModal isOpen onClose={() => {}} plan={plan()} merge={MERGE} />);

    expect(screen.getByTestId('search-rationale-detail')).toHaveTextContent(
      'RATIONALE.LATENCY_CACHED(ms=5)'
    );
  });

  it('does not report a rerank that never ran', async () => {
    // `requested: false` is the shipped default. Printing "rerank: not applied" on every
    // search is noise that teaches the reader to skip the panel.
    render(<SearchRationaleModal isOpen onClose={() => {}} plan={plan()} merge={MERGE} />);

    expect(screen.getByTestId('search-rationale-detail')).not.toHaveTextContent('RATIONALE.RERANK');
  });

  it('reports the rerank when it did run', async () => {
    render(
      <SearchRationaleModal
        isOpen
        onClose={() => {}}
        plan={plan({
          rerank: { requested: true, applied: true, model: 'bge-reranker', rowsScored: 40 },
        })}
        merge={MERGE}
      />
    );

    expect(screen.getByTestId('search-rationale-detail')).toHaveTextContent(
      'RATIONALE.RERANK_APPLIED(model=bge-reranker,count=40)'
    );
  });

  it('reports the merge and the per-asset cap with the numbers behind them', async () => {
    render(<SearchRationaleModal isOpen onClose={() => {}} plan={plan()} merge={MERGE} />);

    const detail = screen.getByTestId('search-rationale-detail');
    expect(detail).toHaveTextContent('RATIONALE.MERGE_VALUE(count=67,segments=130)');
    expect(detail).toHaveTextContent('RATIONALE.PER_ASSET_CAP_VALUE(count=3,suppressed=47)');
  });

  it('names the fusion constants that decided the order', async () => {
    // Without these the ordering is unfalsifiable — two profiles with different `rrfK`
    // return differently-ordered rows that are equally plausible.
    render(<SearchRationaleModal isOpen onClose={() => {}} plan={plan()} merge={MERGE} />);

    const detail = screen.getByTestId('search-rationale-detail');
    expect(detail).toHaveTextContent('RATIONALE.STRATEGY_RRF(k=60)');
    expect(detail).toHaveTextContent('theoretical_min_max');
    expect(detail).toHaveTextContent('RATIONALE.ROWS_FUSED_VALUE(count=56,depth=300)');
  });

  it('introduces the channel weights as derived, not as a second opinion', async () => {
    // Presented as peer tables, a reader hunts for a disagreement between the modality
    // weights and the channel weights. One is computed from the other.
    render(<SearchRationaleModal isOpen onClose={() => {}} plan={plan()} merge={MERGE} />);

    expect(screen.getByTestId('search-rationale-detail')).toHaveTextContent(
      'RATIONALE.CHANNEL_WEIGHTS_DERIVED'
    );
  });
});

describe('the weight strip survives a modality set it did not choose', () => {
  it('keeps every segment visible however many modalities the server sends', () => {
    // The ramp `0.85 - index * 0.15` reaches 0.10 at the sixth lane and goes NEGATIVE at
    // the seventh, which is not a valid CSS opacity. The modality vocabulary is
    // server-defined and open — the router returns four today — so two extra modalities
    // would render the tail invisible and three would make the style malformed. Pinned
    // with eight because the failure is silent: an invalid inline style is dropped, and a
    // 0.1-opacity bar photographs as a gap rather than as a bug.
    render(
      <SearchRationale
        plan={plan({
          fusion: {
            ...plan().fusion,
            router: {
              ...plan().fusion?.router,
              modalityWeights: {
                a: 8,
                b: 7,
                c: 6,
                d: 5,
                e: 4,
                f: 3,
                g: 2,
                h: 1,
              },
            },
          },
        })}
      />
    );

    const bars = Array.from(
      screen
        .getByTestId('search-rationale-modality-weights')
        // The segments are the children of the aria-hidden track; a looser `div > div`
        // also matches the track itself.
        .querySelectorAll('[aria-hidden="true"] > div')
    );
    expect(bars).toHaveLength(8);
    for (const bar of bars) {
      const opacity = Number((bar as HTMLElement).style.opacity);
      expect(opacity).toBeGreaterThan(0);
      expect(opacity).toBeLessThanOrEqual(1);
    }
  });
});

describe('a keyword search has no ranking story to tell', () => {
  it('offers no rationale when semantic did not apply', () => {
    // The whole point of the gate. A keyword search still carries `fusion.strategy` in its
    // plan, so gating on that alone offered "Why these results?" and opened a panel holding
    // nothing but RRF constants.
    const keyword = plan();
    keyword.semantic = { requested: false, applied: false };
    expect(hasSearchRationale(keyword)).toBe(false);
  });

  it('offers one when semantic did apply', () => {
    const semantic = plan();
    semantic.semantic = { requested: true, applied: true };
    expect(hasSearchRationale(semantic)).toBe(true);
  });

  it('offers none when a semantic request silently fell back to keyword', () => {
    // `requested` is intent; `applied` is fact. Gating on intent would leave the rationale
    // and the relevance slider on screen explaining a ranking that never happened.
    const fellBack = plan();
    fellBack.semantic = { requested: true, applied: false };
    expect(hasSearchRationale(fellBack)).toBe(false);
  });

  it('offers none without a plan at all', () => {
    expect(hasSearchRationale(undefined)).toBe(false);
  });
});

describe('the results toolbar shares the rationale row', () => {
  const toolbar = <button type="button">Save Search</button>;
  const lead = <button type="button">Profile</button>;

  it('renders the toolbar on the same row as the weight strip, bottom-aligned', () => {
    render(<SearchRationale plan={plan()} actions={toolbar} />);

    const row = screen.getByTestId('search-rationale');
    // One flex row holding both columns, aligned at the BOTTOM. Top alignment left the
    // shorter column floating beside empty space — the right-hand control stack read as a
    // row of its own with nothing to its left. Sharing a bottom edge keeps the last line of
    // the explanation level with the last row of buttons however tall either grows.
    expect(row.className).toContain('items-end');
    // The ROW is not a column — only the right-hand control container stacks.
    expect(row.className).not.toContain('flex-col');
    expect(row).toContainElement(screen.getByRole('button', { name: 'Save Search' }));
    expect(screen.getByTestId('search-rationale-modality-weights')).toBeInTheDocument();
  });

  it('stacks the actions right-aligned so the slider sits above the buttons', () => {
    // The actions container is the right column: a right-aligned vertical stack. The
    // route passes the slider then the button row as its two children, so they occupy two
    // tight rows hard against the right edge rather than one long wrapping strip.
    render(
      <SearchRationale
        plan={plan()}
        actions={
          <>
            <div data-testid="slot-slider">slider</div>
            <div data-testid="slot-buttons">buttons</div>
          </>
        }
      />
    );

    const stack = screen.getByTestId('slot-slider').parentElement as HTMLElement;
    expect(stack.className).toContain('flex-col');
    expect(stack.className).toContain('items-end');
    expect(stack.className).toContain('ml-auto');
  });

  it('renders a left-aligned leading control ahead of the explanation', () => {
    // The profile selector leads the left column, left-aligned, above the weight strip.
    render(<SearchRationale plan={plan()} actions={toolbar} leadingActions={lead} />);

    const profile = screen.getByRole('button', { name: 'Profile' });
    expect(profile).toBeInTheDocument();
    // It sits in the LEFT column (order-1), not the right control stack (order-2/ml-auto).
    const leftColumn = profile.parentElement?.parentElement as HTMLElement;
    expect(leftColumn.className).not.toContain('ml-auto');
  });

  it('still renders the toolbar when there is no rationale to show', () => {
    // THE REGRESSION THIS GUARDS. The component returns null when a keyword-only profile
    // has no ranking decision to account for. Hosting the toolbar inside it therefore
    // deleted Save Search, Fields, Relevance and Appearance on exactly those searches —
    // controls that have nothing to do with ranking.
    render(<SearchRationale plan={undefined} actions={toolbar} />);

    expect(screen.getByRole('button', { name: 'Save Search' })).toBeInTheDocument();
    // ...and nothing is invented to fill the space.
    expect(screen.queryByTestId('search-rationale-modality-weights')).not.toBeInTheDocument();
    expect(screen.queryByTestId('search-rationale-toggle')).not.toBeInTheDocument();
  });

  it('still renders the leading control when there is no rationale to show', () => {
    // Same guarantee for the left slot: a keyword-only search must not drop the profile
    // selector just because it has no ranking story.
    render(<SearchRationale plan={undefined} leadingActions={lead} />);

    expect(screen.getByRole('button', { name: 'Profile' })).toBeInTheDocument();
    // The disclosure toggle stays hidden — there is nothing to disclose.
    expect(screen.queryByTestId('search-rationale-toggle')).not.toBeInTheDocument();
  });

  it('renders nothing at all when there is no rationale, no toolbar and no leading control', () => {
    // The original contract has to survive: an empty panel is worse than no panel.
    const { container } = render(<SearchRationale plan={undefined} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('channel names in the disclosed detail', () => {
  it('shows the server-supplied index name instead of the channel id', () => {
    const labelled = plan({
      channels: [
        {
          channelId: 'vector-video-visual-segment-m35',
          label: 'Video · Visual · Segment (Marengo 3.5)',
          searched: true,
          documents: 15,
          total: 15,
          state: 'ok',
        },
        { channelId: 'segment', searched: true, documents: 4, total: 4, state: 'ok' },
      ],
      fusion: {
        ...plan().fusion,
        channelWeights: { 'vector-video-visual-segment-m35': 2, segment: 1 },
      },
    });
    render(<SearchRationaleModal isOpen onClose={() => {}} plan={labelled} merge={MERGE} />);

    const detail = screen.getByTestId('search-rationale-detail');
    expect(detail).toHaveTextContent('Video · Visual · Segment (Marengo 3.5)');
    // A lexical lane is named by its translated projection.
    expect(detail).toHaveTextContent('RATIONALE.CHANNEL_SEGMENT_SEARCH');
    expect(detail).not.toHaveTextContent('vector-video-visual-segment-m35');
    // The raw channel id is a plain word now, so look for it as a whole label.
    expect(within(detail).queryByText('segment', { exact: true })).not.toBeInTheDocument();
  });
});
