import { beforeEach, describe, expect, it, vi } from 'vitest';

const post = vi.fn();
vi.mock('@/shared/api', () => ({ api: { post: (...a: unknown[]) => post(...a) } }));
vi.mock('@/shared/api/mediaSession', () => ({ whenMediaSessionReady: () => Promise.resolve() }));

import {
  FILMSTRIP_HEAD_BYTES,
  fetchPosterFrame,
  frameFromFilmstrip,
  headCoversPosition,
  parseFilmstripHead,
  posterFrameQuery,
  rangeReachesEnd,
} from '../posterFrame';

const BASE = 'https://cdn.example.com/media/derived/a1/rep/v1/thumbnails.vtt';

/** A filmstrip with `count` one-second cues named f_.0000000.jpg …, as the pipeline writes it. */
function vtt(count: number): string {
  const ts = (s: number) =>
    `00:${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}.000`;
  const cues = Array.from(
    { length: count },
    (_, i) => `${i + 1}\n${ts(i)} --> ${ts(i + 1)}\nf_.${String(i).padStart(7, '0')}.jpg\n`
  );
  return `WEBVTT\n\n${cues.join('\n')}`;
}

describe('parseFilmstripHead', () => {
  it('parses a complete text in full', () => {
    expect(parseFilmstripHead(vtt(5), BASE, true).cues).toHaveLength(5);
  });

  it('keeps only cues whose separator it has seen when the text is a slice', () => {
    const text = vtt(10);
    // Cut in the middle of the 6th cue's FILENAME: a naive parse would name a different image.
    const cut = text.indexOf('f_.0000005') + 6;
    const head = parseFilmstripHead(text.slice(0, cut), BASE, false);
    expect(head.cues.map((c) => c.target)).toEqual([
      'f_.0000000.jpg',
      'f_.0000001.jpg',
      'f_.0000002.jpg',
      'f_.0000003.jpg',
      'f_.0000004.jpg',
    ]);
  });

  it('trusts a cue only after the blank line that ends it', () => {
    const text = vtt(3);
    const endOfThirdPayload = text.indexOf('f_.0000002.jpg') + 'f_.0000002.jpg'.length;
    // Payload complete but its terminating newline not yet received → still untrusted.
    expect(parseFilmstripHead(text.slice(0, endOfThirdPayload), BASE, false).cues).toHaveLength(2);
  });

  it('returns no cues when the slice holds no complete cue', () => {
    expect(
      parseFilmstripHead('WEBVTT\n\n1\n00:00:00.000 --> 00:00:01.0', BASE, false).cues
    ).toEqual([]);
  });

  it('copes with CRLF line endings', () => {
    const text = vtt(6).replace(/\n/g, '\r\n');
    const head = parseFilmstripHead(text.slice(0, text.indexOf('f_.0000004')), BASE, false);
    expect(head.cues.length).toBeGreaterThanOrEqual(3);
    expect(head.cues.every((c) => /^f_\.\d{7}\.jpg$/.test(c.target))).toBe(true);
  });
});

describe('headCoversPosition', () => {
  const head = parseFilmstripHead(vtt(10).slice(0, 220), BASE, false);

  it('is true when the head holds a cue starting at or after the position', () => {
    const last = head.cues[head.cues.length - 1].startMs;
    expect(headCoversPosition(head, false, last)).toBe(true);
    expect(headCoversPosition(head, false, 0)).toBe(true);
  });

  it('is false when the position is past the last cue the head holds', () => {
    const last = head.cues[head.cues.length - 1].startMs;
    expect(headCoversPosition(head, false, last + 1)).toBe(false);
  });

  it('is always true for a complete file, however far the position', () => {
    expect(headCoversPosition(head, true, 9_999_000)).toBe(true);
  });

  it('is false for an empty slice', () => {
    expect(headCoversPosition({ cues: [], baseUrl: BASE }, false, 0)).toBe(false);
  });
});

describe('rangeReachesEnd', () => {
  it('reads Content-Range', () => {
    expect(rangeReachesEnd('bytes 0-575/576')).toBe(true);
    expect(rangeReachesEnd('bytes 0-4095/4096')).toBe(true);
    expect(rangeReachesEnd('bytes 0-4095/70000')).toBe(false);
    expect(rangeReachesEnd('bytes 0-4095/*')).toBe(false);
    expect(rangeReachesEnd(null)).toBe(false);
    expect(rangeReachesEnd('garbage')).toBe(false);
  });
});

describe('frameFromFilmstrip', () => {
  it('returns the absolute image URL and the cue start', () => {
    const strip = parseFilmstripHead(vtt(10), BASE, true);
    expect(frameFromFilmstrip(strip, 3000)).toEqual({
      imageUrl: 'https://cdn.example.com/media/derived/a1/rep/v1/f_.0000003.jpg',
      frameAtMs: 3000,
    });
  });

  it('is the last frame for a position past the end — a short video', () => {
    const strip = parseFilmstripHead(vtt(2), BASE, true);
    expect(frameFromFilmstrip(strip, 3000)?.frameAtMs).toBe(1000);
  });

  it('is undefined for an empty filmstrip', () => {
    expect(frameFromFilmstrip({ cues: [], baseUrl: BASE }, 3000)).toBeUndefined();
  });
});

