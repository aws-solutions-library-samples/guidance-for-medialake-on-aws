/**
 * "Entities and schema" — the `/metadata` area: the people, organisations and
 * places Media Lake knows about, and the schema (fields → blocks → profiles) that
 * decides what metadata assets can carry.
 *
 * Two subjects live here and each route gates on its own (`read Entity` for
 * `/metadata/entities`, `read Schema` for `/metadata/schema/*`), so the tour is
 * shown to anyone holding either and each half drops out for viewers who lack it.
 * A schema-only viewer starts at `schema-fields`, which carries its own route.
 */

import type { TourAudienceContext, TourDefinition } from '../../engine/types';

const canReadEntities = ({ can }: TourAudienceContext) => can('read', 'Entity');
const canReadSchema = ({ can }: TourAudienceContext) => can('read', 'Schema');

export const entitiesTour: TourDefinition = {
  id: 'entities',
  version: 1,
  category: 'service',
  minutes: 3,
  section: /^\/(metadata|entities)(\/|$)/,
  offerOnFirstVisit: true,
  audience: ({ can }) => can('read', 'Entity') || can('read', 'Schema'),
  helpChapter: '15-entities-and-schema',
  steps: [
    {
      id: 'entities-intro',
      route: '/metadata/entities',
      routeMatch: /^\/metadata\/entities\/?$/,
      target: 'entities-header',
      placement: 'bottom',
      audience: canReadEntities,
    },
    {
      id: 'entities-toolbar',
      target: 'entities-toolbar',
      placement: 'bottom',
      audience: canReadEntities,
    },
    {
      id: 'entities-type-filter',
      target: 'entities-type-filter',
      placement: 'bottom',
      interactive: true,
      advanceOn: { type: 'click' },
      audience: canReadEntities,
    },
    {
      id: 'entities-add',
      target: 'entities-add',
      placement: 'left',
      optional: true,
      audience: ({ can }) => can('create', 'Entity'),
    },
    {
      id: 'go-schema',
      // Schema is in the Metadata lane, beside Entities; its first page is Fields.
      target: 'lane-metadata-schema-fields',
      placement: 'right',
      interactive: true,
      optional: true,
      advanceOn: { type: 'route', pattern: /^\/metadata\/schema(\/|$)/ },
      audience: ({ can }) => can('read', 'Entity') && can('read', 'Schema'),
    },
    {
      id: 'schema-fields',
      route: '/metadata/schema/fields',
      routeMatch: /^\/metadata\/schema(\/fields)?\/?$/,
      target: 'page-header',
      placement: 'bottom',
      audience: canReadSchema,
    },
    {
      id: 'go-blocks',
      target: 'lane-metadata-schema-blocks',
      placement: 'right',
      interactive: true,
      optional: true,
      advanceOn: { type: 'route', pattern: /^\/metadata\/schema\/blocks(\/|$)/ },
      audience: canReadSchema,
    },
    {
      id: 'schema-blocks',
      route: '/metadata/schema/blocks',
      routeMatch: /^\/metadata\/schema\/blocks\/?$/,
      target: 'page-header',
      placement: 'bottom',
      audience: canReadSchema,
    },
  ],
};
