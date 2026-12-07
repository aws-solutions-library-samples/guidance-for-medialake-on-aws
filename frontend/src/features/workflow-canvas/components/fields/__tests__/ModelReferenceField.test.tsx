/**
 * ModelReferenceField — policy awareness.
 *
 * `/models/selectable` stamps `allowedByPolicy` on each provider model. The
 * picker must (a) keep refused models visible but unselectable, labelled so the
 * builder knows policy — not a sync gap — withholds them, and (b) flag a stored
 * selection that a later policy change now refuses.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ModelReferenceField } from '../ModelReferenceField';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/utils/logger');

const mockUseSelectable = vi.fn();
vi.mock('@/features/ai/models/api/aliasHooks', () => ({
  useSelectable: (...args: unknown[]) => mockUseSelectable(...args),
}));

const ITEMS = [
  {
    kind: 'providerModel',
    providerId: 'bedrock',
    providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0',
    displayName: 'Claude 3 Haiku',
    status: 'active',
    capabilities: ['chat'],
    allowedByPolicy: true,
  },
  {
    kind: 'providerModel',
    providerId: 'fireworks',
    providerModelId: 'accounts/fireworks/models/llama-v3',
    displayName: 'Llama 3',
    status: 'active',
    capabilities: ['chat'],
    allowedByPolicy: false,
  },
  {
    kind: 'alias',
    aliasId: 'default-chat',
    displayName: 'Default chat',
    capability: 'chat',
    status: 'active',
  },
];

describe('ModelReferenceField — policy', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseSelectable.mockReturnValue({ data: ITEMS, isLoading: false, isError: false });
  });

  it('labels a policy-refused model and keeps it in the list', async () => {
    render(<ModelReferenceField label="Model" value={null} onChange={() => {}} />);

    await userEvent.click(screen.getByRole('button'));

    const refused = screen.getByRole('option', {
      name: 'Llama 3 — FORM.MODEL_NOT_ALLOWED_BY_POLICY',
    });
    expect(refused).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('option', { name: 'Claude 3 Haiku' })).not.toHaveAttribute(
      'aria-disabled',
      'true'
    );
    // Aliases are never disabled by the picker; their routes are checked per call.
    expect(screen.getByRole('option', { name: 'Default chat' })).not.toHaveAttribute(
      'aria-disabled',
      'true'
    );
  });

  it('does not emit a change for a refused model', async () => {
    const onChange = vi.fn();
    render(<ModelReferenceField label="Model" value={null} onChange={onChange} />);

    await userEvent.click(screen.getByRole('button'));
    await userEvent.click(
      screen.getByRole('option', { name: 'Llama 3 — FORM.MODEL_NOT_ALLOWED_BY_POLICY' })
    );

    expect(onChange).not.toHaveBeenCalled();
  });

  it('emits the tagged reference for an allowed model', async () => {
    const onChange = vi.fn();
    render(<ModelReferenceField label="Model" value={null} onChange={onChange} />);

    await userEvent.click(screen.getByRole('button'));
    await userEvent.click(screen.getByRole('option', { name: 'Claude 3 Haiku' }));

    expect(onChange).toHaveBeenCalledWith({
      kind: 'providerModel',
      providerId: 'bedrock',
      providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0',
    });
  });

  it('flags a stored selection the policy now refuses', () => {
    render(
      <ModelReferenceField
        label="Model"
        value={{
          kind: 'providerModel',
          providerId: 'fireworks',
          providerModelId: 'accounts/fireworks/models/llama-v3',
        }}
        onChange={() => {}}
      />
    );

    expect(screen.getByRole('alert')).toHaveTextContent(
      'FORM.SELECTED_MODEL_NOT_ALLOWED_BY_POLICY'
    );
  });

  it('shows no policy alert for an allowed stored selection', () => {
    render(
      <ModelReferenceField
        label="Model"
        value={{ kind: 'alias', aliasId: 'default-chat' }}
        onChange={() => {}}
      />
    );

    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('ModelReferenceField — not invocable', () => {
  const REALTIME = {
    kind: 'providerModel',
    providerId: 'elevenlabs',
    providerModelId: 'scribe_v2_realtime',
    displayName: 'Scribe v2 Realtime',
    status: 'active',
    capabilities: ['transcribe'],
    allowedByPolicy: true,
    unsupportedReason: 'realtime model served only over a WebSocket',
  };

  beforeEach(() => {
    vi.clearAllMocks();
    mockUseSelectable.mockReturnValue({
      data: [...ITEMS, REALTIME],
      isLoading: false,
      isError: false,
    });
  });

  it('keeps it visible, disabled, and labelled as unsupported rather than policy-refused', async () => {
    const onChange = vi.fn();
    render(<ModelReferenceField label="Model" value={null} onChange={onChange} />);

    await userEvent.click(screen.getByRole('button'));
    const option = screen.getByRole('option', {
      name: 'Scribe v2 Realtime — FORM.MODEL_NOT_INVOCABLE',
    });
    expect(option).toHaveAttribute('aria-disabled', 'true');

    await userEvent.click(option);
    expect(onChange).not.toHaveBeenCalled();
  });

  it('flags a stored selection that cannot be invoked, with its own message', () => {
    render(
      <ModelReferenceField
        label="Model"
        value={{
          kind: 'providerModel',
          providerId: 'elevenlabs',
          providerModelId: 'scribe_v2_realtime',
        }}
        onChange={() => {}}
      />
    );
    expect(screen.getByRole('alert')).toHaveTextContent('FORM.SELECTED_MODEL_NOT_INVOCABLE');
  });
});

describe('ModelReferenceField — access required', () => {
  // The provider account is not entitled: the fix is to request access from the
  // provider and sync, which is neither "not supported yet" nor a policy refusal.
  const GATED = {
    kind: 'providerModel',
    providerId: 'audioshake',
    providerModelId: 'music',
    displayName: 'Music',
    status: 'active',
    capabilities: ['audio'],
    allowedByPolicy: true,
    accessRequired: true,
  };

  beforeEach(() => {
    vi.clearAllMocks();
    mockUseSelectable.mockReturnValue({
      data: [...ITEMS, GATED],
      isLoading: false,
      isError: false,
    });
  });

  it('keeps it visible, disabled, and labelled as access-required', async () => {
    const onChange = vi.fn();
    render(<ModelReferenceField label="Model" value={null} onChange={onChange} />);

    await userEvent.click(screen.getByRole('button'));
    const option = screen.getByRole('option', { name: 'Music — FORM.MODEL_ACCESS_REQUIRED' });
    expect(option).toHaveAttribute('aria-disabled', 'true');

    await userEvent.click(option);
    expect(onChange).not.toHaveBeenCalled();
  });

  it('flags a stored selection that is now access-gated, with its own message', () => {
    render(
      <ModelReferenceField
        label="Model"
        value={{ kind: 'providerModel', providerId: 'audioshake', providerModelId: 'music' }}
        onChange={() => {}}
      />
    );

    const alerts = screen.getAllByRole('alert');
    expect(alerts).toHaveLength(1);
    expect(alerts[0]).toHaveTextContent('FORM.SELECTED_MODEL_ACCESS_REQUIRED');
  });

  it('labels "not supported yet" ahead of access, and access ahead of policy', async () => {
    mockUseSelectable.mockReturnValue({
      data: [
        {
          ...GATED,
          providerModelId: 'smart_mute',
          displayName: 'Smart Mute',
          unsupportedReason: 'contract unknown',
        },
        { ...GATED, providerModelId: 'music', displayName: 'Music', allowedByPolicy: false },
      ],
      isLoading: false,
      isError: false,
    });
    render(<ModelReferenceField label="Model" value={null} onChange={() => {}} />);

    await userEvent.click(screen.getByRole('button'));
    expect(
      screen.getByRole('option', { name: 'Smart Mute — FORM.MODEL_NOT_INVOCABLE' })
    ).toHaveAttribute('aria-disabled', 'true');
    expect(
      screen.getByRole('option', { name: 'Music — FORM.MODEL_ACCESS_REQUIRED' })
    ).toHaveAttribute('aria-disabled', 'true');
  });
});
