/**
 * The two players are on the media entry point's export list, but a Space that never shows a
 * player must not load the player files (and the large player library) with the entry point.
 */
import { readFileSync, existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { render, screen } from '@testing-library/react';
import ts from 'typescript';
import { describe, expect, it, vi } from 'vitest';
import { SDK_DIR } from './sdkSurface';

vi.mock('@/features/asset-detail/components/players/video/OmakaseVideoPlayer', () => ({
  OmakaseVideoPlayer: () => <div data-testid="video-player" />,
}));
vi.mock('@/features/asset-detail/components/players/audio/OmakaseAudioPlayer', () => ({
  OmakaseAudioPlayer: () => <div data-testid="audio-player" />,
}));

import { OmakaseAudioPlayer, OmakaseVideoPlayer } from '@medialake/spaces-sdk/media';

/** Static (not `import type`, not `import()`) module specifiers of a file. */
function staticImports(file: string): string[] {
  const sf = ts.createSourceFile(
    file,
    readFileSync(file, 'utf8'),
    ts.ScriptTarget.Latest,
    true,
    ts.ScriptKind.TSX
  );
  const out: string[] = [];
  sf.forEachChild((n) => {
    if (
      ts.isImportDeclaration(n) &&
      !n.importClause?.isTypeOnly &&
      ts.isStringLiteral(n.moduleSpecifier)
    )
      out.push(n.moduleSpecifier.text);
    if (
      ts.isExportDeclaration(n) &&
      !n.isTypeOnly &&
      n.moduleSpecifier &&
      ts.isStringLiteral(n.moduleSpecifier)
    )
      out.push(n.moduleSpecifier.text);
  });
  return out;
}

const resolveLocal = (from: string, spec: string): string | null => {
  const base = join(dirname(from), spec);
  return ['.ts', '.tsx', '/index.ts', '/index.tsx'].map((e) => base + e).find(existsSync) ?? null;
};

describe('media entry point and the player files', () => {
  it('has no static import path from media/index.ts to a player file', () => {
    const seen = new Set<string>();
    const offenders: string[] = [];
    const walk = (file: string) => {
      if (seen.has(file)) return;
      seen.add(file);
      for (const spec of staticImports(file)) {
        if (/players\/(video|audio)\/|Omakase(Video|Audio)Player'?$/.test(spec))
          offenders.push(`${file} -> ${spec}`);
        if (spec.startsWith('.')) {
          const next = resolveLocal(file, spec);
          if (next) walk(next);
        }
      }
    };
    walk(join(SDK_DIR, 'media', 'index.ts'));
    expect(seen.size).toBeGreaterThan(1); // the wrappers file is part of the walk
    expect(offenders).toEqual([]);
  });

  it('loads each player with a dynamic import', () => {
    const wrappers = readFileSync(join(SDK_DIR, 'media', 'players.tsx'), 'utf8');
    expect(wrappers).toContain(
      "import('@/features/asset-detail/components/players/video/OmakaseVideoPlayer')"
    );
    expect(wrappers).toContain(
      "import('@/features/asset-detail/components/players/audio/OmakaseAudioPlayer')"
    );
  });

  it('renders the player once loaded, behind its own fallback', async () => {
    const asset = {
      assetId: 'a',
      name: 'n',
      type: 'video',
      status: 'active',
      size: 0,
      url: 'u',
    } as never;
    const { unmount } = render(<OmakaseVideoPlayer asset={asset} />);
    expect(screen.getByRole('status')).toBeInTheDocument(); // the fallback, before the file loads
    expect(await screen.findByTestId('video-player')).toBeInTheDocument();
    unmount();
    render(<OmakaseAudioPlayer asset={asset} />);
    expect(await screen.findByTestId('audio-player')).toBeInTheDocument();
  });
});
