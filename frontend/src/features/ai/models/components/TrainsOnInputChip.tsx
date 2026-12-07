import { useI18n } from '@/i18n';

/**
 * Marks a model whose provider may train on what is sent to it.
 *
 * Shared rather than written per surface because it appears in the catalog grid AND
 * in every picker, and those must not be allowed to word the same fact differently.
 *
 * Renders nothing when the flag is false, so callers can drop it in unconditionally
 * without each one repeating the guard.
 *
 * The label states the consequence rather than the provider's name for the tier.
 * Meta calls it "Contributor", which conveys nothing to someone choosing between
 * `muse-spark-1.3` and `muse-spark-1.3-contributor` — and the platform reads the
 * declared `trainsOnInput` fact, so it has no vendor vocabulary to pass on anyway.
 */
export function TrainsOnInputChip({ trainsOnInput }: { trainsOnInput?: boolean }) {
  const { t } = useI18n(['workflows']);
  if (!trainsOnInput) return null;
  return (
    <span
      // Amber rather than red: this is a deliberate, legitimate trade a tenant may
      // want, not an error. Text carries the meaning, so the colour is not the only
      // channel — a requirement for anyone who cannot distinguish it.
      className="inline-flex shrink-0 items-center rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-amber-700 dark:text-amber-400"
      title={t('AI_MODELS.MODELS.TRAINS_ON_INPUT_HELP')}
    >
      {t('AI_MODELS.MODELS.TRAINS_ON_INPUT')}
    </span>
  );
}
