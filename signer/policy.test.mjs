import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {
  DEFAULT_POLICY, PolicyDeniedError, decodePaymentRequired, evaluateRequirement,
  loadUsage, normalizeRequirement, recordUsage, rollingSpend, validateUrl,
} from "./policy.mjs";

const PAY_TO = "GCHEI4PQEFJOA27MNZRPQNLGURS6KASW76X5UZCUZIXCOJLKXYCXOR2W";
const ASSET = "CBIELTK6YBZJU5UP2WWQEUCYKLPU6AUNZ2BQ4WWFEIE3USCIHMXQDAMA";
const URL = "https://stellar.org/x402-demo/api/protected/testnet";
const AGENT = "GC2GSDKSDQDV24PAFMQAJ6QAQMXURNAD2S4XBM2ZPVX7TXHVH5WPPECD";

function policy(overrides = {}) {
  return {
    ...DEFAULT_POLICY,
    allowed_pay_to: [PAY_TO], allowed_assets: [ASSET],
    require_sep41_preflight: false, ...overrides,
  };
}

function req(amount = "100000", overrides = {}) {
  return normalizeRequirement({
    scheme: "exact", network: "stellar:testnet", amount,
    asset: ASSET, payTo: PAY_TO, maxTimeoutSeconds: 300, extra: {}, ...overrides,
  });
}

function evaluate(requirement, cfg = policy(), usage = { events: [] }, extra = {}) {
  return evaluateRequirement({
    requirement, policy: cfg, usage, agentId: AGENT, url: URL,
    now: new Date("2026-12-29T22:00:00Z"), ...extra,
  });
}

test("exact threshold is automatic and above threshold queues", () => {
  assert.equal(evaluate(req()).allowed, true);
  const decision = evaluate(req("100001"));
  assert.equal(decision.allowed, false);
  assert.equal(decision.queue, true);
  assert.equal(decision.hardDenied, false);
});

test("hard cap, allowlists and network are fail closed", () => {
  assert.equal(evaluate(req("1000001")).hardDenied, true);
  assert.equal(evaluate(req("100000", { payTo: "GAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" })).hardDenied, true);
  assert.equal(evaluate(req("100000", { asset: "CAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" })).hardDenied, true);
  assert.equal(evaluate(req("100000", { network: "stellar:pubnet" })).hardDenied, true);
});

test("rolling usage blocks excess hourly and daily spend", () => {
  const usage = { events: [{ ts: "2026-12-29T21:59:00Z", kind: "payment_confirmed", agentId: AGENT, asset: ASSET, amountAtomic: "90000" }] };
  const decision = evaluate(req("20000"), policy({ max_hourly_atomic: "100000", max_daily_atomic: "100000" }), usage);
  assert.equal(decision.hardDenied, true);
  assert.ok(decision.reasons.includes("hourly_budget_exceeded"));
  assert.ok(decision.reasons.includes("daily_budget_exceeded"));
});

test("rolling budget is global across agent labels", () => {
  const usage = { events: [{ ts: "2026-12-29T21:59:00Z", kind: "payment_confirmed", agentId: "another-agent", asset: ASSET, amountAtomic: "90000" }] };
  const decision = evaluate(req("20000"), policy({ max_hourly_atomic: "100000", max_daily_atomic: "100000" }), usage);
  assert.equal(decision.hardDenied, true);
  assert.ok(decision.reasons.includes("hourly_budget_exceeded"));
  assert.ok(decision.reasons.includes("daily_budget_exceeded"));
  assert.equal(decision.agentHourlySpentAtomic, "0");
  assert.equal(decision.hourlySpentAtomic, "90000");
});

test("revocation and URL validation deny payment", () => {
  assert.equal(evaluate(req(), policy({ revoked: true })).hardDenied, true);
  assert.throws(() => validateUrl("https://example.com/x402-demo/api", policy()), PolicyDeniedError);
  assert.throws(() => validateUrl("https://user@stellar.org/x402-demo/api", policy()), PolicyDeniedError);
});

test("payment-required decoder accepts v2 and rejects malformed input", () => {
  const header = Buffer.from(JSON.stringify({ x402Version: 2, accepts: [{ scheme: "exact" }] })).toString("base64");
  assert.equal(decodePaymentRequired(header).x402Version, 2);
  assert.throws(() => decodePaymentRequired("not-base64!"), PolicyDeniedError);
  assert.throws(() => decodePaymentRequired(Buffer.from('{"x402Version":1,"accepts":[]}').toString("base64")), PolicyDeniedError);
});

test("usage recording is atomic JSON and rolling spend reads it", () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "sentinel402-"));
  const file = path.join(directory, "usage.json");
  let usage = loadUsage(file);
  usage = recordUsage(file, usage, { ts: new Date().toISOString(), kind: "payment_confirmed", agentId: AGENT, asset: ASSET, amountAtomic: "100000" });
  assert.equal(rollingSpend(loadUsage(file), AGENT, ASSET, new Date(), 86400000), 100000n);
  assert.equal(JSON.parse(fs.readFileSync(file, "utf8")).events.length, 1);
});

test("invalid atomic values are rejected", () => {
  for (const amount of ["-1", "1.5", "abc", "", null, true]) {
    assert.throws(() => req(amount), PolicyDeniedError);
  }
});
