/**
 * Duplicate Review — decision-toned side-by-side surface.
 *
 * Lists pending `link_and_review` duplicate candidates and lets an operator resolve each one
 * beside its matched canonical. Distinct from the failure-toned DLQ Human Review surface: this
 * is a *decision* about a duplicate, not a *replay* of a failure. Scope-gated actions carry
 * consequence copy; within-connector merge is shown only for same-connector matches; a
 * cross-connector merge is never offered (guardrail).
 */

import { useState } from 'react';
import { Link } from '@tanstack/react-router';
import { Badge, Button, Spinner, Surface, TextArea } from '@/shared/components/ui/primitives';
import { useI18n } from '@/hooks/useI18n';
import { clsx } from 'clsx';
import {
  useDuplicateReviewDetail,
  useDuplicateReviewList,
  useResolveDuplicateReview,
} from '../api';
import type { DuplicateReviewCandidate, DuplicateReviewScope, ResolutionAction } from '../types';

// Small helpers

function lastSegment(uri: string | undefined): string {
  if (!uri) return '';
  const trimmed = uri.replace(/\/+$/, '');
  const idx = trimmed.lastIndexOf('/');
  return idx >= 0 ? trimmed.slice(idx + 1) : trimmed;
}

// Candidate list (left rail)

interface CandidateListProps {
  candidates: DuplicateReviewCandidate[];
  activeId: string | null;
  onSelect: (candidateId: string) => void;
}

function CandidateList({ candidates, activeId, onSelect }: CandidateListProps) {
  const { t } = useI18n('assets');
  return (
    <Surface variant="card" className="flex h-full w-80 shrink-0 flex-col overflow-hidden">
      <Surface.Header className="flex items-center justify-between">
        <span className="text-sm font-semibold text-text">{t('DUPLICATE_REVIEW.LIST.HEADER')}</span>
        <Badge variant="warning">{candidates.length}</Badge>
      </Surface.Header>
      <div className="flex-1 overflow-y-auto p-2">
        {candidates.map((candidate) => {
          const isActive = candidate.candidateId === activeId;
          return (
            <Button
              key={candidate.candidateId}
              variant="ghost"
              onPress={() => onSelect(candidate.candidateId)}
              className={clsx(
                'mb-1 w-full justify-start rounded-md px-3 py-2 text-left',
                isActive && 'bg-primary/10'
              )}
            >
              <span className="flex w-full flex-col gap-1">
                <span className="truncate text-sm font-medium text-text">
                  {lastSegment(candidate.candidateUri)}
                </span>
                <span className="flex items-center gap-2">
                  <Badge variant={candidate.scope === 'same_connector' ? 'primary' : 'warning'}>
                    {t(
                      candidate.scope === 'same_connector'
                        ? 'DUPLICATE_REVIEW.SCOPE.SAME'
                        : 'DUPLICATE_REVIEW.SCOPE.CROSS'
                    )}
                  </Badge>
                  <span className="truncate text-xs text-muted">{candidate.connectorId}</span>
                </span>
              </span>
            </Button>
          );
        })}
      </div>
    </Surface>
  );
}

// Per-side info card

interface InfoRowProps {
  label: string;
  value: string | undefined;
}

function InfoRow({ label, value }: InfoRowProps) {
  return (
    <div className="flex flex-col gap-0.5 py-1">
      <span className="text-xs uppercase tracking-wide text-muted">{label}</span>
      <span className="break-all text-sm text-text">{value || '—'}</span>
    </div>
  );
}

// Scope-gated resolution actions

interface ActionDef {
  action: ResolutionAction;
  labelKey: string;
  consequenceKey: string;
  variant: 'primary' | 'default' | 'outline' | 'danger';
}

