/**
 * Paddle webhook signature verification. No dependencies: Web Crypto runs unchanged on Cloudflare
 * Workers and in Node (the tests run it under `node --test`).
 *
 * Facts relied on (Paddle developer docs, "Verify webhook signatures", copy in the private workspace,
 * fetched 2026-12-24; the same docs' example payloads are in fixtures/ with sources in manifest.json):
 *  - Every webhook carries `Paddle-Signature: ts=<unix seconds>;h1=<hex>`.
 *  - The signed payload is the `ts` text, a colon, and the raw request body. HMAC-SHA256 with the
 *    notification destination's secret key, lowercase hex. Any re-encoding of the body breaks it.
 *  - The docs' SDKs use a default tolerance of five seconds and describe rejecting events that are
 *    too old. This code measures the distance in BOTH directions, so a future-dated `ts` is refused
 *    too (the SDK behaviour for future timestamps is not stated in the docs copy we have).
 *  - During a secret rotation more than one `h1` is sent; a match on any one of them is a pass.
 */

export const SIGNATURE_HEADER = "paddle-signature";
/** Documented SDK default. Paddle retries a rejected delivery, so a tight window costs latency, not data. */
export const DEFAULT_TOLERANCE_SECONDS = 5;

const MAX_HEADER_LENGTH = 512;
const MAX_SIGNATURES = 8;
const HEX_H1 = /^[0-9a-f]{64}$/;
const DIGITS = /^\d{1,16}$/;
const SHA256_BYTES = 32;

export type ParsedSignature = { ts: string; h1: string[] };

/**
 * Splits the header into one `ts` and every `h1`. Keys other than ts/h1 are ignored so a format
 * addition does not break verification. Returns null for anything that is not exactly that shape.
 */
export function parseSignatureHeader(header: string | null | undefined): ParsedSignature | null {
  if (typeof header !== "string" || header.length === 0 || header.length > MAX_HEADER_LENGTH) return null;
  let ts: string | null = null;
  const h1: string[] = [];
  for (const part of header.split(";")) {
    const eq = part.indexOf("=");
    if (eq < 0) return null;
    const key = part.slice(0, eq).trim();
    const value = part.slice(eq + 1).trim();
    if (key === "ts") {
      if (ts !== null || !DIGITS.test(value)) return null;
      ts = value;
    } else if (key === "h1") {
      if (!HEX_H1.test(value.toLowerCase()) || h1.length >= MAX_SIGNATURES) return null;
      h1.push(value.toLowerCase());
    }
  }
  return ts !== null && h1.length > 0 ? { ts, h1 } : null;
}

/** Always walks the full digest length: the comparison time does not depend on where bytes differ. */
function equalConstantTime(a: Uint8Array, b: Uint8Array): boolean {
  let diff = a.length ^ b.length;
  for (let i = 0; i < SHA256_BYTES; i++) diff |= (a[i] ?? 0) ^ (b[i] ?? 0);
  return diff === 0;
}

function hexBytes(hex: string): Uint8Array {
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  return out;
}

/** `${ts}:${body}` as bytes: the timestamp exactly as sent, then the body bytes exactly as sent. */
export function signedPayload(ts: string, body: Uint8Array): Uint8Array {
  const tsBytes = new TextEncoder().encode(ts + ":");
  const out = new Uint8Array(tsBytes.byteLength + body.byteLength);
  out.set(tsBytes, 0);
  out.set(body, tsBytes.byteLength);
  return out;
}

const hmacKeys = new WeakMap<Uint8Array, Promise<CryptoKey>>();

function hmacKey(secret: Uint8Array): Promise<CryptoKey> {
  let key = hmacKeys.get(secret);
  if (!key) {
    key = crypto.subtle.importKey("raw", secret, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
    hmacKeys.set(secret, key);
  }
  return key;
}

export type SignatureVerdict = "ok" | "not_configured" | "bad_signature" | "stale_timestamp";

/**
 * Verifies one delivery. `not_configured` is ours to fix (no secret); the other two rejections mean
 * the request is not trusted and nothing from it may be processed or stored.
 */
export async function verifySignature(input: {
  header: string | null;
  body: Uint8Array;
  secret: Uint8Array | null;
  nowMs: number;
  toleranceSeconds: number;
}): Promise<SignatureVerdict> {
  const secret = input.secret;
  if (!secret || secret.byteLength === 0) return "not_configured";
  const parsed = parseSignatureHeader(input.header);
  if (!parsed) return "bad_signature";

  const tsMs = Number(parsed.ts) * 1000;
  if (!Number.isSafeInteger(tsMs)) return "stale_timestamp";
  if (Math.abs(input.nowMs - tsMs) > input.toleranceSeconds * 1000) return "stale_timestamp";

  const expected = new Uint8Array(await crypto.subtle.sign("HMAC", await hmacKey(secret), signedPayload(parsed.ts, input.body)));
  return parsed.h1.some((hex) => equalConstantTime(expected, hexBytes(hex))) ? "ok" : "bad_signature";
}
