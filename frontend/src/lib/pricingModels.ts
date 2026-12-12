/** Shared copy for the "why costs differ" explainer (dashboard card and homepage). Ranges are illustrative. */

export const COST_DRIVERS: { title: string; body: string }[] = [
  {
    title: "LLM context and reasoning",
    body: "A short prompt on a light model costs fractions of a cent. A multi-turn call on a frontier model with large knowledge-base lookups multiplies the token bill.",
  },
  {
    title: "Voice (speech-to-text and text-to-speech)",
    body: "Standard transcription and voices run roughly $0.01 to $0.016 a minute each. Ultra-realistic, low-latency voices can reach about $0.07 a minute on their own.",
  },
  {
    title: "Telephony and geography",
    body: "Local US SIP trunking is roughly $0.005 to $0.015 a minute. International routing, toll-free numbers or lots of retries can double it.",
  },
  {
    title: "Talk-to-silence ratio",
    body: "You pay telephony and transcription for dead air, while LLM and voice costs spike for chatty agents and long-winded callers.",
  },
];

export const PRICING_MODELS: { name: string; how: string; fit: string }[] = [
  {
    name: "Cost-plus / pass-through",
    how: "A flat platform fee per minute plus the raw LLM, voice and telephony cost passed through.",
    fit: "Developer tools where users pick their own models or bring their own keys.",
  },
  {
    name: "Credit burn-down",
    how: "Customers buy credits; a minute burns more credits on a premium stack (for example 1 credit standard, 2.5 premium).",
    fit: "Non-technical buyers who want predictable packages and no surprise bills.",
  },
  {
    name: "Tiered stack plans",
    how: "Models are tied to plans: a cheap stack on Starter, frontier models and custom voices on Pro.",
    fit: "Early products that want simple Stripe billing without a metering engine.",
  },
  {
    name: "Guardrailed flat rate",
    how: "One flat price, with fair-use caps on context length, call duration and international destinations.",
    fit: "High-margin uses where cost per minute stays well under the price.",
  },
];

export const COST_VARIANCE_NOTE =
  "A minute of voice-agent audio can cost roughly $0.06 to over $0.14 depending on the stack (illustrative ranges). Against one flat per-minute price, that gap turns heavy or premium customers loss-making.";
