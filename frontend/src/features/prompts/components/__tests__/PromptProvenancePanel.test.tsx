/**
 * PromptProvenancePanel — Component Tests.
 *
 * The panel exists to answer "which prompt produced this value, and what did it
 * say?", so the cases that matter are: the as-sent prompt is shown when stored,
 * the reader is told honestly when it is not, and the recompile view is offered as
 * a distinct thing rather than silently substituted for it.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    children,
    params,
    ...rest
  }: {
    children: React.ReactNode;
    params?: { promptId?: string };
    to?: string;
  }) => (
    <a href={`/workflows/prompts/${params?.promptId ?? ''}`} {...{ ...rest, to: undefined }}>
      {children}
    </a>
  ),
}));
vi.mock('@/hooks/useResizable', () => ({
  useResizable: () => ({ width: 520, isResizing: false, resizeHandleProps: {} }),
}));
vi.mock('@/hooks/useKeyboard', () => ({ useKeyboard: () => {} }));
vi.mock('@/features/asset-detail/utils/metadata-formatters', () => ({
  formatDateTime: (v: string) => v,
}));

// Data plane — swapped per test.
let executionResult: { data: unknown; isLoading: boolean };
let runResult: { data: unknown; isLoading: boolean };
const recompileMutate = vi.fn();
let recompileState: { data: unknown; isPending: boolean; isError: boolean };
let nameHistoryResult: { data: unknown; isLoading: boolean; isError: boolean } = {
  data: undefined,
  isLoading: false,
  isError: false,
};

vi.mock('../../api/provenance', () => ({
  usePromptNameHistory: () => nameHistoryResult,
  usePromptExecution: () => executionResult,
  usePromptExecutionsForRun: () => runResult,
  useRecompilePrompt: () => ({ ...recompileState, mutate: recompileMutate }),
}));

import { PromptProvenancePanel } from '../PromptProvenancePanel';

const attribution = {
  promptVersion: 1,
  promptAlias: 'latest',
  providerId: 'bedrock',
  modelId: 'anthropic.claude-sonnet-4-5',
  enforcementMode: 'native_structured_output',
};

const execution = {
  executionId: 'inv-1',
  promptId: 'image-topic-summary',
  promptVersion: 1,
  alias: 'latest',
  status: 'success',
  latencyMs: 6681,
  executedAt: '2026-09-17T15:04:40.243Z',
  nodeId: 'analyze-image',
  usage: { promptTokens: 2200, completionTokens: 91, totalTokens: 2291 },
  promptSlotNames: ['extra_instructions', 'image_url'],
  redactedSlots: ['viewer_name'],
  compiledPrompt: {
    messages: [
      { role: 'system', parts: [{ type: 'text', text: 'Extract topics and a summary.' }] },
      {
        role: 'user',
        parts: [
          { type: 'text', text: 'Describe the image.' },
          {
            type: 'media',
            mediaUrl: 'https://cdn/media/proxy/a/rep-1/v1/p.webp',
            mediaType: 'image',
          },
        ],
      },
    ],
    estimatedTokens: 2200,
    truncated: false,
    hash: 'a'.repeat(64),
  },
};

const open = (over?: Partial<React.ComponentProps<typeof PromptProvenancePanel>>) => (
  <PromptProvenancePanel
    isOpen
    onClose={() => {}}
    promptRef="image-topic-summary"
    invocationId="inv-1"
    pipelineExecutionId="pipe-1-abc"
    attribution={attribution}
    subtitle="descriptive"
    {...over}
  />
);

describe('PromptProvenancePanel', () => {
  beforeEach(() => {
    executionResult = { data: execution, isLoading: false };
    runResult = { data: undefined, isLoading: false };
    recompileState = { data: undefined, isPending: false, isError: false };
    recompileMutate.mockReset();
  });
  afterEach(cleanup);

  it('shows the prompt, version and alias, and links to the prompt', () => {
    render(open());
    const link = screen.getByTestId('prompt-provenance-link');
    expect(link).toHaveTextContent('image-topic-summary');
    expect(link.closest('a')).toHaveAttribute('href', '/workflows/prompts/image-topic-summary');
    expect(screen.getByText('v1')).toBeInTheDocument();
    expect(screen.getByText('latest')).toBeInTheDocument();
    expect(screen.getByText('native_structured_output')).toBeInTheDocument();
  });

  it('shows the name as written, and the name timeline on request — including the name before the first recorded rename', async () => {
    nameHistoryResult = {
      data: {
        promptId: '01M3P',
        revisions: [
          {
            resource: { kind: 'prompt', id: '01M3P' },
            revision: 2,
            name: 'Dialogue Interview Extraction (transcript partition)',
            previousName: 'Dialogue Interview Extraction',
            changedAt: '2026-10-03T04:12:19Z',
            reason: 'renamed',
          },
        ],
      },
      isLoading: false,
      isError: false,
    };
    render(
      open({ attribution: { ...attribution, promptNameAtWrite: 'Dialogue Interview Extraction' } })
    );
    expect(screen.getByText('Dialogue Interview Extraction')).toBeInTheDocument();
    await userEvent.click(
      screen.getByTestId('prompt-provenance-name-history').querySelector('button') as HTMLElement
    );
    const items = screen.getByTestId('prompt-provenance-name-history').querySelectorAll('li');
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent('Dialogue Interview Extraction (transcript partition)');
    expect(items[0]).toHaveTextContent('PROMPT_PROVENANCE.NAME_CURRENT');
    // The prompt predates name history: the oldest revision's previousName is the
    // earliest entry, shown as "until" the first recorded change.
    expect(items[1]).toHaveTextContent('Dialogue Interview Extraction');
    expect(items[1]).toHaveTextContent('PROMPT_PROVENANCE.NAME_UNTIL');
    nameHistoryResult = { data: undefined, isLoading: false, isError: false };
  });

  it('reports the invocation cost, timing and which slots were filled', () => {
    render(open());
    expect(screen.getByTestId('prompt-provenance-invocation')).toBeInTheDocument();
    expect(screen.getByText(/2291 2200 91/)).toBeInTheDocument();
    expect(screen.getByText('6681 ms')).toBeInTheDocument();
    expect(screen.getByText('analyze-image')).toBeInTheDocument();
    expect(screen.getByText('extra_instructions, image_url')).toBeInTheDocument();
  });

  it('names redacted slots without showing their values', () => {
    render(open());
    expect(screen.getByText('viewer_name')).toBeInTheDocument();
  });

  it('renders the prompt as sent, with media identified by path', () => {
    render(open());
    const messages = screen.getByTestId('compiled-messages');
    expect(messages).toHaveTextContent('Extract topics and a summary.');
    expect(messages).toHaveTextContent('Describe the image.');
    expect(messages).toHaveTextContent('https://cdn/media/proxy/a/rep-1/v1/p.webp');
    expect(screen.getByTestId('compiled-prompt-hash')).toHaveTextContent('a'.repeat(64));
  });

  it('says so plainly when no stored prompt can be found', () => {
    executionResult = { data: undefined, isLoading: false };
    render(open({ invocationId: undefined }));
    expect(screen.getByTestId('as-sent-unavailable')).toBeInTheDocument();
    expect(screen.queryByTestId('compiled-messages')).toBeNull();
  });

  it('falls back to the run’s invocation when no invocation id was recorded', () => {
    executionResult = { data: undefined, isLoading: false };
    runResult = { data: { items: [execution] }, isLoading: false };
    render(open({ invocationId: undefined }));
    expect(screen.getByTestId('compiled-messages')).toHaveTextContent(
      'Extract topics and a summary.'
    );
  });

  it('recompiles the version on request, as a labelled alternative', async () => {
    render(open());
    await userEvent.click(screen.getByTestId('prompt-provenance-toggle'));
    expect(recompileMutate).toHaveBeenCalledWith({
      version: 1,
      // Placeholders for the slots the run filled: a version with a required slot
      // cannot compile without them, and «slot» shows on sight that this view is
      // not claiming to reproduce the run's values.
      slots: {
        extra_instructions: '«extra_instructions»',
        image_url: '«image_url»',
      },
    });
    await waitFor(() =>
      expect(screen.getByText('PROMPT_PROVENANCE.RECOMPILED_TITLE')).toBeInTheDocument()
    );
    // The as-sent copy is not passed off as the recompiled one.
    expect(screen.getByText('PROMPT_PROVENANCE.RECOMPILED_HELP')).toBeInTheDocument();
  });

  it('shows the recompiled messages once they arrive', async () => {
    recompileState = {
      data: {
        ir: { messages: [{ role: 'system', parts: [{ type: 'text', text: 'Now text.' }] }] },
      },
      isPending: false,
      isError: false,
    };
    render(open());
    await userEvent.click(screen.getByTestId('prompt-provenance-toggle'));
    await waitFor(() =>
      expect(screen.getByTestId('compiled-messages')).toHaveTextContent('Now text.')
    );
  });

  it('surfaces a failed recompile instead of an empty panel', async () => {
    recompileState = { data: undefined, isPending: false, isError: true };
    render(open());
    await userEvent.click(screen.getByTestId('prompt-provenance-toggle'));
    await waitFor(() => expect(screen.getByTestId('recompile-error')).toBeInTheDocument());
  });

  it('warns when the stored prompt was clipped', () => {
    executionResult = {
      data: {
        ...execution,
        compiledPrompt: { ...execution.compiledPrompt, truncated: true },
      },
      isLoading: false,
    };
    render(open());
    expect(screen.getByText('PROMPT_PROVENANCE.TRUNCATED')).toBeInTheDocument();
  });

  it('shows the segment definitions a Pegasus segmentation request actually sent', () => {
    executionResult = {
      data: {
        ...execution,
        compiledPrompt: {
          ...execution.compiledPrompt,
          segmentDefinitions: [
            {
              name: 'news_story',
              prompt: 'Split the programme into stories.',
              fields: {
                headline: { type: 'string', description: 'A ticker headline.' },
                storyType: {
                  type: 'string',
                  enum: ['report', 'live_shot'],
                  description: 'The format.',
                },
                people: { type: 'array', items: { type: 'string' }, description: 'Names.' },
              },
            },
          ],
        },
      },
      isLoading: false,
    };
    render(open());
    const sent = screen.getByTestId('sent-segment-definitions');
    expect(sent).toHaveTextContent('Split the programme into stories.');
    expect(sent).toHaveTextContent('headline');
    expect(sent).toHaveTextContent('A ticker headline.');
    expect(sent).toHaveTextContent('array of string');
    expect(screen.getByText(/PROMPT_PROVENANCE.ONE_OF report, live_shot/)).toBeInTheDocument();
    expect(screen.getByText('PROMPT_PROVENANCE.MESSAGES_NOT_SENT')).toBeInTheDocument();
  });

  it('labels a role-less task segment instead of printing NONE', () => {
    executionResult = {
      data: {
        ...execution,
        compiledPrompt: {
          ...execution.compiledPrompt,
          messages: [{ role: 'none', parts: [{ type: 'text', text: 'Task.' }] }],
        },
      },
      isLoading: false,
    };
    render(open());
    expect(screen.getByText('PROMPT_PROVENANCE.ROLE_NONE')).toBeInTheDocument();
    expect(screen.queryByText('none')).not.toBeInTheDocument();
  });

  it('does not claim segment definitions for an ordinary prompt', () => {
    render(open());
    expect(screen.queryByTestId('sent-segment-definitions')).not.toBeInTheDocument();
  });
});
