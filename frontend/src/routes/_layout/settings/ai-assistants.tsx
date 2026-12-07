import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { motion } from 'framer-motion';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { useI18n } from '@/i18n';
import { AiAssistantsPanel } from '@/features/settings/ai-assistants/components/AiAssistantsPanel';

export const Route = createFileRoute('/_layout/settings/ai-assistants')({
  component: RouteComponent,
});

// No permission gate: the page describes how to connect an assistant that will act as
// the signed-in user, with that user's own permissions. Nothing here grants anything.
function RouteComponent() {
  const { t } = useI18n('settings');
  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="space-y-6"
    >
      <div>
        <h1 className="text-2xl font-bold text-text">{t('AI_ASSISTANTS.TITLE')}</h1>
        <p className="text-text-secondary mt-1">{t('AI_ASSISTANTS.DESC')}</p>
      </div>
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="AiAssistantsPanel" onReset={reset}>
            <AiAssistantsPanel />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </motion.div>
  );
}
