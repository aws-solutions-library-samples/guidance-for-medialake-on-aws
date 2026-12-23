import { z } from 'zod';

// Search params schema, read by Console's route and by Library. `type` is a free-form entity-type slug (system or
// tenant-authored), so it is a plain string rather than a fixed enum.
export const entitiesSearchSchema = z.object({
  type: z.string().optional(),
  /** Metadata field filters for the one selected type: `{"country": ["France"]}`. */
  fields: z.record(z.string(), z.array(z.string())).optional().catch(undefined),
  /** `trash` shows Trash instead of the browse grid. */
  view: z.enum(['trash']).optional().catch(undefined),
});

/** The `/metadata/entities/$entityId` URL state: the Provenance & activity panel. */
export const entitySearchSchema = z.object({
  panel: z.enum(['origin', 'activity', 'identity']).optional().catch(undefined),
  activity: z.string().max(300).optional().catch(undefined),
});
