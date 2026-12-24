// Compatibility boundary for the shared DSH purplevoicehistory version 1.
// The deployed legacy parser measures UTF-16 code units, not Unicode scalars.
import {fitsVoiceText} from './text-budget.mjs';
export const acceptsLegacyHistoryText=value=>typeof value==='string'&&value.length<=2000&&!!value.trim();
export const acceptsNewHistoryText=value=>acceptsLegacyHistoryText(value)&&fitsVoiceText(value);
