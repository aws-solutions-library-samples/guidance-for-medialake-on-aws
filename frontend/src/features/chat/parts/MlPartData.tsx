/**
 * The assistant-ui data renderer for `ml.part` CUSTOM events (profile).
 * The runtime emits `CUSTOM { name: "ml.part", value: <part envelope> }`;
 * assistant-ui turns it into a data part named `ml.part`, rendered here.
 */
import type { DataMessagePartComponent } from '@assistant-ui/react';
import { ApprovalCard, InputRequestCard } from './InterruptCards';
import { MediaActionPart } from './MediaActionPart';
import { SignInCard } from './SignInCard';
import { registerBuiltInParts } from './builtInParts';
import { PartRenderer } from './PartRenderer';
import { isMessagePart, registerPart } from './partRegistry';
import { ML_PART_EVENT_NAME } from './mlPartEvent';

registerBuiltInParts();
registerPart('media.approval', 1, ApprovalCard);
registerPart('media.input', 1, InputRequestCard);
registerPart('media.consent', 1, SignInCard);
registerPart('media.action', 1, MediaActionPart);

export const ML_PART_EVENT = ML_PART_EVENT_NAME;

export const MlPartData: DataMessagePartComponent = ({ data }) => {
  if (!isMessagePart(data)) return null;
  return <PartRenderer part={data} />;
};
