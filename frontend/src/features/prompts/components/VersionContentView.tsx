/**
 * Read-only renderer for a prompt snapshot's full v2 content.
 *
 * Shared by the version detail dialog. Every section a published version can carry
 * is shown, because a version view is what someone reads when deciding whether to
 * roll back — hiding the output contract or the invocation context would hide the
 * two things most likely to be the reason.
 */

import { useI18n } from '@/i18n';
import { Chip } from '@/shared/components/ui/primitives';
import { toPrettyJson } from '../utils/diff';
import {
  categoryLabelKey,
  contentTypeLabelKey,
  enforcementModeLabelKey,
  historyPolicyLabelKey,
  inputModalityLabelKey,
  invocationModeLabelKey,
  onUnsupportedLabelKey,
  outputModalityLabelKey,
  piiPolicyLabelKey,
  renderAsLabelKey,
  roleLabelKey,
  slotTypeLabelKey,
  sourceBindingLabelKey,
} from '../utils/labels';
import type { ComparableContent, PromptSegment } from '../types';

interface VersionContentViewProps {
  content: ComparableContent;
}

function Section({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <h4 className="mb-1 text-xs font-semibold text-text-secondary">{label}</h4>
      {children}
    </div>
  );
}

function JsonBlock({ value }: { value: unknown }) {
  return (
    <pre className="whitespace-pre-wrap break-words rounded-lg border border-border/50 bg-surface/50 p-3 font-mono text-xs text-text">
      {toPrettyJson(value)}
    </pre>
  );
}

/** One segment card — heading identifies it, body shows whatever it carries. */
function SegmentCard({ segment, index }: { segment: PromptSegment; index: number }) {
  const { t } = useI18n('prompts');

  return (
    <div className="rounded-lg border border-border/50 bg-surface/50 p-3">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <span className="text-xs text-text-secondary">{index + 1}</span>
        <span className="font-mono text-sm text-text">
          {segment.segmentId || t('EDITOR.UNNAMED_SEGMENT')}
        </span>
        <Chip size="sm" className="bg-surface text-text-secondary">
          {t(roleLabelKey(segment.role))}
        </Chip>
        <Chip size="sm" className="bg-primary/15 text-primary">
          {t(contentTypeLabelKey(segment.contentType))}
        </Chip>
        {segment.cacheable ? (
          <Chip size="sm" className="bg-status-info-bg text-status-info-text">
            {t('EDITOR.CACHEABLE')}
          </Chip>
        ) : null}
      </div>

      {segment.templateBody ? (
        <pre className="whitespace-pre-wrap break-words font-sans text-sm text-text">
          {segment.templateBody}
        </pre>
      ) : null}

      {segment.mediaUrl ? (
        <p className="break-all font-mono text-xs text-text-secondary">{segment.mediaUrl}</p>
      ) : null}

      {segment.schemaRef ? (
        <p className="font-mono text-xs text-text-secondary">
          {`${segment.schemaRef.blockId} @ v${segment.schemaRef.major}`}
          {segment.renderAs ? ` · ${t(renderAsLabelKey(segment.renderAs))}` : ''}
        </p>
      ) : null}

      {segment.jsonSchema ? <JsonBlock value={segment.jsonSchema} /> : null}

      {segment.entityRefs && segment.entityRefs.length > 0 ? (
        <div className="mt-1 flex flex-wrap gap-1">
          {segment.entityRefs.map((ref) => (
            <Chip key={ref.name} size="sm" className="bg-status-info-bg text-status-info-text">
              {ref.name}
            </Chip>
          ))}
        </div>
      ) : null}

      {segment.conditional ? (
        <p className="mt-1 font-mono text-xs text-text-secondary">{`if: ${segment.conditional}`}</p>
      ) : null}
    </div>
  );
}