const ACTION_DEFS: ActionDef[] = [
  {
    action: 'confirm_link',
    labelKey: 'DUPLICATE_REVIEW.ACTIONS.CONFIRM_LINK',
    consequenceKey: 'DUPLICATE_REVIEW.CONSEQUENCE.CONFIRM_LINK',
    variant: 'primary',
  },
  {
    action: 'keep_independent',
    labelKey: 'DUPLICATE_REVIEW.ACTIONS.KEEP_INDEPENDENT',
    consequenceKey: 'DUPLICATE_REVIEW.CONSEQUENCE.KEEP_INDEPENDENT',
    variant: 'default',
  },
  {
    action: 'within_connector_merge',
    labelKey: 'DUPLICATE_REVIEW.ACTIONS.MERGE',
    consequenceKey: 'DUPLICATE_REVIEW.CONSEQUENCE.MERGE',
    variant: 'outline',
  },
  {
    action: 'discard',
    labelKey: 'DUPLICATE_REVIEW.ACTIONS.DISCARD',
    consequenceKey: 'DUPLICATE_REVIEW.CONSEQUENCE.DISCARD',
    variant: 'danger',
  },
];

interface ResolutionActionsProps {
  candidateId: string;
  scope: DuplicateReviewScope;
}

function ResolutionActions({ candidateId, scope }: ResolutionActionsProps) {
  const { t } = useI18n('assets');
  const [reason, setReason] = useState('');
  const resolve = useResolveDuplicateReview();

  // Guardrail: within-connector merge is never available for a cross-connector candidate.
  const actions = ACTION_DEFS.filter(
    (def) => def.action !== 'within_connector_merge' || scope === 'same_connector'
  );

  return (
    <div className="flex flex-col gap-3">
      {scope === 'cross_connector' && (
        <p className="text-xs text-muted">{t('DUPLICATE_REVIEW.MERGE_UNAVAILABLE_CROSS')}</p>
      )}
      <TextArea
        label={t('DUPLICATE_REVIEW.REASON.LABEL')}
        placeholder={t('DUPLICATE_REVIEW.REASON.PLACEHOLDER')}
        value={reason}
        onChange={setReason}
        rows={2}
      />
      <div className="grid gap-2 sm:grid-cols-2">
        {actions.map((def) => (
          <Surface key={def.action} variant="input" className="flex flex-col gap-2 p-3">
            <p className="text-xs text-muted">{t(def.consequenceKey)}</p>
            <Button
              variant={def.variant}
              isDisabled={resolve.isPending}
              onPress={() =>
                resolve.mutate({
                  candidateId,
                  action: def.action,
                  reason: reason.trim() || undefined,
                })
              }
            >
              {t(def.labelKey)}
            </Button>
          </Surface>
        ))}
      </div>
    </div>
  );
}

// Side-by-side compare panel (right)

