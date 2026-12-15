/**
 * A connector whose integration lost its sign-in says so and offers Reconnect for that
 * integration; one whose sign-in is fine shows nothing.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

const signInState = vi.hoisted(() => vi.fn());
vi.mock('@/shared/components/integrations/IntegrationSignInState', () => ({
  IntegrationSignInState: (props: { integrationId: string; inNewTab?: boolean }) => {
    signInState(props);
    return <button type="button">reconnect {props.integrationId}</button>;
  },
}));

import { ConnectorAuthorizationLost } from '../ConnectorAuthorizationLost';

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('ConnectorAuthorizationLost', () => {
  it('names the lost sign-in and offers Reconnect for its integration', () => {
    render(
      <ConnectorAuthorizationLost
        authorization={{ state: 'lost', integrationId: 'int-box', at: '2026-12-09T00:00:00Z' }}
      />
    );
    expect(screen.getByRole('alert')).toHaveTextContent('CONNECTORS.AUTHORIZATION_LOST.TITLE');
    expect(screen.getByText('reconnect int-box')).toBeInTheDocument();
    // The provider takes over this tab: nothing on the page is lost.
    expect(signInState).toHaveBeenCalledWith({ integrationId: 'int-box', inNewTab: false });
  });

  it('shows nothing while the sign-in is fine', () => {
    const { container } = render(<ConnectorAuthorizationLost authorization={null} />);
    expect(container.innerHTML).toBe('');
  });
});
