/**
 * Models Service Query Keys
 *
 * Query key factories for the Models Service frontend resources.
 */

import { createQueryKeys } from '@/shared/api';
import type {
  AliasFilters,
  ProviderFilters,
  PolicyFilters,
  UsageFilters,
  ProviderModelFilters,
} from '../types';

export const aliasKeys = createQueryKeys<AliasFilters>('model-aliases');
export const providerKeys = createQueryKeys<ProviderFilters>('ai-model-providers');
export const providerModelKeys = createQueryKeys<ProviderModelFilters>('ai-provider-models');
export const policyKeys = createQueryKeys<PolicyFilters>('ai-model-policies');
export const usageKeys = createQueryKeys<UsageFilters>('ai-model-usage');
