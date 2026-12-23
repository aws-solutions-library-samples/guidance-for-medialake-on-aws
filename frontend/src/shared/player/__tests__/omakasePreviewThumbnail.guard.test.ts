/**
 * `<omakase-preview-thumbnail>` must never hold an `<img src="">`.
 *
 * The Omakase player's hover-preview element (`@byomakase/omakase-player` 1.3.1) wrote
 * `this.innerHTML = '<img src=""/>'` in `connectedCallback`, and its `thumbnailTrack`
 * setter wrote `img.src = ""` again. Every page with a player then carried an image with
 * an empty source: invalid markup, flagged by page audits, and some browsers re-request
 * the page's own URL as an image. The vendor CSS hides it (`img[src=""] {display: none}`),
 * so nothing was ever visible; the element was only noise.
 *
 * Nothing on our side could avoid it, which is why it is fixed in the local patch
 * (`patches/@byomakase__omakase-player@1.3.1.patch`, see `omakasePatch.guard.test.ts`):
 *
 * 1. No theme or chroming option creates the element conditionally. The default, audio
 *    and omakase themes put it in their scrubber template unconditionally.
 * 2. 1.3.1 is the latest release; the 1.3.2 prerelease still has the line.
 * 3. `htmlTemplateId` only fills extra slots on those themes; only the `custom` theme takes
 *    a whole template, and that drops the default theme's chroming on every mount.
 *
 * The patch creates the `<img>` lazily: none on connect, one (with `alt=""`, it is a
 * decorative hover frame) the first time a thumbnail URL arrives, and it is removed again
 * when the thumbnail track changes. That is what the vendor CSS already showed: nothing
 * until a frame is found. This test fails when the installed dist no longer carries the
 * change (an upgrade, or the patch failed to apply): re-port it or, if upstream fixed it,
 * drop that hunk from the patch.
 */
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { controlBarTemplateHtml } from '../controlBar/controlBarTemplate';

const require = createRequire(import.meta.url);
const pkgJsonPath = require.resolve('@byomakase/omakase-player/package.json');
const dist = readFileSync(join(dirname(pkgJsonPath), 'dist/omakase-player.es.js'), 'utf8');

/** The vendor's preview-thumbnail class body, from its thumbnailTrack setter to its disconnect. */
function previewThumbnailClass(): string {
  const match = dist.match(/\tset thumbnailTrack\(e\) \{[\s\S]*?\tdisconnectedCallback\(\) \{/);
  expect(match).not.toBeNull();
  return match?.[0] ?? '';
}

describe('<omakase-preview-thumbnail> image source', () => {
  it('writes no img on connect', () => {
    const body = previewThumbnailClass();
    expect(body).toContain('connectedCallback() {\n\t\tthis.replaceChildren(),');
    expect(dist).not.toContain('<img src=\\"\\"/>');
  });

  it('never blanks an img source; a new thumbnail track removes the old frame instead', () => {
    const body = previewThumbnailClass();
    expect(body).toContain('this._thumbnailTrack = e, this.querySelector("img")?.remove();');
    expect(body).not.toMatch(/\.src = ""/);
  });

  it('creates the img, with empty alt text, only when a thumbnail URL arrives', () => {
    const body = previewThumbnailClass();
    expect(body).toContain(
      'e && ((this.querySelector("img") ?? this.appendChild(Object.assign(document.createElement("img"), { alt: "" }))).src = e.url);'
    );
  });

  it('is never written as an img of our own by the control bar template', () => {
    for (const media of ['video', 'audio'] as const) {
      expect(controlBarTemplateHtml([1, 2], media)).not.toMatch(/<img\b/i);
    }
  });
});
