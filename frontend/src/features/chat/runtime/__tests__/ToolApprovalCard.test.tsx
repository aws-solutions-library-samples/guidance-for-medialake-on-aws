/**
 * The approval card is the only thing standing between the agent and a write, so
 * what is pinned here is the safety-relevant behaviour rather than the markup:
 * the real arguments are shown, a decision is sent exactly once, and the gate is
 * not re-openable after it closes.
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { ToolApprovalCard } from '../ToolApprovalCard';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (_key: string, opts?: { defaultValue?: string }) => opts?.defaultValue ?? _key,
  }),
}));

import type { ComponentProps } from 'react';

type Props = ComponentProps<typeof ToolApprovalCard>;

function makeProps(over: Partial<Props> = {}): Props {
  return {
    type: 'tool-call',
    toolCallId: 'call-1',
    toolName: 'medialake-api___update_asset_details',
    args: { asset_id: 'abc-123', addTags: ['sunset'], expectedVersion: 2 },
    argsText: '{"asset_id":"abc-123"}',
    result: undefined,
    isError: false,
    status: { type: 'requires-action', reason: 'tool-calls' },
    approval: { id: 'appr-1' },
    respondToApproval: vi.fn(),
    ...over,
  } as unknown as Props;
}

describe('ToolApprovalCard', () => {
  it('shows a readable tool name and the real arguments, not a description', () => {
    render(<ToolApprovalCard {...makeProps()} />);
    // Friendly label, because this is the surface where a user decides whether to
    // permit a write — a raw MCP identifier is not something to approve against.
    const label = screen.getByText('Update asset details');
    expect(label).toBeInTheDocument();
    // The identifier is still recoverable for support/debugging.
    expect(label).toHaveAttribute('title', 'medialake-api___update_asset_details');
    // The actual payload the tool would receive must be visible.
    expect(screen.getByText(/abc-123/)).toBeInTheDocument();
    expect(screen.getByText(/sunset/)).toBeInTheDocument();
  });

  it('states that nothing has been written yet', () => {
    render(<ToolApprovalCard {...makeProps()} />);
    expect(screen.getByText(/Nothing has been changed yet/i)).toBeInTheDocument();
  });

  it('sends approved=true when the allow option is chosen', async () => {
    const respondToApproval = vi.fn().mockResolvedValue(undefined);
    render(<ToolApprovalCard {...makeProps({ respondToApproval })} />);
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }));
    await waitFor(() =>
      // No server options: the synthetic id must NOT be sent back — assistant-ui
      // validates optionId against the server's list and rejects unknown ids.
      expect(respondToApproval).toHaveBeenCalledWith({ approved: true })
    );
  });

  it('sends approved=false when declined', async () => {
    const respondToApproval = vi.fn().mockResolvedValue(undefined);
    render(<ToolApprovalCard {...makeProps({ respondToApproval })} />);
    await userEvent.click(screen.getByRole('button', { name: 'Decline' }));
    await waitFor(() => expect(respondToApproval).toHaveBeenCalledWith({ approved: false }));
  });

  it('renders server-supplied options instead of the default pair', () => {
    render(
      <ToolApprovalCard
        {...makeProps({
          approval: {
            id: 'appr-1',
            options: [
              { id: 'o1', kind: 'allow-always', label: 'Always allow' },
              { id: 'o2', kind: 'reject-once', label: 'Not now' },
            ],
          },
        } as Partial<Props>)}
      />
    );
    expect(screen.getByRole('button', { name: 'Always allow' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument();
  });

  it('treats a custom underscore-prefixed kind as a decision needing explicit approved', async () => {
    const respondToApproval = vi.fn().mockResolvedValue(undefined);
    render(
      <ToolApprovalCard
        {...makeProps({
          respondToApproval,
          approval: {
            id: 'appr-1',
            options: [{ id: 'esc', kind: '_escalate', label: 'Escalate' }],
          },
        } as Partial<Props>)}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: 'Escalate' }));
    // Not an allow kind, so it must not be sent as an approval.
    await waitFor(() =>
      expect(respondToApproval).toHaveBeenCalledWith({ optionId: 'esc', approved: false })
    );
  });

  it('sends optionId only when the option came from the server', async () => {
    // The distinction that broke live: assistant-ui validates `optionId` against the
    // server's option list, so a synthetic id from DEFAULT_OPTIONS is rejected with
    // `Tool approval has no option with id "allow-once"`. Server options are the
    // only ones safe to echo back.
    const respondToApproval = vi.fn().mockResolvedValue(undefined);
    render(
      <ToolApprovalCard
        {...makeProps({
          respondToApproval,
          approval: {
            id: 'appr-1',
            options: [{ id: 'srv-allow', kind: 'allow-once', label: 'Go ahead' }],
          },
        } as Partial<Props>)}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: 'Go ahead' }));
    await waitFor(() =>
      expect(respondToApproval).toHaveBeenCalledWith({ optionId: 'srv-allow', approved: true })
    );
  });

  it('renders nothing once a decision is recorded', () => {
    // The resolved state belongs to the normal tool card, which carries the result.
    const respondToApproval = vi.fn();
    const { container } = render(
      <ToolApprovalCard
        {...makeProps({ respondToApproval, approval: { id: 'appr-1', approved: true } })}
      />
    );
    expect(container).toBeEmptyDOMElement();
    expect(respondToApproval).not.toHaveBeenCalled();
  });

  it('renders nothing for a declined request', () => {
    const { container } = render(
      <ToolApprovalCard {...makeProps({ approval: { id: 'a', approved: false } })} />
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing for a cancelled or expired request', () => {
    const { container } = render(
      <ToolApprovalCard {...makeProps({ approval: { id: 'a', resolution: 'cancelled' } })} />
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing when the call is not gated', () => {
    const { container } = render(<ToolApprovalCard {...makeProps({ approval: undefined })} />);
    expect(container).toBeEmptyDOMElement();
  });
});