export function VersionContentView({ content }: VersionContentViewProps) {
  const { t } = useI18n('prompts');
  const segments = content.segments ?? [];
  const templateVariables = content.templateVariables ?? [];
  const slots = content.slots ?? [];
  const contract = content.outputContract;
  const invocation = content.invocationContext;

  return (
    <div className="space-y-5">
      {content.category || content.modalityIo ? (
        <div className="flex flex-wrap items-center gap-2">
          {content.category ? (
            <Chip size="sm" className="bg-primary/15 text-primary">
              {t(categoryLabelKey(content.category))}
            </Chip>
          ) : null}
          {content.modalityIo
            ? content.modalityIo.input.map((modality) => (
                <Chip key={`in-${modality}`} size="sm" className="bg-surface text-text-secondary">
                  {t(inputModalityLabelKey(modality))}
                </Chip>
              ))
            : null}
          {content.modalityIo ? <span className="text-xs text-text-secondary">{'→'}</span> : null}
          {content.modalityIo
            ? content.modalityIo.output.map((modality) => (
                <Chip key={`out-${modality}`} size="sm" className="bg-surface text-text-secondary">
                  {t(outputModalityLabelKey(modality))}
                </Chip>
              ))
            : null}
        </div>
      ) : null}

      {segments.length > 0 ? (
        <Section label={t('EDITOR.SEGMENTS')}>
          <div className="space-y-2">
            {segments.map((segment, index) => (
              <SegmentCard key={`${segment.segmentId}-${index}`} segment={segment} index={index} />
            ))}
          </div>
        </Section>
      ) : null}

      {slots.length > 0 ? (
        <Section label={t('EDITOR.SLOTS')}>
          <div className="space-y-1">
            {slots.map((slot) => (
              <div
                key={slot.name}
                className="flex flex-wrap items-center gap-2 border-b border-border/30 py-1 text-sm last:border-0"
              >
                <span className="font-mono text-text">{slot.name}</span>
                <Chip size="sm" className="bg-surface text-text-secondary">
                  {t(slotTypeLabelKey(slot.type))}
                </Chip>
                <Chip size="sm" className="bg-surface text-text-secondary">
                  {t(sourceBindingLabelKey(slot.sourceBinding))}
                </Chip>
                {/* The PII policy is shown for every slot, not only the restricted
                    ones: `allow` on a slot that carries names is the finding, and it
                    is invisible if only `redact`/`reject` get a chip. */}
                <Chip size="sm" className="bg-surface text-text-secondary">
                  {t(piiPolicyLabelKey(slot.piiPolicy))}
                </Chip>
                {slot.required ? (
                  <Chip size="sm" className="bg-status-info-bg text-status-info-text">
                    {t('EDITOR.REQUIRED')}
                  </Chip>
                ) : null}
                {slot.description ? (
                  <span className="truncate text-text-secondary">{slot.description}</span>
                ) : null}
              </div>
            ))}
          </div>
        </Section>
      ) : null}

      {templateVariables.length > 0 ? (
        <Section label={t('EDITOR.TEMPLATE_VARIABLES')}>
          <div className="space-y-1">
            {templateVariables.map((variable) => (
              <div
                key={variable.name}
                className="flex flex-wrap items-center gap-2 border-b border-border/30 py-1 text-sm last:border-0"
              >
                <span className="font-mono text-text">{variable.name}</span>
                <span className="font-mono text-xs text-text-secondary">
                  {variable.substituteInto}
                </span>
                {variable.frozen ? (
                  <Chip size="sm" className="bg-surface text-text-secondary">
                    {t('EDITOR.FROZEN')}
                  </Chip>
                ) : null}
                {variable.required ? (
                  <Chip size="sm" className="bg-status-info-bg text-status-info-text">
                    {t('EDITOR.REQUIRED')}
                  </Chip>
                ) : null}
              </div>
            ))}
          </div>
        </Section>
      ) : null}

      {contract ? (
        <Section label={t('EDITOR.OUTPUT_CONTRACT')}>
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <Chip size="sm" className="bg-primary/15 text-primary">
                {t(enforcementModeLabelKey(contract.enforcementMode))}
              </Chip>
              <Chip size="sm" className="bg-surface text-text-secondary">
                {t(onUnsupportedLabelKey(contract.onUnsupported))}
              </Chip>
              <span className="text-xs text-text-secondary">
                {t('EDITOR.PASS_COUNT')}: <span className="text-text">{contract.passCount}</span>
              </span>
            </div>
            {contract.schemaRef ? (
              <p className="font-mono text-xs text-text-secondary">
                {`${contract.schemaRef.blockId} @ v${contract.schemaRef.major}`}
              </p>
            ) : null}
            {contract.jsonSchema ? <JsonBlock value={contract.jsonSchema} /> : null}
            {contract.segmentDefinitions && contract.segmentDefinitions.length > 0 ? (
              <JsonBlock value={contract.segmentDefinitions} />
            ) : null}
          </div>
        </Section>
      ) : null}

      {invocation ? (
        <Section label={t('EDITOR.INVOCATION_CONTEXT')}>
          <div className="flex flex-wrap items-center gap-2">
            <Chip size="sm" className="bg-surface text-text-secondary">
              {t(invocationModeLabelKey(invocation.invocationMode))}
            </Chip>
            <Chip size="sm" className="bg-surface text-text-secondary">
              {t(historyPolicyLabelKey(invocation.historyPolicy.kind))}
              {invocation.historyPolicy.window ? ` (${invocation.historyPolicy.window})` : ''}
            </Chip>
            {invocation.guardrailRef ? (
              <span className="font-mono text-xs text-text-secondary">
                {invocation.guardrailRef}
              </span>
            ) : null}
          </div>
          {invocation.toolBindings && invocation.toolBindings.length > 0 ? (
            <div className="mt-2 space-y-1">
              {invocation.toolBindings.map((tool) => (
                <div key={tool.name} className="text-sm">
                  <span className="font-mono text-text">{tool.name}</span>
                  {tool.description ? (
                    <span className="ml-2 text-text-secondary">{tool.description}</span>
                  ) : null}
                </div>
              ))}
            </div>
          ) : null}
        </Section>
      ) : null}
    </div>
  );
}
