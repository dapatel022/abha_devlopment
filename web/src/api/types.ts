/** Short names for the generated API types (src/api/schema.d.ts). Never hand-copy an enum: a new backend value must
 *  fail `tsc` wherever a `Record<Enum, …>` text table misses it (DONT-DO #56). */
import type { components } from './schema';

export type Schemas = components['schemas'];
export type OrderStatus = Schemas['OrderStatus'];
export type Urgency = Schemas['Urgency'];
export type ResultFlag = Schemas['ResultFlag'];
export type Attention = Schemas['Attention'];
export type CancelReason = Schemas['CancelReason'];
export type DeclineReason = Schemas['DeclineReason'];
export type ReleaseReason = Schemas['ReleaseReason'];
export type RecollectionReason = Schemas['RecollectionReason'];
export type NotPerformedReason = Schemas['NotPerformedReason'];
export type WithdrawalReason = Schemas['WithdrawalReason'];
export type CorrectionReason = Schemas['CorrectionReason'];
export type ValueOut = Schemas['ValueOut'];
export type ReportOut = Schemas['ReportOut'];
export type CatalogueTestOut = Schemas['CatalogueTestOut'];
export type CataloguePage = Schemas['CataloguePage'];
export type TestRef = Schemas['TestRef'];