describe('fetchPosterFrame', () => {
  const fetchMock = vi.fn();

  // The batch resolver (`POST assets/resolve`) answers 207 with one decision per asset.
  const resolvesTo = (format = 'vtt', url = BASE) =>
    post.mockResolvedValue({
      data: {
        results: [
          {
            decision: 'resolved',
            primaryComponentId: 'c1',
            components: [{ componentId: 'c1', format, location: { signedUrl: url } }],
          },
        ],
      },
    });

  const respond = (body: string, init: { status?: number; range?: string } = {}) => {
    const status = init.status ?? 200;
    return {
      ok: status >= 200 && status < 300,
      status,
      headers: new Headers(init.range ? { 'content-range': init.range } : {}),
      text: () => Promise.resolve(body),
    };
  };

  beforeEach(() => {
    post.mockReset();
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  it('reads only the head and returns the frame at the second', async () => {
    resolvesTo();
    const full = vtt(1000);
    fetchMock.mockResolvedValueOnce(
      respond(full.slice(0, FILMSTRIP_HEAD_BYTES), {
        status: 206,
        range: `bytes 0-${FILMSTRIP_HEAD_BYTES - 1}/${full.length}`,
      })
    );
    const frame = await fetchPosterFrame('a1', 3);
    expect(frame?.imageUrl).toMatch(/f_\.0000003\.jpg$/);
    expect(frame?.frameAtMs).toBe(3000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][1].headers.Range).toBe(`bytes=0-${FILMSTRIP_HEAD_BYTES - 1}`);
    expect(fetchMock.mock.calls[0][1].credentials).toBe('include');
  });

  it('reads the whole track when the second is beyond what the head holds', async () => {
    resolvesTo();
    const full = vtt(1000);
    fetchMock
      .mockResolvedValueOnce(
        respond(full.slice(0, FILMSTRIP_HEAD_BYTES), {
          status: 206,
          range: `bytes 0-${FILMSTRIP_HEAD_BYTES - 1}/${full.length}`,
        })
      )
      .mockResolvedValueOnce(respond(full));
    const frame = await fetchPosterFrame('a1', 900);
    expect(frame?.imageUrl).toMatch(/f_\.0000900\.jpg$/);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[1][1].headers).toBeUndefined();
  });

  it('uses the response directly when the server ignores Range and sends it all', async () => {
    resolvesTo();
    fetchMock.mockResolvedValueOnce(respond(vtt(200), { status: 200 }));
    const frame = await fetchPosterFrame('a1', 150);
    expect(frame?.imageUrl).toMatch(/f_\.0000150\.jpg$/);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('uses the last frame of a video shorter than the second', async () => {
    resolvesTo();
    const text = vtt(2);
    fetchMock.mockResolvedValueOnce(
      respond(text, { status: 206, range: `bytes 0-${text.length - 1}/${text.length}` })
    );
    const frame = await fetchPosterFrame('a1', 3);
    expect(frame?.imageUrl).toMatch(/f_\.0000001\.jpg$/);
  });

  it('returns null when the asset has no filmstrip, without fetching anything', async () => {
    post.mockResolvedValue({ data: { results: [{ decision: 'no_match', components: [] }] } });
    expect(await fetchPosterFrame('a1', 3)).toBeNull();
    expect(post).toHaveBeenCalledWith('assets/resolve', {
      accepts: ['still/filmstrip'],
      sign: true,
      requests: [{ assetId: 'a1' }],
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('returns null when the filmstrip component is not a VTT', async () => {
    resolvesTo('jpeg');
    expect(await fetchPosterFrame('a1', 3)).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('returns null for an unreadable or empty filmstrip', async () => {
    resolvesTo();
    fetchMock.mockResolvedValueOnce(respond('', { status: 404 }));
    expect(await fetchPosterFrame('a1', 3)).toBeNull();
    fetchMock.mockResolvedValueOnce(respond('WEBVTT\n\n', { status: 200 }));
    expect(await fetchPosterFrame('a1', 3)).toBeNull();
  });

  it('throws on 403 so the one retry can take another run at the media-cookie race', async () => {
    resolvesTo();
    fetchMock.mockResolvedValueOnce(respond('', { status: 403 }));
    await expect(fetchPosterFrame('a1', 3)).rejects.toThrow(/cookie not ready/);
  });

  it('propagates the abort signal to the reads', async () => {
    resolvesTo();
    fetchMock.mockResolvedValueOnce(respond(vtt(10)));
    const controller = new AbortController();
    await fetchPosterFrame('a1', 3, controller.signal);
    expect(fetchMock.mock.calls[0][1].signal).toBe(controller.signal);
  });
});

describe('posterFrameQuery', () => {
  it('keys per asset and second, so changing the setting is a different question', () => {
    expect(posterFrameQuery('a1', 3).queryKey).not.toEqual(posterFrameQuery('a1', 5).queryKey);
    expect(posterFrameQuery('a1', 3).queryKey).not.toEqual(posterFrameQuery('a2', 3).queryKey);
  });

  it('keeps a found frame fresh for long but lets a "none" answer expire fast', () => {
    const q = posterFrameQuery('a1', 3);
    const found = q.staleTime({ state: { data: { imageUrl: 'x', frameAtMs: 0 } } });
    const missing = q.staleTime({ state: { data: null } });
    expect(found).toBeGreaterThan(missing);
    expect(missing).toBeLessThanOrEqual(60_000);
  });
});
