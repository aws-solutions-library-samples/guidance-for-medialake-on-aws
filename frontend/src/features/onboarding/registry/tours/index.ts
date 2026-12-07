/**
 * All tour definitions. Order is the help hub's order within a category.
 */

import type { TourDefinition } from '../../engine/types';
import { basicsTour } from './basics';
import { connectorsTour } from './connectors';
import { accessTour } from './access';
import { platformTour } from './platform';
import { assetsTour } from './assets';
import { searchTour } from './search';
import { collectionsTour } from './collections';
import { entitiesTour } from './entities';
import { reviewTour } from './review';
import { editorTour } from './editor';
import { workflowsTour } from './workflows';
import { canvasTour } from './canvas';
import { templatesTour } from './templates';
import { agentsTour } from './agents';
import { settingsTour } from './settings';

export const ALL_TOURS: TourDefinition[] = [
  basicsTour,
  // setup
  platformTour,
  connectorsTour,
  accessTour,
  // by area, in rail order
  workflowsTour,
  canvasTour,
  templatesTour,
  agentsTour,
  assetsTour,
  searchTour,
  collectionsTour,
  entitiesTour,
  reviewTour,
  editorTour,
  settingsTour,
];
