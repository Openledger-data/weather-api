/**
 * Plans (plan section 2.1) and the Paddle price → plan mapping.
 *
 * A customer's plan follows from the price ids on their subscription, so the catalog is the single
 * place that has to change when a price is created or retired in Paddle. Amounts are documentation:
 * nothing here reads what Paddle charged. Tax is Paddle's job as merchant of record.
 */

export type PlanId = "free" | "hobby" | "pro";
export type PaidPlanId = "hobby" | "pro";

export type Plan = {
  id: PlanId;
  /** Higher wins when a customer holds more than one subscription. */
  rank: number;
  paid: boolean;
  priceUsd: number | null;
  requestsPerDay: number;
  bulkDownload: boolean;
};

export const PLANS: Readonly<Record<PlanId, Plan>> = {
  free: { id: "free", rank: 0, paid: false, priceUsd: null, requestsPerDay: 100, bulkDownload: false },
  hobby: { id: "hobby", rank: 1, paid: true, priceUsd: 9, requestsPerDay: 5_000, bulkDownload: false },
  pro: { id: "pro", rank: 2, paid: true, priceUsd: 29, requestsPerDay: 50_000, bulkDownload: true },
};

export type CatalogEntry = { plan: PaidPlanId; productId: string; priceId: string; note: string };

/**
 * PLACEHOLDERS. No Paddle catalog exists yet (owner item), so none of these ids is real.
 * An entry counts as configured only once both ids have the documented shape (pri_ / pro_ followed by
 * 26 lower-case letters or digits). `catalogGaps` lists the rest. `planForPrice` only maps an entry
 * whose ids are real, so with the placeholders in place nothing maps to a plan and the webhook
 * provisions nothing, even with BILLING_ENABLED = "true".
 */
export const CATALOG: readonly CatalogEntry[] = [
  {
    plan: "hobby",
    productId: "pro_PLACEHOLDER_HOBBY",
    priceId: "pri_PLACEHOLDER_HOBBY_MONTHLY",
    note: "Hobby, USD 9 per month. Replace both ids with the ones from the Paddle catalog.",
  },
  {
    plan: "pro",
    productId: "pro_PLACEHOLDER_PRO",
    priceId: "pri_PLACEHOLDER_PRO_MONTHLY",
    note: "Pro, USD 29 per month plus bulk download. Replace both ids with the ones from the Paddle catalog.",
  },
];

const REAL_ID = /^(pri|pro)_[a-z0-9]{26}$/;

/** Human-readable list of catalog entries that still carry a placeholder or malformed id. Empty means armed. */
export function catalogGaps(catalog: readonly CatalogEntry[]): string[] {
  const gaps: string[] = [];
  for (const entry of catalog) {
    if (!REAL_ID.test(entry.productId)) gaps.push(entry.plan + " product id");
    if (!REAL_ID.test(entry.priceId)) gaps.push(entry.plan + " price id");
  }
  for (const plan of ["hobby", "pro"] as const) {
    if (!catalog.some((entry) => entry.plan === plan)) gaps.push(plan + " missing from catalog");
  }
  return gaps;
}

export function planForPrice(catalog: readonly CatalogEntry[], priceId: string): PaidPlanId | null {
  // An entry with a placeholder or malformed id is not configured and maps nothing.
  for (const entry of catalog) {
    if (entry.priceId === priceId && REAL_ID.test(entry.priceId) && REAL_ID.test(entry.productId)) return entry.plan;
  }
  return null;
}

export function highestPlan(plans: readonly PlanId[]): PlanId {
  let best: PlanId = "free";
  for (const plan of plans) if (PLANS[plan].rank > PLANS[best].rank) best = plan;
  return best;
}
