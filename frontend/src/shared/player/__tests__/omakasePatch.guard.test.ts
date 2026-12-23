/**
 * The installed Omakase player carries a local patch
 * (`patches/@byomakase__omakase-player@1.3.1.patch`, applied by pnpm):
 *
 * - `loadMainMedia` aborts with a plain Error once the player has been
 *   destroyed, instead of adding media to a destroyed repository. Its internal
 *   chain is not cancelled by unsubscribing the returned Observable, and
 *   `createMainMedia` is asynchronous, so a card torn down mid-load used to
 *   continue into a destroyed player.
 * - `AlertsManager` ignores alerts after `destroy()` instead of emitting on a
 *   completed Subject (`ObjectUnsubscribedError` from inside RxJS's error path,
 *   surfaced as an uncaught error).
 * - `MediaMetadataResolver.getMediaMetadataWithMediabunny` returns a teardown
 *   that disposes its mediabunny `Input` (and unsubscribes the inner forkJoin).
 *   Upstream creates the `Input` in a closure and never disposes it, so the
 *   probe's HTTP request is never cancelled. On a server that honours ranges it
 *   is a ~0.5 MiB aborted read; behind a proxy that answers `Range:` with a 200,
 *   mediabunny streams the whole body and nothing closes the reader — the
 *   download runs to the end of the file and survives `destroy()`, navigation
 *   included. `Input.dispose()` is the one hook mediabunny offers for exactly
 *   this ("If you want to cancel ongoing requests, use Input.dispose").
 * - `anchorTimelineAtFirstFragment` no longer forces hls.js `startPosition = 0`. On a
 *   live (sliding-window) TAMS load that made hls.js fetch the window's FIRST segment,
 *   then its FRAG_BUFFERED handler seek to the live sync point and fetch a second one
 *   before the first frame: two 3.5-4.4 MB segments and a seek on every live open.
 *   With hls.js's default (`-1`) a live load starts at the live sync point and a VOD
 *   load at 0, and media time 0 stays the first fragment's playlist time, so the
 *   window start and `tamsMetadata.mediaStartTime` are unchanged. The handler's seek
 *   to `liveSyncPosition` stays (it lands inside the fragment just buffered).
 *
 * - `<omakase-preview-thumbnail>` creates its `<img>` only when a thumbnail URL arrives,
 *   instead of writing `<img src="">` on connect. Pinned in
 *   `omakasePreviewThumbnail.guard.test.ts`.
 *
 * Reproduction: rapid search resubmits over a grid of video cards produced
 * 14 uncaught `ObjectUnsubscribedError`s per burst; 0 with the patch. Present
 * in 1.1.0, 1.2.1 and 1.3.1 (the latest release), so the patch must be re-ported (or
 * dropped only once upstream fixes it) on upgrade. This test fails when the
 * installed dist no longer carries the patch.
 */
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { describe, expect, it } from 'vitest';

const require = createRequire(import.meta.url);
const pkgJsonPath = require.resolve('@byomakase/omakase-player/package.json');
const dist = readFileSync(join(dirname(pkgJsonPath), 'dist/omakase-player.es.js'), 'utf8');

describe('@byomakase/omakase-player local patch', () => {
  it('starts a live HLS load at the live sync point, not at the window start', () => {
    const anchor = dist.match(/\tanchorTimelineAtFirstFragment\(e\) \{[\s\S]*?\n\t\}\n/);
    expect(anchor).not.toBeNull();
    expect(anchor?.[0]).not.toContain('startPosition');
    // The live-sync seek after the first buffered fragment is kept.
    expect(anchor?.[0]).toContain('currentTime = a.liveSyncPosition');
    // Upstream's forced start must be gone everywhere, or the patch failed to apply.
    expect(dist).not.toContain('e.config.startPosition = 0;');
  });

  it('aborts loadMainMedia on a destroyed player (two guards: before create, before add)', () => {
    const guards = dist.match(/Main media load aborted: player destroyed/g) ?? [];
    expect(guards).toHaveLength(2);
  });

  it('ignores alerts raised after AlertsManager.destroy()', () => {
    expect(dist).toContain('if (this._onEvent$.closed) return e.id;');
    expect(dist).toContain('if (this._onEvent$.closed) return;');
  });

  it('disposes the metadata resolver’s mediabunny Input when its Observable is torn down', () => {
    // The teardown must sit inside the resolver's `new Observable` body, after the forkJoin
    // subscription it also releases. Matched structurally rather than by bare substring so a
    // future `dispose()` elsewhere in the bundle cannot satisfy it by accident.
    const resolver = dist.match(
      /getMediaMetadataWithMediabunny\(e, t\) \{[\s\S]*?return \(\) => \{\s*o\?\.unsubscribe\(\), n\.dispose\(\);\s*\};/
    );
    expect(resolver).not.toBeNull();
    // Upstream's shape — a bare `Jt(i).subscribe(...)` as the Observable's last expression,
    // with no teardown — must be gone, or the patch failed to apply and the leak is back.
    expect(dist).not.toMatch(
      /\) : \(console\.debug\("No params to resolve"\), \w+\(e, r\)\);\s*\}\);\s*\}\s*\}, [\w$]+ =/
    );
  });
});
