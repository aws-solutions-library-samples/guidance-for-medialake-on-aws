import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { motion } from 'framer-motion';
import { DashboardProvider } from '@/features/dashboard/contexts/DashboardContext';
import { DashboardGrid } from '@/features/dashboard/components/DashboardGrid';
import { DashboardControlBar } from '@/features/dashboard/components/DashboardControlBar';
import { useDashboardRealtime } from '@/features/dashboard/hooks/useDashboardRealtime';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';

export const Route = createFileRoute('/_layout/')({
  component: HomePage,
});

function DashboardRealtimeBridge() {
  useDashboardRealtime();
  return null;
}

function HomePage() {
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="Dashboard" onReset={reset}>
          <DashboardProvider>
            <DashboardRealtimeBridge />
            <motion.div
              initial={{ opacity: 0, y: 20 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.6 }}
              className="w-full h-full flex flex-col"
            >
              {/* Dashboard Control Bar */}
              <DashboardControlBar />

              {/* Dashboard Grid */}
              <div className="flex-1 min-h-0">
                <DashboardGrid />
              </div>
            </motion.div>
          </DashboardProvider>
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
