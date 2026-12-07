/**
 * The PDF viewer reads a same-origin /media/* file only once the media-session
 * cookies exist, and retries once behind the mint.
 *
 * pdf.js fetches with XHR, which the media-session healer cannot re-request. On
 * the dev environment a DOCX asset's PDF preview was read in the same
 * second the cookies were minted, rejected at the CloudFront edge with 403, and the
 * viewer stayed on "Failed to load PDF".
 */

import { act, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('pdfjs-dist/build/pdf.worker.min.mjs?url', () => ({ default: 'worker.js' }));

const session = vi.hoisted(() => ({ resolvers: [] as Array<() => void> }));
vi.mock('@/shared/api/mediaSession', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api/mediaSession')>();
  const mocked = {
    ...actual,
    whenMediaSessionReady: () =>
      new Promise<void>((resolve) => {
        session.resolvers.push(resolve);
      }),
  };
  return { ...mocked, whenMediaRetryIsWorthIt: () => mocked.whenMediaSessionReady() };
});

/** Each <Document> mount: which file it read, and its error callback. */
const docs = vi.hoisted(() => ({
  mounts: [] as Array<{ file: unknown; fail: (e: Error) => void }>,
}));
vi.mock('react-pdf', () => ({
  pdfjs: { GlobalWorkerOptions: {} },
  Document: ({ file, onLoadError }: { file: unknown; onLoadError: (e: Error) => void }) => {
    docs.mounts.push({ file, fail: onLoadError });
    return <div data-testid="pdf-document" data-file={String(file)} />;
  },
  Page: () => null,
}));

import PDFViewer from '../PDFViewer';

const SIGNED = '/media/proxy/tenant/default/assets/a1/representations/r1/v1/document.pdf';

function viewer(url: string) {
  return render(<PDFViewer asset={{ url } as never} />);
}

const releaseMint = async () => {
  await act(async () => {
    session.resolvers.splice(0).forEach((r) => r());
  });
};

beforeEach(() => {
  session.resolvers = [];
  docs.mounts = [];
});

describe('PDFViewer and the media-session cookies', () => {
  it('does not read a /media/* file until the cookies are minted', async () => {
    viewer(SIGNED);
    expect(screen.queryByTestId('pdf-document')).toBeNull();

    await releaseMint();

    expect(screen.getByTestId('pdf-document').getAttribute('data-file')).toBe(SIGNED);
  });

  it('retries a failed read once behind the mint, then reports the second failure', async () => {
    viewer(SIGNED);
    await releaseMint();
    const before = docs.mounts.length;

    await act(async () =>
      docs.mounts[docs.mounts.length - 1].fail(new Error('Unexpected server response (403)'))
    );
    expect(screen.queryByText('PLAYER.FAILED_TO_LOAD_PDF')).toBeNull();
    await releaseMint();
    expect(docs.mounts.length).toBeGreaterThan(before);

    await act(async () =>
      docs.mounts[docs.mounts.length - 1].fail(new Error('Unexpected server response (403)'))
    );
    expect(screen.getByText('PLAYER.FAILED_TO_LOAD_PDF')).toBeTruthy();
  });

  it('reads any other url straight away', () => {
    viewer('https://elsewhere.example/doc.pdf');
    expect(screen.getByTestId('pdf-document').getAttribute('data-file')).toBe(
      'https://elsewhere.example/doc.pdf'
    );
    expect(session.resolvers).toHaveLength(0);
  });
});