function ComparePanel({ candidateId }: { candidateId: string }) {
  const { t } = useI18n('assets');
  const { data: candidate, isLoading, isError } = useDuplicateReviewDetail(candidateId);

  if (isLoading) {
    return (
      <div className="flex h-full items-center justify-center">
        <Spinner size="lg" label={t('DUPLICATE_REVIEW.LOADING')} />
      </div>
    );
  }
  if (isError || !candidate) {
    return <p className="p-4 text-sm text-danger">{t('DUPLICATE_REVIEW.ERROR')}</p>;
  }

  const isSameConnector = candidate.scope === 'same_connector';

  return (
    <div className="flex flex-col gap-4">
      {/* Scope banner */}
      <Surface
        variant="card"
        className={clsx(
          'border-l-4 p-4',
          isSameConnector ? 'border-l-primary' : 'border-l-status-warning-text'
        )}
      >
        <div className="flex items-center gap-3">
          <Badge variant={isSameConnector ? 'primary' : 'warning'}>
            {t(isSameConnector ? 'DUPLICATE_REVIEW.SCOPE.SAME' : 'DUPLICATE_REVIEW.SCOPE.CROSS')}
          </Badge>
          <p className="text-sm text-text">
            {t(
              isSameConnector
                ? 'DUPLICATE_REVIEW.SCOPE.SAME_DESC'
                : 'DUPLICATE_REVIEW.SCOPE.CROSS_DESC'
            )}
          </p>
        </div>
      </Surface>

      {/* Checksum-match callout */}
      <Surface variant="card" className="flex flex-wrap items-center gap-2 bg-primary/5 p-3">
        <Badge variant="success">{t('DUPLICATE_REVIEW.CHECKSUM.MATCH')}</Badge>
        <span className="text-xs uppercase tracking-wide text-muted">
          {candidate.checksumAlgorithm || t('DUPLICATE_REVIEW.CHECKSUM.LABEL')}
        </span>
        <code className="break-all text-sm text-text">{candidate.contentHash}</code>
      </Surface>

      {/* Side-by-side */}
      <div className="grid gap-4 lg:grid-cols-2">
        {/* Candidate (not yet an asset) */}
        <Surface
          variant="card"
          className="border-2 border-dashed border-border p-4"
          aria-label={t('DUPLICATE_REVIEW.CANDIDATE.TITLE')}
        >
          <div className="mb-2 flex items-center justify-between">
            <span className="text-sm font-semibold text-text">
              {t('DUPLICATE_REVIEW.CANDIDATE.TITLE')}
            </span>
            <Badge variant="warning">{t('DUPLICATE_REVIEW.CANDIDATE.NOT_ASSET')}</Badge>
          </div>
          <InfoRow
            label={t('DUPLICATE_REVIEW.FIELDS.KEY')}
            value={lastSegment(candidate.candidateUri)}
          />
          <InfoRow label={t('DUPLICATE_REVIEW.FIELDS.URI')} value={candidate.candidateUri} />
          <InfoRow label={t('DUPLICATE_REVIEW.FIELDS.CONNECTOR')} value={candidate.connectorId} />
          <InfoRow label={t('DUPLICATE_REVIEW.FIELDS.PROVIDER')} value={candidate.provider} />
          <InfoRow label={t('DUPLICATE_REVIEW.FIELDS.CREATED')} value={candidate.createdAt} />
        </Surface>

        {/* Matched canonical */}
        <Surface variant="card" className="p-4" aria-label={t('DUPLICATE_REVIEW.CANONICAL.TITLE')}>
          <div className="mb-2 flex items-center justify-between">
            <span className="text-sm font-semibold text-text">
              {t('DUPLICATE_REVIEW.CANONICAL.TITLE')}
            </span>
            {candidate.canonicalAssetId && (
              <Link
                to="/assets/$assetId"
                params={{ assetId: candidate.canonicalAssetId }}
                className="text-sm text-primary underline"
              >
                {t('DUPLICATE_REVIEW.CANONICAL.VIEW')}
              </Link>
            )}
          </div>
          <InfoRow
            label={t('DUPLICATE_REVIEW.FIELDS.ASSET_ID')}
            value={candidate.canonicalAssetId}
          />
          <InfoRow label={t('DUPLICATE_REVIEW.FIELDS.CHECKSUM')} value={candidate.contentHash} />
          <p className="mt-2 text-xs text-muted">
            {t('DUPLICATE_REVIEW.CANONICAL.DEFAULT_TARGET')}
          </p>
        </Surface>
      </div>

      <ResolutionActions candidateId={candidate.candidateId} scope={candidate.scope} />
    </div>
  );
}

// Page

export function DuplicateReviewPage() {
  const { t } = useI18n('assets');
  const { data: candidates, isLoading } = useDuplicateReviewList('pending');
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const list = candidates ?? [];
  const activeId = selectedId ?? list[0]?.candidateId ?? null;

  return (
    <div className="flex h-full w-full flex-col gap-4 p-4">
      <header>
        <h1 className="text-xl font-semibold text-text">{t('DUPLICATE_REVIEW.TITLE')}</h1>
        <p className="text-sm text-muted">{t('DUPLICATE_REVIEW.SUBTITLE')}</p>
      </header>

      {isLoading ? (
        <div className="flex flex-1 items-center justify-center">
          <Spinner size="lg" label={t('DUPLICATE_REVIEW.LOADING')} />
        </div>
      ) : list.length === 0 ? (
        <div className="flex flex-1 items-center justify-center">
          <p className="text-sm text-muted">{t('DUPLICATE_REVIEW.EMPTY')}</p>
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 gap-4">
          <CandidateList candidates={list} activeId={activeId} onSelect={setSelectedId} />
          <section className="min-w-0 flex-1 overflow-y-auto">
            {activeId ? (
              <ComparePanel candidateId={activeId} />
            ) : (
              <p className="p-4 text-sm text-muted">{t('DUPLICATE_REVIEW.SELECT_PROMPT')}</p>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
