/**
 * What the webhook needs besides the request: the secret, a clock, the two stores, a notice sink
 * and the catalog. Tests build one by hand; production builds it from the Worker env (index.ts).
 */
import type { CatalogEntry } from "./plans.ts";
import type { KeyStore } from "./keystore.ts";
import { STATE_KEYS, type KvStore } from "./store.ts";

/**
 * Owner notices are RECORDED, never sent: plan 12.5 #3 asks for "owner notice" and there is no
 * outbound channel in this milestone. Each carries identifiers only, so it can be shown or mailed
 * as is later without carrying customer data.
 */
export type OwnerNoticeKind =
  | "sales_paused"
  | "chargeback"
  | "chargeback_warning"
  | "chargeback_reversed"
  | "chargeback_warning_reversed"
  | "unmapped_price"
  | "provision_blocked_status"
  | "adjustment_unhandled"
  | "unknown_subscription_status"
  | "customer_mismatch";

export type OwnerNotice = {
  kind: OwnerNoticeKind;
  eventId: string;
  eventType: string;
  occurredAtMs: number;
  recordedAt: string;
  customerId?: string;
  subscriptionId?: string;
  adjustmentId?: string;
  priceIds?: string[];
  status?: string;
  disputesInWindow?: number;
};

export type NoticeSink = { record(notice: OwnerNotice): Promise<void> };

/** Stores each notice under `notice:<kind>:<event id>`: a replay overwrites the same key instead of adding a copy. */
export function kvNoticeSink(store: KvStore): NoticeSink {
  return {
    async record(notice: OwnerNotice): Promise<void> {
      await store.put(STATE_KEYS.notice(notice.kind, notice.eventId), notice);
    },
  };
}

export function memoryNoticeSink(): NoticeSink & { notices: OwnerNotice[] } {
  const notices: OwnerNotice[] = [];
  const seen = new Map<string, OwnerNotice>();
  return {
    notices,
    async record(notice: OwnerNotice): Promise<void> {
      const key = notice.kind + ":" + notice.eventId;
      if (!seen.has(key)) notices.push(notice);
      seen.set(key, notice);
      // Keep the list in sync with the map so a replay never shows twice either way.
      notices.length = 0;
      for (const value of seen.values()) notices.push(value);
    },
  };
}

export type BillingDeps = {
  nowMs: () => number;
  secret: Uint8Array | null;
  toleranceSeconds: number;
  store: KvStore | null;
  keys: KeyStore | null;
  notices: NoticeSink;
  catalog: readonly CatalogEntry[];
};
