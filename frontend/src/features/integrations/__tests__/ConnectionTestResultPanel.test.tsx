/**
 * ConnectionTestResultPanel — what a connection test checked, in the user's language.
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import fr from '@/i18n/locales/fr/integrations.json';
import en from '@/i18n/locales/en/integrations.json';

const locale = vi.hoisted(() => ({ current: 'fr' as 'fr' | 'en' }));

function lookup(tree: Record<string, unknown>, key: string): string | undefined {
  const value = key
    .split('.')
    .reduce<unknown>(
      (node, part) =>
        node && typeof node === 'object' ? (node as Record<string, unknown>)[part] : undefined,
      tree
    );
  return typeof value === 'string' ? value : undefined;
}

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) => {
      const text = lookup((locale.current === 'fr' ? fr : en) as Record<string, unknown>, key);
      if (text === undefined) return key;
      return text.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(options?.[name] ?? ''));
    },
  }),
}));

import { ConnectionTestResultPanel } from '../components/ConnectionTestResultPanel';
import type { ConnectionTestResult } from '../types';

const FAILED_WRITE: ConnectionTestResult = {
  status: 'failure',
  latencyMs: 640.4,
  message: 'The granted scopes lack tams-api/delete',
  testedAt: '2026-11-08T00:00:00Z',
  probe: 'tams',
  reason: 'SCOPE_MISSING',
  checks: [
    { name: 'credential_complete', status: 'passed' },
    { name: 'urls_allowed', status: 'passed' },
    { name: 'configured_scopes', status: 'failed' },
    { name: 'token_granted', status: 'skipped' },
  ],
  facts: { endpointHost: 'store.example.test', tokenHost: 'auth.example.test' },
};

describe('ConnectionTestResultPanel', () => {
  it('reads the reason, the checks and the facts in French', () => {
    locale.current = 'fr';
    render(<ConnectionTestResultPanel result={FAILED_WRITE} />);

    expect(screen.getByText('Test de connexion')).toBeInTheDocument();
    expect(screen.getByTestId('connection-test-reason')).toHaveTextContent(
      "L'identifiant n'a pas les portées nécessaires"
    );
    expect(screen.getByText('Portées configurées')).toBeInTheDocument();
    expect(screen.getAllByText('Ignoré')).toHaveLength(1);
    expect(screen.getByText('Hôte du magasin')).toBeInTheDocument();
    expect(screen.getByText(/Sonde du magasin TAMS/)).toHaveTextContent('640 ms');
  });

  it('reads the same result in English', () => {
    locale.current = 'en';
    render(<ConnectionTestResultPanel result={FAILED_WRITE} />);

    expect(screen.getByTestId('connection-test-reason')).toHaveTextContent(
      'The credential does not have the scopes it needs'
    );
    expect(screen.getByText('Configured scopes')).toBeInTheDocument();
    expect(screen.getByText('store.example.test')).toBeInTheDocument();
  });

  it("shows a value it does not know in the server's own words", () => {
    locale.current = 'en';
    render(
      <ConnectionTestResultPanel
        result={{
          ...FAILED_WRITE,
          probe: 'acme',
          reason: 'SOMETHING_NEW',
          checks: [{ name: 'acme_check', status: 'failed' }],
          facts: { grantedScopes: ['a/b'] },
        }}
      />
    );

    expect(screen.getByTestId('connection-test-reason')).toHaveTextContent(
      'The granted scopes lack tams-api/delete'
    );
    expect(screen.getByText('acme_check')).toBeInTheDocument();
    expect(screen.getByText('a/b')).toBeInTheDocument();
  });
});
