/**
 * `help-block` — authored guidance text, rendered as TEXT.
 *
 * ## Escaping here is a PROHIBITION, not a library
 *
 * There is no sanitiser, no escaper and no markdown parser in this repo —
 * `react-markdown`, `marked`, `DOMPurify` and `sanitize-html` are all absent from
 * `frontend/package.json` — and `dangerouslySetInnerHTML` appears in
 * `features/entities/` exactly twice, both times in a comment forbidding it. So the
 * policy is React's own text-node escaping: `helpText.body` is passed as a child, which
 * React escapes by construction. `__tests__/supportSections.test.tsx` pins it with a
 * `<script>alert(1)</script>` body that must render as visible text with no `<script>`
 * element anywhere in the document.
 *
 * **Do not add a markdown dependency to make this "richer".** A parser would replace a
 * guarantee that holds by construction with one that holds by configuration.
 *
 * A multi-line body therefore needs `whitespace-pre-line`, which is a CSS decision
 * rather than a parser: the authored newlines are preserved and nothing else about the
 * string is interpreted.
 *
 * ## No `helpText` is the AUTHORING GAP
 *
 * The contract's `helpText` is `{title?, body}`, closed, `body` required — but the
 * section's `if/then` only **forbids** `helpText` on a non-help-block section; it does
 * not **require** it on a help-block. So a `help-block` carrying no `helpText` is
 * structurally valid and reaches this component, and a blank `body` is the same gap one
 * step quieter. Both render the unbound state, in the `RelationshipUnbound` register.
 *
 * ## No heading
 *
 * `ViewSection` already renders the section's focusable `<h2>` from `section.label`.
 * The help block's own `helpText.title` is a `<p>` — the same choice `RelationshipEmpty`
 * and `AssetEmpty` make for their titles — so a page's heading outline stays h1 → h2
 * and a definition that sets both does not produce two headings for one block.
 */

import { useI18n } from '@/i18n';
import type { ViewComponentProps } from '../componentContract';
import { SupportGapBlock } from './SupportChrome';
import { helpTextOf } from './supportSectionModel';

export function HelpBlockSection({ section }: ViewComponentProps) {
  const { t } = useI18n('entities');
  const help = helpTextOf(section);

  if (help === null) {
    return (
      <SupportGapBlock
        testId={`help-block-unbound-${section.id}`}
        title={t('VIEW_RENDERER.HELP_UNBOUND')}
        description={t('VIEW_RENDERER.HELP_UNBOUND_DESC')}
      />
    );
  }

  return (
    <div
      data-testid={`help-block-${section.id}`}
      className="rounded-lg border border-[var(--surface-border)] bg-[var(--surface-bg)] p-3"
    >
      {help.title !== null ? (
        <p
          data-testid={`help-block-title-${section.id}`}
          // Author-entered, so plain text children — escaped at the component boundary
          // as entered. Not a heading; see the module doc.
          className="text-xs font-semibold text-text"
        >
          {help.title}
        </p>
      ) : null}
      {/*
        `whitespace-pre-line` is the whole of the multi-line story: the authored newlines
        survive and nothing else in the string is interpreted. No parser, no
        `dangerouslySetInnerHTML`, no sanitiser — see the module doc.
      */}
      <p
        data-testid={`help-block-body-${section.id}`}
        className="mt-1 whitespace-pre-line text-micro-1 leading-relaxed text-text-secondary"
      >
        {help.body}
      </p>
    </div>
  );
}
