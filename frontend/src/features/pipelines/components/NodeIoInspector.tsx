/**
 * NodeIoInspector — inline node I/O inspection.
 *
 * Rendered inside a timeline row accordion AND the canvas node dock (identical
 * content). Shows Input/Output JSON + links to produced
 * Representations/Components + a Preview button for media. Secrets are masked;
 * large/binary payloads are fetched ON DEMAND (only when the row is expanded),
 * never eagerly — the manifest is loaded lazily via the passed loader.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Spinner } from '@/shared/components/ui/primitives';
import type { StepExecution } from '../types';

/** Loader for a step's I/O manifest (by reference — fetched on demand). */
export type StepManifestLoader = (step: StepExecution) => Promise<StepManifest>;

export interface StepManifest {
  input?: unknown;
  output?: unknown;
  representations?: Array<{ representationId: string; assetId: string; label?: string }>;
  components?: Array<{ componentId: string; label?: string }>;
  media?: Array<{ url?: string; representationId?: string; kind: string; label?: string }>;
}

const SECRET_RE =
  /(secret|password|passwd|token|credential|api_?key|access_?key|private_?key|authorization)/i;

/** Recursively mask secret-looking keys in a payload (defence-in-depth; the
 * backend also masks — see mask_secrets — but the UI must never render one). */
export function maskSecrets(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(maskSecrets);
  if (value && typeof value === 'object') {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      out[k] = SECRET_RE.test(k) ? '***' : maskSecrets(v);
    }
    return out;
  }
  return value;
}

export interface NodeIoInspectorProps {
  step: StepExecution;
  loadManifest: StepManifestLoader;
  /** Whether media preview is permitted for this asset (ACL gate). */
  canPreviewMedia?: boolean;
  onPreview?: (media: NonNullable<StepManifest['media']>[number]) => void;
}

export function NodeIoInspector({
  step,
  loadManifest,
  canPreviewMedia = true,
  onPreview,
}: NodeIoInspectorProps) {
  const { t } = useI18n('workflows');
  const [open, setOpen] = useState(false);
  const [manifest, setManifest] = useState<StepManifest | null>(null);
  const [loading, setLoading] = useState(false);

  async function toggle() {
    const next = !open;
    setOpen(next);
    // Lazy: fetch the manifest only on first expand.
    if (next && manifest === null && !loading) {
      setLoading(true);
      try {
        setManifest(await loadManifest(step));
      } finally {
        setLoading(false);
      }
    }
  }

  return (
    <div className="mt-2">
      <button
        type="button"
        onClick={toggle}
        aria-expanded={open}
        className="text-xs text-primary hover:underline"
      >
        {open
          ? t('PIPELINES.EXECUTIONS.DETAIL.HIDE_IO')
          : t('PIPELINES.EXECUTIONS.DETAIL.INSPECT_IO')}
      </button>

      {open && (
        <div className="mt-2 space-y-3" data-testid="io-body">
          {loading && <Spinner size="sm" />}
          {manifest && (
            <>
              <JsonBlock label={t('PIPELINES.EXECUTIONS.DETAIL.INPUT')} value={manifest.input} />
              <JsonBlock label={t('PIPELINES.EXECUTIONS.DETAIL.OUTPUT')} value={manifest.output} />

              {manifest.representations && manifest.representations.length > 0 && (
                <ul className="space-y-1">
                  {manifest.representations.map((r) => (
                    <li key={r.representationId}>
                      <a
                        href={`/assets/${r.assetId}?representation=${r.representationId}`}
                        className="text-xs text-primary hover:underline"
                      >
                        {r.label ?? r.representationId}
                      </a>
                    </li>
                  ))}
                </ul>
              )}

              {manifest.media && manifest.media.length > 0 && (
                <div className="flex flex-wrap gap-2">
                  {manifest.media.map((m, i) => (
                    <button
                      key={m.representationId ?? i}
                      type="button"
                      disabled={!canPreviewMedia}
                      onClick={() => onPreview?.(m)}
                      className="rounded-md border border-border px-2 py-1 text-xs text-text disabled:cursor-not-allowed disabled:text-text-secondary"
                    >
                      {canPreviewMedia
                        ? t('PIPELINES.EXECUTIONS.DETAIL.PREVIEW')
                        : t('PIPELINES.EXECUTIONS.DETAIL.PREVIEW_LOCKED')}
                    </button>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}

function JsonBlock({ label, value }: { label: string; value: unknown }) {
  if (value === undefined) return null;
  return (
    <div>
      <div className="text-xs text-text-secondary">{label}</div>
      <pre className="mt-1 max-h-64 overflow-auto rounded-md bg-[var(--surface-bg)] p-2 font-mono text-xs text-text">
        {JSON.stringify(maskSecrets(value), null, 2)}
      </pre>
    </div>
  );
}
