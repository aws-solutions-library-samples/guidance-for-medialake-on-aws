/**
 * Profile list — the third step of authoring: a set of mounts binding block majors to paths.
 */

import { useCallback, useState } from 'react';
import { motion } from 'framer-motion';
import { Plus } from 'lucide-react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';

import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { PermissionGate } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PageHeader } from '@/shared/components/layout';
import { Button, toast } from '@/shared/components/ui/primitives';

import { useCreateSchemaProfile } from './api';
import { CreateProfileDialog } from './components/CreateProfileDialog';
import { ProfilesList } from './components/ProfilesList';
import type { CreateProfileInput } from './types';

export function ProfilesPage() {
  const { t } = useI18n(['schema', 'common']);
  const navigate = useNavigate();

  const [listState, setListState] = useState<{ loaded: number; hasMore: boolean }>({
    loaded: 0,
    hasMore: false,
  });
  const [showCreate, setShowCreate] = useState(false);

  const createMutation = useCreateSchemaProfile();

  const handleCreate = useCallback(
    (input: CreateProfileInput) => {
      createMutation.mutate(input, {
        onSuccess: (created) => {
          setShowCreate(false);
          toast.success(t('PROFILES.CREATED', { name: created.displayName || created.profileId }));
          logger.info('[Schema] Profile created from UI', { profileId: created.profileId });
          // A profile with no mounts binds nothing, so the next step is always adding one —
          // and mounts only exist on the detail page.
          navigate({
            to: '/metadata/schema/profiles/$profileId' as string,
            params: { profileId: created.profileId } as Record<string, string>,
          });
        },
        onError: (error) =>
          toast.error(error instanceof Error ? error.message : t('PROFILES.CREATE_FAILED')),
      });
    },
    [createMutation, navigate, t]
  );

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="SchemaProfiles" onReset={reset}>
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3 }}
            className="space-y-6 p-6"
          >
            <PageHeader
              title={t('PROFILES.TITLE')}
              description={t('PROFILES.DESC')}
              count={listState}
              actions={
                <PermissionGate action="create" subject="Schema">
                  <Button
                    variant="primary"
                    size="sm"
                    onPress={() => setShowCreate(true)}
                    aria-label={t('PROFILES.CREATE_PROFILE')}
                  >
                    <Plus className="mr-1 h-4 w-4" />
                    {t('PROFILES.CREATE_PROFILE')}
                  </Button>
                </PermissionGate>
              }
            />

            <ProfilesList onLoadedChange={setListState} />
          </motion.div>

          <CreateProfileDialog
            isOpen={showCreate}
            onClose={() => setShowCreate(false)}
            onSubmit={handleCreate}
            isPending={createMutation.isPending}
          />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
